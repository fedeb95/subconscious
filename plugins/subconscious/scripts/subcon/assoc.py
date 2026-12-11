"""Non-lexical relevance, learned locally and without any model.

1. Co-occurrence graph. Each user turn is a window: the user's words and what Claude then did
   (commands, files, errors). Edges link a word of the user to an action token only, never two
   tokens of the same side: tokens of one command or path always appear together and would
   associate trivially (claude-1003 <-> tmp). Machine noise (temp dirs, home and project paths,
   ids, shell glue) is stripped first. Edges are scored with normalised PMI and need a support
   that grows with history. At recall time activation spreads one hop along the strongest edges.
2. IDF. The same counts tell how generic a token is, so "bash" or "src" stop counting as evidence.
3. Hebbian learning. When a recollection is *used*, the words of the situation that summoned it
   join its associations; when it is ignored, those associations weaken.
"""
from __future__ import annotations

import math
import time

from . import db as D
from . import text as T


# ---------------------------------------------------------------- corpus statistics

class Stats:
    """Lazy, batched view on token document frequencies (one SQL query per hook)."""

    def __init__(self, conn):
        self.conn = conn
        row = conn.execute("SELECT value FROM meta WHERE key = 'windows'").fetchone()
        self.N = int(row[0]) if row else 0
        self._df: dict[str, int] = {}

    def load(self, toks) -> None:
        missing = [t for t in set(toks) if t not in self._df]
        for i in range(0, len(missing), 400):
            chunk = missing[i:i + 400]
            found = dict(self.conn.execute(
                f"SELECT token, df FROM token_df WHERE token IN ({','.join('?' * len(chunk))})", chunk).fetchall())
            for t in chunk:
                self._df[t] = int(found.get(t, 0))

    def df(self, t: str) -> int:
        if t not in self._df:
            self.load([t])
        return self._df[t]

    def idf(self, t: str) -> float:
        """1.0 for tokens in at most ~20% of turns, down to 0.3 for near-ubiquitous ones.
        Neutral (1.0) until there are enough windows to say anything."""
        if self.N < 10:
            return 1.0
        df = self.df(t)
        if df <= 0:
            return 1.0
        return max(0.3, min(1.0, math.log(self.N / df) / math.log(5)))

    def ubiquitous(self, t: str, frac: float = 0.25) -> bool:
        # Only meaningful with some history: in 15 turns, a word used in 4 of them is not "everywhere".
        return self.N >= 40 and self.df(t) / self.N > frac


# ---------------------------------------------------------------- co-occurrence: learning

def _window_tokens(rows, words_cap: int = 12, acts_cap: int = 15) -> tuple[list[str], list[str]]:
    """Split a turn into what the user said and what Claude did, both cleaned of machine noise."""
    project = next((r["project"] for r in rows if r["project"]), None)
    prompt = " ".join((r["text"] or "")[:600] for r in rows if r["kind"] in ("prompt", "correction"))
    acts = " ".join(" ".join(filter(None, [r["target"], r["signature"]])) for r in rows
                    if r["kind"] in ("tool", "failure", "resolution"))
    words = [t for t in T.clean_tokens(prompt, project, words_cap) if not t.isdigit()]
    actions = [t for t in T.clean_tokens(acts, project, acts_cap) if not t.isdigit()]
    return words, actions


def _pairs(words: list[str], actions: list[str]) -> set[tuple[str, str]]:
    """Only edges between the user's words and Claude's actions. Two tokens of the same command or
    path always co-occur (claude-1003 <-> tmp), so pairs inside one side carry no information."""
    ws, acts = set(words), set(actions)
    out = set()
    for w in ws - acts:          # a token on both sides ("add date-fns" / `pnpm add date-fns`)
        for a in acts - ws:      # is the same thing said twice, not an association
            if not T.related(w, a):
                out.add((w, a) if w < a else (a, w))
    return out


def _learn_windows(conn, rows) -> int:
    windows, cur = [], []
    for r in rows:  # a new window starts at every user prompt
        if r["kind"] == "prompt" and cur:
            windows.append(cur)
            cur = []
        cur.append(r)
    windows.append(cur)
    now, n_new = time.time(), 0
    for w in windows:
        words, actions = _window_tokens(w)
        pairs = _pairs(words, actions)
        if not pairs:
            continue
        n_new += 1
        conn.executemany(
            """INSERT INTO token_df (token, df, last_ts) VALUES (?, 1, ?)
               ON CONFLICT(token) DO UPDATE SET df = df + 1, last_ts = excluded.last_ts""",
            [(t, now) for t in set(words) | set(actions)])
        conn.executemany(
            """INSERT INTO cooc (a, b, n, last_ts) VALUES (?, ?, 1, ?)
               ON CONFLICT(a, b) DO UPDATE SET n = n + 1, last_ts = excluded.last_ts""",
            [(a, b, now) for a, b in pairs])
    if n_new:
        conn.execute("""INSERT INTO meta (key, value) VALUES ('windows', ?)
                        ON CONFLICT(key) DO UPDATE SET value = CAST(value AS INTEGER) + ?""", (n_new, n_new))
    return n_new


