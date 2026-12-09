"""Encoding side: what gets remembered, and how importance moves.

Importance is never scored by an LLM. It starts from the *source* of a memory
(explicit > correction > failure > llm-distilled > heuristic) and then moves only
with evidence: was the recollection actually used when it surfaced?
"""
from __future__ import annotations

import re
import time

from . import db as D
from . import assoc as A
from . import llm
from . import text as T


# ---------------------------------------------------------------- prompts

def on_prompt(conn, cfg, *, session_id, prompt_id, project, prompt: str) -> None:
    D.log_episode(conn, session_id=session_id, prompt_id=prompt_id, project=project, kind="prompt", text=prompt)
    m = T.EXPLICIT_REMEMBER.match(prompt or "")
    if m:
        content = T.clip(m.group(1), 600)
        D.add_memory(conn, project=project, kind="preference", content=content, source="explicit",
                     importance=cfg["importance_by_source"]["explicit"],
                     cue_text=" ".join(T.distinctive(content, 15)))
        return
    if T.CORRECTION_MARKERS.search(prompt or ""):
        # What was Claude doing when it got corrected? That's the cue for next time.
        recent = conn.execute(
            """SELECT tool, target FROM episodes WHERE session_id = ? AND kind IN ('tool','failure')
               ORDER BY ts DESC LIMIT 3""", (session_id,)).fetchall()
        ctx = " ; ".join(f"{r['tool']}: {T.clip(r['target'], 120)}" for r in recent if r["target"])
        D.log_episode(conn, session_id=session_id, prompt_id=prompt_id, project=project, kind="correction",
                      target=ctx, text=prompt)


# ---------------------------------------------------------------- tools

def on_failure(conn, cfg, *, session_id, prompt_id, project, tool, tool_input, error) -> str:
    target = T.tool_match_target(tool, tool_input)
    sig = T.error_signature(error)
    D.log_episode(conn, session_id=session_id, prompt_id=prompt_id, project=project, kind="failure",
                  tool=tool, target=target, signature=sig, text=T.clip(error, 1500))
    return sig


def _same_action(tool: str, failed_target: str, ok_target: str) -> bool:
    if tool == "Bash":
        return T.command_head(failed_target) == T.command_head(ok_target) != ""
    return failed_target == ok_target


def _normalise_cmd(c: str) -> str:
    return re.sub(r"\s+", " ", (c or "").strip())


def on_success(conn, cfg, *, session_id, prompt_id, project, tool, tool_input) -> str | None:
    """Log the action; if it fixes a recent failure of the same action in a *different* way,
    that difference is a lesson worth keeping (heuristic, no LLM)."""
    target = T.tool_match_target(tool, tool_input)
    D.log_episode(conn, session_id=session_id, prompt_id=prompt_id, project=project, kind="tool",
                  tool=tool, target=target)
    if tool != "Bash":
        return None
    since = time.time() - 15 * 60
    fails = conn.execute(
        """SELECT id, target, signature FROM episodes
           WHERE session_id = ? AND kind = 'failure' AND tool = ? AND ts > ? AND consolidated = 0
           ORDER BY ts DESC LIMIT 5""", (session_id, tool, since)).fetchall()
    for f in fails:
        if not _same_action(tool, f["target"], target):
            continue
        if _normalise_cmd(f["target"]) == _normalise_cmd(target):
            continue  # same command now passes: something else changed (code), not a command lesson
        head = T.command_head(f["target"])
        content = (f"`{T.clip(f['target'], 160)}` failed ({T.clip(f['signature'], 160)}). "
                   f"What worked instead: `{T.clip(target, 200)}`")
        mid = D.add_memory(
            conn, project=project, kind="lesson", content=content, source="heuristic",
            importance=cfg["importance_by_source"]["heuristic"], cue_tools="Bash",
            # match the same executable/subcommand, also behind VAR=value prefixes
            cue_pattern=r"(^|[;&|(]\s*)([A-Za-z_]\w*=\S*\s+)*" + re.escape(head) + r"(\s|$)",
            cue_text=" ".join(T.distinctive(head + " " + f["signature"], 15)),
        )
        D.log_episode(conn, session_id=session_id, prompt_id=prompt_id, project=project, kind="resolution",
                      tool=tool, target=target, signature=f["signature"], text=f"fixes failure #{f['id']} -> {mid}")
        return mid
    return None


# ---------------------------------------------------------------- feedback

