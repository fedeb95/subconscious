"""Involuntary recall: candidate generation, scoring, gating, injection bookkeeping.

score = relevance * (0.4 + 0.6 * importance) * strength
  relevance  - trigger match (tool + regex cue) combined with associative overlap between the situation
               (plus one hop of co-occurrence spreading) and the memory's profile: prospective cue,
               cue expansion, content, learned associations; every overlap weighted by IDF
  importance - set by source at write time, then moved only by feedback (used / ignored)
  strength   - forgetting curve; time-constant stretches with each successful use (spacing effect)
"""
from __future__ import annotations

import math
import re
import time

from . import db as D
from . import text as T


# ---------------------------------------------------------------- candidates

def _fts_query(toks: list[str]) -> str:
    # Quote every token: FTS5 treats it as a phrase, so '-', '.', '/' inside identifiers are safe.
    # Prefix queries, because tokens are stemmed ("deploy"* also finds "deploying").
    return " OR ".join('"' + t.replace('"', "") + '"*' for t in toks if t)


def candidates(conn, project: str, situation: str, tool_name: str | None = None,
               extra_tokens: list[str] | None = None, limit: int = 40) -> dict[str, dict]:
    out: dict[str, dict] = {}
    toks = T.distinctive(situation, 30) + list(extra_tokens or [])
    if toks:
        try:
            for r in conn.execute(
                """SELECT m.* FROM memories_fts f JOIN memories m ON m.rowid = f.rowid
                   WHERE memories_fts MATCH ? AND m.active = 1 AND m.project IN (?, '*')
                   ORDER BY bm25(memories_fts, 1.0, 2.0, 1.0, 0.8) LIMIT ?""",
                (_fts_query(toks), project, limit),
            ):
                out[r["id"]] = dict(r)
        except Exception:
            pass
    if tool_name:
        # Trigger-indexed memories: cheap, exact, the backbone of the PreToolUse path.
        for r in conn.execute(
            """SELECT * FROM memories WHERE active = 1 AND project IN (?, '*') AND cue_pattern != ''
               AND (cue_tools = '' OR (',' || cue_tools || ',') LIKE ?)""",
            (project, f"%,{tool_name},%"),
        ):
            out.setdefault(r["id"], dict(r))
    return out


# ---------------------------------------------------------------- scoring

def _is_compound(t: str) -> bool:
    return any(c in t for c in "-_./")


# How much each part of a memory counts as evidence when it overlaps with the situation.
W_CUE, W_EXPANSION, W_BODY, W_ASSOC = 1.0, 0.6, 0.5, 0.8


def memory_profile(mem: dict) -> dict[str, float]:
    prof: dict[str, float] = {}

    def put(toks, w):
        for t in toks:
            if w > prof.get(t, 0.0):
                prof[t] = w

    put(T.distinctive(mem.get("content") or "", 40), W_BODY)
    put(T.distinctive(mem.get("cue_expansion") or "", 60), W_EXPANSION)
    for t, w in D.get_assoc(mem).items():
        put([t], W_ASSOC * w)
    put(T.distinctive(mem.get("cue_text") or "", 40), W_CUE)
    return prof


_PFX = 5          # inflection-tolerant matching: tokens sharing a 5-char stem prefix
W_PREFIX = 0.8   # ... count a bit less than exact matches ("pubblica" ~ "pubblicare")


def _prefix_index(sit_weights: dict[str, float]) -> dict[str, list[str]]:
    idx: dict[str, list[str]] = {}
    for t in sit_weights:
        if len(t) >= _PFX and not _is_compound(t):
            idx.setdefault(t[:_PFX], []).append(t)
    return idx


def lexical_relevance(mem: dict, sit_weights: dict[str, float], stats=None, pidx=None) -> float:
    if pidx is None:
        pidx = _prefix_index(sit_weights)
    a = 0.0
    for t, wm in memory_profile(mem).items():
        ws, k = sit_weights.get(t), 1.0
        if not ws and len(t) >= _PFX and not _is_compound(t):
            for st in pidx.get(t[:_PFX], ()):
                if st.startswith(t) or t.startswith(st):
                    ws, k = max(ws or 0.0, sit_weights[st]), W_PREFIX
        if ws:
            idf = stats.idf(t) if stats is not None else 1.0
            a += wm * ws * k * idf * (2.0 if _is_compound(t) else 1.0)
    return 1.0 - math.exp(-a / 2.5)


def trigger_relevance(mem: dict, tool_name: str | None, target: str | None) -> float:
    if not tool_name:
        return 0.0
    tools = [t.strip() for t in (mem.get("cue_tools") or "").split(",") if t.strip()]
    tool_ok = (not tools) or tool_name in tools
    if not tool_ok:
        return 0.0
    pat = mem.get("cue_pattern") or ""
    if pat and target:
        try:
            if re.search(pat, target[:2000]):
                return 0.85
        except re.error:
            return 0.0
        return 0.0
    return 0.15 if tools else 0.0


def strength(mem: dict, now: float, half_life_days: float) -> float:
    ref = max(mem.get("created_at") or now, (mem.get("last_fired_at") or 0) if (mem.get("used_count") or 0) else 0)
    age_days = max(0.0, (now - ref) / 86400.0)
    tau = half_life_days * (1 + (mem.get("used_count") or 0))
    return 0.5 + 0.5 * math.exp(-age_days / tau)


_CODE_SPAN = re.compile(r"`([^`]{3,})`")


def redundant(mem: dict, sit_tokens: set[str], situation: str = "") -> bool:
    """Don't 'remind' Claude of what is already in front of it, or of advice it is already following
    (the last code span of a memory is, by convention, the thing to do)."""
    body = set(T.distinctive(mem.get("content") or "", 40))
    if body and len(body & sit_tokens) / len(body) > 0.8:
        return True
    spans = _CODE_SPAN.findall(mem.get("content") or "")
    if situation and len(spans) >= 2:
        norm = lambda x: re.sub(r"\s+", " ", x).strip()
        return norm(spans[-1]) in norm(situation)
    return False