def update_cooc(conn, session_id: str, backfill_idle: float = 600) -> int:
    """Learn from this session's finished turn, plus any other session idle for `backfill_idle`
    seconds (sessions that ended without a Stop, or a graph being rebuilt after an upgrade)."""
    sessions = [session_id] + [r[0] for r in conn.execute(
        """SELECT session_id FROM episodes WHERE cooc_done = 0 AND session_id != ?
           GROUP BY session_id HAVING MAX(ts) < ? LIMIT 200""", (session_id, time.time() - backfill_idle))]
    total = 0
    for sid in sessions:
        rows = conn.execute(
            """SELECT id, kind, project, target, signature, text FROM episodes
               WHERE session_id = ? AND cooc_done = 0 ORDER BY ts, id""", (sid,)).fetchall()
        if not rows:
            continue
        conn.execute("BEGIN")
        try:
            total += _learn_windows(conn, rows)
            ids = [r["id"] for r in rows]
            conn.execute(f"UPDATE episodes SET cooc_done = 1 WHERE id IN ({','.join('?' * len(ids))})", ids)
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    return total


def rebuild_graph(conn) -> None:
    """Forget the graph and relearn it from the episodes still kept (used by schema migrations)."""
    conn.execute("DELETE FROM cooc")
    conn.execute("DELETE FROM token_df")
    conn.execute("DELETE FROM meta WHERE key = 'windows'")
    conn.execute("UPDATE episodes SET cooc_done = 0")


def prune_cooc(conn, days: int = 21) -> None:
    """Forget one-off pairs; keep anything seen at least twice."""
    conn.execute("DELETE FROM cooc WHERE n < 2 AND last_ts < ?", (time.time() - days * 86400,))


# ---------------------------------------------------------------- co-occurrence: spreading

def min_support(N: int) -> int:
    """Edges need more evidence as history grows: 2 turns early on, 3 from 100 turns, 4 from 400."""
    return 2 if N < 100 else 3 if N < 400 else 4


def spread(conn, weights: dict[str, float], stats: Stats, k_src: int = 10, per_token: int = 6,
           min_n: int | None = None, min_npmi: float = 0.35, factor: float = 0.85) -> dict[str, float]:
    """One hop of spreading activation along the strongest co-occurrence edges.
    Returns only the *new* tokens, with discounted weights."""
    if stats.N < 5 or not weights:
        return {}
    min_n = min_n or min_support(stats.N)
    src = [t for t, _ in sorted(weights.items(), key=lambda kv: -kv[1])[:k_src]
           if not stats.ubiquitous(t) and not T.is_noise(t)]
    if not src:
        return {}
    ph = ",".join("?" * len(src))
    rows = conn.execute(f"SELECT a, b, n FROM cooc WHERE n >= ? AND (a IN ({ph}) OR b IN ({ph}))",
                        (min_n, *src, *src)).fetchall()
    if not rows:
        return {}
    stats.load([r["a"] for r in rows] + [r["b"] for r in rows])
    best: dict[str, list[tuple[float, str]]] = {}
    srcset = set(src)
    for r in rows:
        for s, o in ((r["a"], r["b"]), (r["b"], r["a"])):
            if s not in srcset or o in weights or stats.ubiquitous(o) or T.is_noise(o) or T.related(s, o):
                continue
            ds, do, n, N = stats.df(s), stats.df(o), r["n"], stats.N
            if not ds or not do:
                continue
            p_ab = n / N
            if p_ab >= 1:
                continue
            npmi = math.log(p_ab / ((ds / N) * (do / N))) / -math.log(p_ab)
            if npmi < min_npmi:
                continue
            w = weights[s] * factor * npmi * (n / (n + 1))  # shrink edges with little support
            best.setdefault(s, []).append((w, o))
    out: dict[str, float] = {}
    for s, lst in best.items():
        for w, o in sorted(lst, reverse=True)[:per_token]:
            out[o] = max(out.get(o, 0.0), w)
    return out


# ---------------------------------------------------------------- Hebbian

def hebbian(conn, mem, situation: str, used: bool, stats: Stats,
            lr: float = 0.35, unlearn: float = 0.3) -> None:
    assoc = D.get_assoc(mem)
    known = set(T.distinctive((mem["cue_text"] or "") + " " + (mem["cue_expansion"] or ""), 80))
    project = mem["project"] if mem["project"] != "*" else None
    sit = [t for t in T.clean_tokens(situation or "", project, 30) if not stats.ubiquitous(t)]
    if used:
        for t in sit:
            if t not in known:
                assoc[t] = assoc.get(t, 0.0) + lr * (1.0 - assoc.get(t, 0.0))
    else:
        for t in sit:
            if t in assoc:
                assoc[t] *= (1.0 - unlearn)
    D.set_assoc(conn, mem["id"], {t: w for t, w in assoc.items() if not T.is_noise(t)})


def clean_assoc(conn) -> None:
    """Drop machine-noise tokens learned by earlier versions."""
    for r in conn.execute("SELECT id, project, assoc FROM memories WHERE assoc != ''").fetchall():
        extra = frozenset(T._path_parts(r["project"])) if r["project"] != "*" else frozenset()
        old = D.get_assoc(r)
        new = {t: w for t, w in old.items() if not T.is_noise(t, extra)}
        if new != old:
            D.set_assoc(conn, r["id"], new)