def feedback(conn, cfg, *, session_id, last_assistant_message: str = "") -> dict:
    """Was each pending recollection used? Proxy: its *novel* tokens (not already in the situation
    that triggered it) show up in what Claude said or did afterwards."""
    pending = conn.execute(
        """SELECT i.id AS inj_id, i.memory_id, i.ts, i.situation, m.* FROM injections i
           JOIN memories m ON m.id = i.memory_id WHERE i.session_id = ? AND i.outcome IS NULL""",
        (session_id,)).fetchall()
    stats = {"used": 0, "ignored": 0}
    corpus = A.Stats(conn)
    for p in pending:
        after = conn.execute(
            "SELECT target, text FROM episodes WHERE session_id = ? AND ts >= ? AND kind IN ('tool','failure','resolution')",
            (session_id, p["ts"])).fetchall()
        evidence = set(T.tokens(last_assistant_message or ""))
        for a in after:
            evidence |= set(T.tokens((a["target"] or "") + " " + (a["text"] or "")[:300]))
        novel = set(T.distinctive(p["content"], 40)) - set(T.tokens(p["situation"] or ""))
        hit = len(novel & evidence)
        used = bool(novel) and (hit >= 2 or hit / len(novel) >= 0.34)
        # Hebbian: the words that summoned a useful memory become part of how it is summoned.
        A.hebbian(conn, p, p["situation"] or "", used, corpus)
        if used:
            conn.execute("UPDATE injections SET outcome = 'used' WHERE id = ?", (p["inj_id"],))
            conn.execute("UPDATE memories SET used_count = used_count + 1, importance = MIN(1.0, importance + ?) WHERE id = ?",
                         (cfg["used_bonus"], p["memory_id"]))
            stats["used"] += 1
        else:
            conn.execute("UPDATE injections SET outcome = 'ignored' WHERE id = ?", (p["inj_id"],))
            conn.execute("UPDATE memories SET ignored_count = ignored_count + 1, importance = MAX(0.0, importance - ?) WHERE id = ?",
                         (cfg["ignored_penalty"], p["memory_id"]))
            stats["ignored"] += 1
    conn.execute("UPDATE memories SET active = 0 WHERE importance < ?", (cfg["deactivate_below"],))
    return stats


# ---------------------------------------------------------------- consolidation

CONSOLIDATE_PROMPT = """You are the memory-consolidation process of a coding agent (Claude Code).
Below is raw experience from one work session in project {project}. Extract at most 3 DURABLE lessons
that would help the agent in a FUTURE session, e.g. user preferences/corrections, project-specific
gotchas, commands that fail and their working alternative. Skip anything obvious, one-off or already
generic best practice. Never store secrets, tokens, passwords or personal data.

For each lesson give a prospective cue: describe WHEN it should come back to mind (the situation,
not the topic), and optionally a regex that would match the command or file path of the triggering
tool call.

Return ONLY a JSON array (possibly empty) of objects:
{{"content": "<imperative, <= 250 chars, self-contained>",
  "kind": "lesson|preference|warning|fact",
  "scope": "project|global",
  "derived_from": "correction|failure|other",
  "cue_text": "<when this should surface, <= 25 words>",
  "cue_tools": ["Bash"|"Edit"|"Write"|...] ,
  "cue_pattern": "<python regex on command or file path, or empty>",
  "synonyms": ["<8-15 other words or short phrases for the same situation, mixing the user's language
               and English: verbs the user might use, tool and command names, error words>"],
  "situations": ["<3-5 short concrete examples: a user request, a shell command or a file path
                 where this should come back>"]}}

EXPERIENCE (oldest first):
{episodes}

LAST ASSISTANT MESSAGE:
{last}
"""


def _expansion_text(it: dict) -> str:
    syn = [str(x) for x in (it.get("synonyms") or []) if isinstance(x, (str, int, float))][:20]
    sit = [str(x) for x in (it.get("situations") or []) if isinstance(x, (str, int, float))][:6]
    return T.clip(" ; ".join(syn) + (" | " + " | ".join(sit) if sit else ""), 1500) if (syn or sit) else ""


def _valid_regex(p: str) -> str:
    if not p or len(p) > 200:
        return ""
    try:
        re.compile(p)
        return p
    except re.error:
        return ""