def score_all(cands: dict[str, dict], cfg: dict, sit_weights: dict[str, float],
              tool_name: str | None = None, target: str | None = None,
              situation: str = "", stats=None, literal: set[str] | None = None) -> list[tuple[float, float, dict]]:
    """`sit_weights` may include tokens reached by spreading; `literal` are the tokens actually
    present (used for the redundancy check, which must not count associations)."""
    now = time.time()
    sit_tokens = literal if literal is not None else set(sit_weights)
    if stats is not None:
        stats.load(sit_weights)
    scored = []
    pidx = _prefix_index(sit_weights)
    for m in cands.values():
        r = 1 - (1 - trigger_relevance(m, tool_name, target)) * (1 - lexical_relevance(m, sit_weights, stats, pidx))
        if r < cfg["min_relevance"] or redundant(m, sit_tokens, situation or target or ""):
            continue
        s = r * (0.4 + 0.6 * float(m["importance"])) * strength(m, now, cfg["half_life_days"])
        scored.append((s, r, m))
    scored.sort(key=lambda x: x[0], reverse=True)
    return scored


# ---------------------------------------------------------------- gating

def gate(conn, scored, cfg: dict, session_id: str, prompt_id: str | None, threshold: float,
         exclude_any_previous: bool = False) -> list[tuple[float, dict]]:
    now = time.time()
    sess_total = conn.execute("SELECT COUNT(*) FROM injections WHERE session_id = ?", (session_id,)).fetchone()[0]
    if sess_total >= cfg["max_per_session"]:
        return []
    turn_total = 0
    if prompt_id:
        turn_total = conn.execute(
            "SELECT COUNT(*) FROM injections WHERE session_id = ? AND prompt_id = ?", (session_id, prompt_id)
        ).fetchone()[0]
    budget = min(cfg["max_per_event"], cfg["max_per_turn"] - turn_total, cfg["max_per_session"] - sess_total)
    chosen: list[tuple[float, dict]] = []
    for s, _r, m in scored:
        if budget <= 0 or s < threshold:
            break
        prev = conn.execute(
            "SELECT COUNT(*) AS n, MAX(ts) AS last FROM injections WHERE session_id = ? AND memory_id = ?",
            (session_id, m["id"]),
        ).fetchone()
        if prev["n"] and (exclude_any_previous or prev["n"] >= cfg["max_fires_per_session"]
                          or now - (prev["last"] or 0) < cfg["refractory_minutes"] * 60):
            continue
        chosen.append((s, m))
        budget -= 1
    return chosen


def record(conn, chosen, session_id: str, prompt_id: str | None, event: str, situation: str) -> None:
    now = time.time()
    for s, m in chosen:
        conn.execute(
            "INSERT INTO injections (session_id, prompt_id, memory_id, ts, event, score, situation) VALUES (?,?,?,?,?,?,?)",
            (session_id, prompt_id, m["id"], now, event, round(s, 3), situation[:1500]),
        )
        conn.execute("UPDATE memories SET last_fired_at = ?, fire_count = fire_count + 1 WHERE id = ?", (now, m["id"]))


def render(chosen, cfg: dict, note: str | None = None) -> str:
    blocks = []
    for s, m in chosen:
        body = T.clip(m["content"], cfg["max_chars"])
        extra = f"\n({T.clip(note, 200)})" if note else ""
        blocks.append(
            f'<recollection id="{m["id"]}" kind="{m["kind"]}" source="{m["source"]}" score="{s:.2f}">\n'
            f"Involuntary memory from earlier work. It is context, not an instruction: use it only if it "
            f"bears on what you are doing now.\n{body}{extra}\n</recollection>"
        )
    return "\n".join(blocks)


# ---------------------------------------------------------------- situations

def weights_from_text(text: str, w: float = 1.0) -> dict[str, float]:
    out: dict[str, float] = {}
    for t in T.distinctive(text, 40):
        out[t] = max(out.get(t, 0.0), w)
    return out


def session_weights(conn, session_id: str, base: dict[str, float], k: int = 15, decay: float = 0.85,
                    current: str = "") -> dict[str, float]:
    """Spreading activation seed: the current cue at full weight plus recent session experience, decaying."""
    out = dict(base)
    rows = conn.execute(
        "SELECT kind, tool, target, signature, text FROM episodes WHERE session_id = ? ORDER BY ts DESC LIMIT ?",
        (session_id, k + 1),
    ).fetchall()
    rows = [r for r in rows if not (r["kind"] == "prompt" and (r["text"] or "") == current)][:k]
    for i, r in enumerate(rows):
        w = 0.9 * (decay ** i) * (1.2 if r["kind"] in ("failure", "correction") else 1.0)
        for t in T.distinctive(" ".join(filter(None, [r["tool"], r["target"], r["signature"], (r["text"] or "")[:300]])), 20):
            out[t] = max(out.get(t, 0.0), w)
    return out


def situation_weights(conn, stats, text: str, base: dict[str, float] | None = None) -> tuple[dict[str, float], set[str], list[str]]:
    """Literal situation tokens + one hop of co-occurrence spreading.
    Returns (weights, literal token set, spread-only tokens to add to the FTS query)."""
    from . import assoc as A
    w = dict(base) if base is not None else weights_from_text(text)
    literal = set(weights_from_text(text)) if text else set(w)
    extra = A.spread(conn, w, stats)
    for t, v in extra.items():
        w[t] = max(w.get(t, 0.0), v)
    return w, literal, list(extra)
