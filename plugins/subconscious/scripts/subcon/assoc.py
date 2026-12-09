"""Non-lexical relevance, learned locally and without any model.

1. Co-occurrence graph. Each user turn is a window: the user's words plus what Claude then did
   (commands, files, errors). Tokens that keep showing up in the same windows become associated
   ("ship" <-> "deploy-staging"), scored with normalised PMI. At recall time activation spreads
   one hop along the strongest edges.
2. IDF. The same counts tell how generic a token is, so "bash" or "src" stop counting as evidence.
3. Hebbian learning. When a recollection is *used*, the words of the situation that summoned it
   join its associations; when it is ignored, those associations weaken.
"""
from __future__ import annotations

import math
import time
from itertools import combinations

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
        return self.N >= 10 and self.df(t) / self.N > frac


# ---------------------------------------------------------------- co-occurrence: learning

def _window_tokens(rows, cap: int) -> list[str]:
    # The user's words first, then the actions: distinctive() keeps first-appearance order.
    prompt = " ".join((r["text"] or "")[:600] for r in rows if r["kind"] in ("prompt", "correction"))
    acts = " ".join(" ".join(filter(None, [r["target"], r["signature"]])) for r in rows
                    if r["kind"] in ("tool", "failure", "resolution"))
    return [t for t in T.distinctive(prompt + "\n" + acts, cap) if not t.isdigit()]


def update_cooc(conn, session_id: str, cap: int = 20) -> int:
    rows = conn.execute(
        """SELECT id, kind, target, signature, text FROM episodes
           WHERE session_id = ? AND cooc_done = 0 ORDER BY ts, id""", (session_id,)).fetchall()
    if not rows:
        return 0
    windows, cur = [], []
    for r in rows:  # a new window starts at every user prompt
        if r["kind"] == "prompt" and cur:
            windows.append(cur)
            cur = []
        cur.append(r)
    windows.append(cur)
    now, n_new = time.time(), 0
    conn.execute("BEGIN")
    try:
        for w in windows:
            toks = sorted(set(_window_tokens(w, cap)))
            if len(toks) < 2:
                continue
            n_new += 1
            conn.executemany(
                """INSERT INTO token_df (token, df, last_ts) VALUES (?, 1, ?)
                   ON CONFLICT(token) DO UPDATE SET df = df + 1, last_ts = excluded.last_ts""",
                [(t, now) for t in toks])
            conn.executemany(
                """INSERT INTO cooc (a, b, n, last_ts) VALUES (?, ?, 1, ?)
                   ON CONFLICT(a, b) DO UPDATE SET n = n + 1, last_ts = excluded.last_ts""",
                [(a, b, now) for a, b in combinations(toks, 2)])
        if n_new:
            conn.execute("""INSERT INTO meta (key, value) VALUES ('windows', ?)
                            ON CONFLICT(key) DO UPDATE SET value = CAST(value AS INTEGER) + ?""", (n_new, n_new))
        ids = [r["id"] for r in rows]
        conn.execute(f"UPDATE episodes SET cooc_done = 1 WHERE id IN ({','.join('?' * len(ids))})", ids)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return n_new


def prune_cooc(conn, days: int = 21) -> None:
    """Forget one-off pairs; keep anything seen at least twice."""
    conn.execute("DELETE FROM cooc WHERE n < 2 AND last_ts < ?", (time.time() - days * 86400,))


# ---------------------------------------------------------------- co-occurrence: spreading

def spread(conn, weights: dict[str, float], stats: Stats, k_src: int = 10, per_token: int = 6,
           min_n: int = 2, min_npmi: float = 0.3, factor: float = 0.85) -> dict[str, float]:
    """One hop of spreading activation along the strongest co-occurrence edges.
    Returns only the *new* tokens, with discounted weights."""
    if stats.N < 5 or not weights:
        return {}
    src = [t for t, _ in sorted(weights.items(), key=lambda kv: -kv[1])[:k_src] if not stats.ubiquitous(t)]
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
            if s not in srcset or o in weights or stats.ubiquitous(o):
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
    sit = [t for t in T.distinctive(situation or "", 30) if not stats.ubiquitous(t)]
    if used:
        for t in sit:
            if t not in known:
                assoc[t] = assoc.get(t, 0.0) + lr * (1.0 - assoc.get(t, 0.0))
    else:
        for t in sit:
            if t in assoc:
                assoc[t] *= (1.0 - unlearn)
    D.set_assoc(conn, mem["id"], assoc)
