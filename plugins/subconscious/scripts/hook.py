#!/usr/bin/env python3
"""Single entry point for every Subconscious hook:  hook.py <event>  (JSON payload on stdin).

Rules that never bend:
  * never break Claude Code: any exception is logged and the hook exits 0 with no output;
  * silence is the default: output only when a memory clears the bar;
  * only `deep` may interrupt (exit 2, via asyncRewake), and only after an even higher bar.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from subcon import assoc as A  # noqa: E402
from subcon import config as C  # noqa: E402
from subcon import db as D  # noqa: E402
from subcon import encode as E  # noqa: E402
from subcon import llm  # noqa: E402
from subcon import recall as R  # noqa: E402
from subcon import text as T  # noqa: E402


def emit(event_name: str, context: str) -> None:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event_name, "additionalContext": context}},
                     ensure_ascii=False))


def ctx(payload: dict):
    ddir = C.data_dir()
    cfg = C.load(ddir)
    conn = D.connect(ddir)
    return ddir, cfg, conn, payload.get("session_id") or "nosession", payload.get("prompt_id"), \
        D.project_key(payload.get("cwd"))


# ---------------------------------------------------------------- fast path (synchronous)

def fast_recall(conn, cfg, sid, pid, proj, situation: str, *, base=None, tool=None, target=None,
                hook_event: str, event: str) -> None:
    """Literal cue -> one hop of co-occurrence spreading -> candidates -> score -> gate -> inject."""
    stats = A.Stats(conn)
    w, literal, spread = R.situation_weights(conn, stats, situation, base)
    cands = R.candidates(conn, proj, situation, tool_name=tool, extra_tokens=spread)
    scored = R.score_all(cands, cfg, w, tool, target, situation=situation, stats=stats, literal=literal)
    chosen = R.gate(conn, scored, cfg, sid, pid, cfg["threshold"])
    if chosen:
        R.record(conn, chosen, sid, pid, event, situation)
        emit(hook_event, R.render(chosen, cfg))


def h_prompt(p: dict) -> int:
    _, cfg, conn, sid, pid, proj = ctx(p)
    prompt = p.get("prompt") or ""
    E.on_prompt(conn, cfg, session_id=sid, prompt_id=pid, project=proj, prompt=prompt)
    fast_recall(conn, cfg, sid, pid, proj, prompt, hook_event="UserPromptSubmit", event="prompt")
    return 0


def h_pretool(p: dict) -> int:
    _, cfg, conn, sid, pid, proj = ctx(p)
    tool, ti = p.get("tool_name") or "", p.get("tool_input") or {}
    fast_recall(conn, cfg, sid, pid, proj, T.tool_situation(tool, ti), tool=tool,
                target=T.tool_match_target(tool, ti), hook_event="PreToolUse", event="pretool")
    return 0


def h_failure(p: dict) -> int:
    _, cfg, conn, sid, pid, proj = ctx(p)
    tool, ti, err = p.get("tool_name") or "", p.get("tool_input") or {}, p.get("error") or ""
    if p.get("is_interrupt"):
        return 0
    sig = E.on_failure(conn, cfg, session_id=sid, prompt_id=pid, project=proj, tool=tool, tool_input=ti, error=err)
    w = R.weights_from_text(T.tool_situation(tool, ti))
    for t, v in R.weights_from_text(sig, 1.3).items():  # the error itself is the strongest cue
        w[t] = max(w.get(t, 0), v)
    fast_recall(conn, cfg, sid, pid, proj, T.tool_situation(tool, ti) + "\n" + sig, base=w, tool=tool,
                target=T.tool_match_target(tool, ti), hook_event="PostToolUseFailure", event="failure")
    return 0


# ---------------------------------------------------------------- slow path (asyncRewake)

GATE_PROMPT = """A coding agent just received this request from its user:
<request>{prompt}</request>
Recent session activity: {activity}

Its associative memory surfaced this note from earlier work:
<memory>{memory}</memory>