def consolidate(conn, cfg, *, session_id: str, project: str, last_assistant_message: str = "") -> list[str]:
    rows = conn.execute(
        """SELECT id, kind, tool, target, signature, text FROM episodes
           WHERE session_id = ? AND consolidated = 0 ORDER BY ts""", (session_id,)).fetchall()
    salient = [r for r in rows if r["kind"] in ("correction", "failure", "resolution")]
    kinds = [r["kind"] for r in salient]
    # A single failing test run is not worth a model call; a correction or a fix is.
    worth_it = "correction" in kinds or "resolution" in kinds or kinds.count("failure") >= 2
    if len(salient) < cfg["consolidate_min_episodes"] or not worth_it:
        return []
    created: list[str] = []
    if llm.available(cfg):
        lines = []
        for r in rows[-60:]:
            if r["kind"] == "tool":
                lines.append(f"- tool {r['tool']}: {T.clip(r['target'], 160)}")
            elif r["kind"] == "failure":
                lines.append(f"- FAILED {r['tool']}: {T.clip(r['target'], 160)} -> {T.clip(r['text'], 300)}")
            elif r["kind"] == "correction":
                lines.append(f"- USER CORRECTION (while: {T.clip(r['target'], 160)}): {T.clip(r['text'], 400)}")
            elif r["kind"] == "prompt":
                lines.append(f"- user: {T.clip(r['text'], 300)}")
            elif r["kind"] == "resolution":
                lines.append(f"- resolved with: {T.clip(r['target'], 160)}")
        out = llm.ask(cfg, CONSOLIDATE_PROMPT.format(project=project, episodes="\n".join(lines),
                                                     last=T.clip(last_assistant_message, 1200)))
        items = llm.parse_json(out, list) or []
        src_imp = cfg["importance_by_source"]
        for it in items[:3]:
            if not isinstance(it, dict) or not it.get("content"):
                continue
            derived = it.get("derived_from", "other")
            imp = src_imp["correction"] if derived == "correction" else src_imp["failure"] if derived == "failure" else src_imp["llm"]
            tools = it.get("cue_tools") or []
            mid = D.add_memory(
                conn, project="*" if it.get("scope") == "global" else project,
                kind=it.get("kind") if it.get("kind") in ("lesson", "preference", "warning", "fact") else "lesson",
                content=T.clip(str(it["content"]), 400), source="llm", importance=imp,
                cue_tools=",".join(t for t in tools if isinstance(t, str))[:200],
                cue_pattern=_valid_regex(str(it.get("cue_pattern") or "")),
                cue_text=T.clip(str(it.get("cue_text") or ""), 300),
                cue_expansion=_expansion_text(it),
            )
            if mid:
                created.append(mid)
    else:
        # No LLM: a user's correction is already a lesson, in the user's own words.
        for r in salient:
            if r["kind"] == "correction":
                # If the user names the very command Claude had just run ("no, don't use npm"), that
                # command becomes an exact trigger for next time.
                said = set(T.tokens(r["text"]))
                heads = []
                for mm in re.finditer(r"(?:^|; )Bash: (.*?)(?= ; |$)", r["target"] or ""):
                    h = T.command_head(mm.group(1), 1)
                    if h and h.lower() in said and h not in heads:
                        heads.append(h)
                pattern = (r"(^|[;&|(]\s*)([A-Za-z_]\w*=\S*\s+)*(" + "|".join(map(re.escape, heads)) + r")(\s|$)") if heads else ""
                mid = D.add_memory(conn, project=project, kind="preference", content=T.clip(r["text"], 400),
                                   source="correction", importance=cfg["importance_by_source"]["correction"],
                                   cue_tools="Bash" if heads else "", cue_pattern=pattern,
                                   # cue from the user's own words only: what Claude happened to be doing
                                   # when corrected is often unrelated to the correction itself
                                   cue_text=" ".join(T.distinctive(r["text"], 20)))
                if mid:
                    created.append(mid)
    ids = [r["id"] for r in rows]
    if ids:
        conn.execute(f"UPDATE episodes SET consolidated = 1 WHERE id IN ({','.join('?' * len(ids))})", ids)
    return created


def prune(conn, keep_days: int = 30) -> None:
    now = time.time()
    conn.execute("DELETE FROM episodes WHERE consolidated = 1 AND ts < ?", (now - keep_days * 86400,))
    conn.execute("DELETE FROM episodes WHERE consolidated = 0 AND ts < ?", (now - 7 * 86400,))


# ---------------------------------------------------------------- cue expansion (background)

EXPAND_PROMPT = """You maintain the associative index of a coding agent's memory. For each memory
below, list other ways the SAME situation could show up, so the memory can be recalled even when none
of its own words are used.

For each memory return:
- "synonyms": 8-15 words or short phrases, mixing the user's language and English: verbs the user
  might use, nouns, tool/command names, error words. No generic filler (do, use, file, code).
- "situations": 3-5 short concrete examples: a user request, a shell command or a file path in
  which this memory should come back.

Return ONLY a JSON array: [{{"id": "<id>", "synonyms": [...], "situations": [...]}}]

MEMORIES:
{items}
"""


def expand_pending(conn, cfg, batch: int = 8) -> int:
    """Memories written without a model (explicit, corrections, heuristic lessons) get their cue
    expansion here, in one batched background call. Runtime recall stays model-free."""
    if not llm.available(cfg):
        return 0
    rows = conn.execute(
        """SELECT id, kind, content, cue_text FROM memories
           WHERE active = 1 AND expanded_at IS NULL ORDER BY importance DESC, created_at DESC LIMIT ?""",
        (batch,)).fetchall()
    if not rows:
        return 0
    items = "\n".join(
        f'- id={r["id"]} ({r["kind"]}): {T.clip(r["content"], 300)}'
        + (f' [when: {T.clip(r["cue_text"], 150)}]' if r["cue_text"] else "") for r in rows)
    out = llm.parse_json(llm.ask(cfg, EXPAND_PROMPT.format(items=items)), list)
    if out is None:
        return 0  # model unavailable or unparsable: retry at the next Stop
    by_id = {str(it.get("id")): it for it in out if isinstance(it, dict)}
    n = 0
    for r in rows:
        exp = _expansion_text(by_id.get(r["id"], {}))
        D.set_expansion(conn, r["id"], exp)  # empty is fine: it marks the memory as done
        n += bool(exp)
    return n