Would interrupting the agent with this note now clearly help it do this request better or avoid a
mistake? Be strict: tangential or merely related notes are NOT worth an interruption.
Reply ONLY with JSON: {{"interrupt": true|false, "why": "<= 20 words, how it applies now"}}"""


def h_deep(p: dict) -> int:
    time.sleep(1.5)  # let the fast path record its injections first, so we never repeat it
    _, cfg, conn, sid, pid, proj = ctx(p)
    prompt = p.get("prompt") or ""
    if len(prompt.strip()) < 12:
        return 0
    # Spreading activation: the prompt at full weight + decaying recent experience
    # + one hop along learned co-occurrence edges.
    stats = A.Stats(conn)
    w, literal, _ = R.situation_weights(
        conn, stats, prompt, R.session_weights(conn, sid, R.weights_from_text(prompt), current=prompt))
    top = [t for t, _ in sorted(w.items(), key=lambda kv: -kv[1])[:30]]
    scored = R.score_all(R.candidates(conn, proj, prompt, extra_tokens=top), cfg, w, situation=prompt,
                         stats=stats, literal=literal)
    # Second hop: entities (paths, identifiers) of strongly activated memories prime their neighbours.
    seeds: dict[str, float] = {}
    for _s, r, m in scored[:3]:
        if r >= 0.4:
            for t in T.distinctive(m["content"], 30):
                if any(c in t for c in "-_./"):
                    seeds[t] = 0.6 * r
    if seeds:
        seen = {m["id"] for _, _, m in scored}
        c2 = {k: v for k, v in R.candidates(conn, proj, "", extra_tokens=list(seeds)).items() if k not in seen}
        scored = sorted(scored + R.score_all(c2, cfg, seeds, stats=stats, literal=literal),
                        key=lambda x: x[0], reverse=True)
    chosen = R.gate(conn, scored, cfg, sid, pid, cfg["deep_threshold"], exclude_any_previous=True)
    if not chosen:
        return 0
    note = None
    if llm.available(cfg):
        acts = conn.execute("SELECT kind, tool, target FROM episodes WHERE session_id = ? ORDER BY ts DESC LIMIT 6",
                            (sid,)).fetchall()
        activity = "; ".join(f"{a['kind']} {a['tool'] or ''} {T.clip(a['target'] or '', 80)}" for a in acts) or "none"
        verdict = llm.parse_json(llm.ask(cfg, GATE_PROMPT.format(
            prompt=T.clip(prompt, 1500), activity=activity, memory=chosen[0][1]["content"])), dict)
        if not verdict or not verdict.get("interrupt"):
            return 0
        note = verdict.get("why")
    R.record(conn, chosen, sid, pid, "deep", prompt)
    sys.stderr.write(R.render(chosen, cfg, note) + "\n")
    return 2


# ---------------------------------------------------------------- background bookkeeping

def h_posttool(p: dict) -> int:
    _, cfg, conn, sid, pid, proj = ctx(p)
    E.on_success(conn, cfg, session_id=sid, prompt_id=pid, project=proj,
                 tool=p.get("tool_name") or "", tool_input=p.get("tool_input") or {})
    return 0


def h_stop(p: dict) -> int:
    if p.get("stop_hook_active"):
        return 0
    _, cfg, conn, sid, _pid, proj = ctx(p)
    last = p.get("last_assistant_message") or ""
    if last:
        E.feedback(conn, cfg, session_id=sid, last_assistant_message=last)  # + Hebbian update
    A.update_cooc(conn, sid)                                                  # learn word <-> action edges
    E.consolidate(conn, cfg, session_id=sid, project=proj, last_assistant_message=last)
    E.expand_pending(conn, cfg)                                               # cue expansion, batched
    if int(time.time()) % 20 == 0:
        E.prune(conn)
        A.prune_cooc(conn)
    return 0


def h_consolidate(p: dict) -> int:
    _, cfg, conn, sid, _pid, proj = ctx(p)
    A.update_cooc(conn, sid)
    E.consolidate(conn, cfg, session_id=sid, project=proj)
    E.expand_pending(conn, cfg)
    return 0


def h_precompact(p: dict) -> int:
    _, cfg, conn, sid, _pid, _proj = ctx(p)
    # Consolidate what compaction is about to blur, in a detached process (don't hold compaction up).
    try:
        child = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "consolidate"],
                                 stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True, text=True)
        child.stdin.write(json.dumps(p))
        child.stdin.close()
    except Exception:
        pass
    used = conn.execute(
        """SELECT DISTINCT m.content FROM injections i JOIN memories m ON m.id = i.memory_id
           WHERE i.session_id = ? AND i.outcome IS NOT 'ignored' ORDER BY i.ts DESC LIMIT 5""", (sid,)).fetchall()
    lines = ["When summarising, keep verbatim: every correction or standing preference the user stated in this "
             "session, and every command that failed together with what worked instead."]
    if used:
        lines.append("These recalled memories proved relevant in this session; keep them if still applicable:")
        lines += [f"- {T.clip(r['content'], 300)}" for r in used]
    print("\n".join(lines))
    return 0


HANDLERS = {
    "prompt": h_prompt, "pretool": h_pretool, "failure": h_failure, "deep": h_deep,
    "posttool": h_posttool, "stop": h_stop, "precompact": h_precompact, "consolidate": h_consolidate,
}


def main() -> int:
    if os.environ.get("SUBCON_INTERNAL") or os.environ.get("SUBCON_DISABLE"):
        return 0
    event = sys.argv[1] if len(sys.argv) > 1 else ""
    handler = HANDLERS.get(event)
    if not handler:
        return 0
    t0 = time.perf_counter()
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError:
        return 0
    try:
        code = handler(payload)
    except Exception:
        try:
            with open(C.data_dir() / "errors.log", "a") as f:
                f.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} {event}\n{traceback.format_exc()[-3000:]}\n")
        except Exception:
            pass
        return 0
    if os.environ.get("SUBCON_DEBUG"):
        with open(C.data_dir() / "timing.log", "a") as f:
            f.write(f"{event}\t{(time.perf_counter() - t0) * 1000:.1f}ms\texit={code}\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
