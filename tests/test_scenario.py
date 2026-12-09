#!/usr/bin/env python3
"""End-to-end scenario: drives hook.py exactly as Claude Code would (JSON on stdin, one process per
event) across several sessions, with the LLM disabled so it is deterministic.

    python3 tests/test_scenario.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "plugins" / "subconscious"
HOOK = ROOT / "scripts" / "hook.py"
CLI = ROOT / "scripts" / "cli.py"

DATA = tempfile.mkdtemp(prefix="subcon-test-")
PROJECT = tempfile.mkdtemp(prefix="proj-")
(Path(PROJECT) / ".git").mkdir()
ENV = dict(os.environ, SUBCON_DATA=DATA, SUBCON_OPT_USE_LLM="false", SUBCON_DEBUG="1")
ENV.pop("SUBCON_INTERNAL", None)

FAILED = 0


def hook(event: str, payload: dict) -> tuple[int, str, str]:
    payload = {"cwd": PROJECT, "transcript_path": "/dev/null", "permission_mode": "default", **payload}
    p = subprocess.run([sys.executable, str(HOOK), event], input=json.dumps(payload),
                       capture_output=True, text=True, env=ENV, timeout=30)
    return p.returncode, p.stdout, p.stderr


def ctx_of(stdout: str) -> str:
    if not stdout.strip():
        return ""
    return json.loads(stdout)["hookSpecificOutput"]["additionalContext"]


def cli(*args) -> str:
    return subprocess.run([sys.executable, str(CLI), "--data", DATA, "--cwd", PROJECT, *args],
                          capture_output=True, text=True, env=ENV).stdout


def check(name: str, cond: bool, detail: str = "") -> None:
    global FAILED
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"\n     {detail}"))
    FAILED += 0 if cond else 1


def bash(cmd):
    return {"tool_name": "Bash", "tool_input": {"command": cmd}}


# ---------------------------------------------------------------- session A: experience
A = {"session_id": "A"}
hook("prompt", {**A, "prompt_id": "a1", "prompt": "run the test suite and fix what breaks"})
hook("failure", {**A, "prompt_id": "a1", **bash("pytest tests/"), "hook_event_name": "PostToolUseFailure",
                 "error": "Exit code 1\nImportError while importing test module '/home/u/proj/tests/test_api.py'.\n"
                          "ModuleNotFoundError: No module named 'app'"})
hook("posttool", {**A, "prompt_id": "a1", **bash("PYTHONPATH=src pytest tests/ -q")})
hook("posttool", {**A, "prompt_id": "a1", **bash("npm install")})   # Claude reaches for npm...
hook("prompt", {**A, "prompt_id": "a2",
                "prompt": "no, non usare npm in questo repo: usa sempre pnpm, il lockfile è pnpm-lock.yaml"})
hook("posttool", {**A, "prompt_id": "a2", **bash("pnpm install")})
code, out, _ = hook("stop", {**A, "stop_hook_active": False, "last_assistant_message": "Fixed: tests pass with PYTHONPATH=src."})
hook("prompt", {**A, "prompt_id": "a3",
                "prompt": "ricorda che il deploy su staging si fa solo con make deploy-staging, mai con kubectl apply diretto"})
hook("stop", {**A, "stop_hook_active": False, "last_assistant_message": "Ok."})

listing = cli("list")
print("\n--- memories after session A ---\n" + listing)
check("heuristic lesson from failure->fix", "PYTHONPATH=src" in listing and "heuristic" in listing, listing)
check("user correction stored (no LLM)", "pnpm" in listing and "correction" in listing, listing)
check("explicit 'ricorda che' stored", "deploy-staging" in listing and "explicit" in listing, listing)

# a hand-curated memory with a precise trigger, as /subconscious:remember would write it
print(cli("add", "Migrations are generated with `alembic revision --autogenerate`, never hand-written.",
          "--when", "creating or editing a database migration file", "--tool", "Write", "--tool", "Edit",
          "--pattern", r"migrations/versions/", "--kind", "warning"))

# ---------------------------------------------------------------- session B: involuntary recall
B = {"session_id": "B"}
code, out, _ = hook("pretool", {**B, "prompt_id": "b1", **bash("pytest tests/unit -x")})
c = ctx_of(out)
check("PreToolUse: lesson surfaces before running pytest", "PYTHONPATH=src" in c, out)

code, out, _ = hook("pretool", {**B, "prompt_id": "b1", **bash("pytest tests/unit -x")})
check("refractory: same memory not repeated right away", ctx_of(out) == "", out)

code, out, _ = hook("pretool", {"session_id": "B2", "prompt_id": "x", **bash("PYTHONPATH=src pytest tests/ -q")})
check("no reminder when the advice is already being followed", "PYTHONPATH" not in ctx_of(out), out)

code, out, _ = hook("pretool", {**B, "prompt_id": "b2", **bash("npm install lodash")})
c = ctx_of(out)
check("PreToolUse: user correction surfaces before `npm install`", "pnpm" in c, out)

code, out, _ = hook("pretool", {**B, "prompt_id": "b3", "tool_name": "Write",
                                "tool_input": {"file_path": f"{PROJECT}/alembic/migrations/versions/0042_users.py",
                                               "content": "def upgrade(): ..."}})
c = ctx_of(out)
check("PreToolUse: trigger regex fires on a migration file write", "alembic revision" in c, out)

code, out, _ = hook("pretool", {**B, "prompt_id": "b4", **bash("ls -la src/")})
check("silence by default on unrelated actions", ctx_of(out) == "", out)

code, out, _ = hook("prompt", {**B, "prompt_id": "b5", "prompt": "deploy the new build to staging please"})
c = ctx_of(out)
check("UserPromptSubmit: deploy memory surfaces on a related request", "deploy-staging" in c, out)

code, out, _ = hook("prompt", {**B, "prompt_id": "b6", "prompt": "what's the weather like in Rome"})
check("UserPromptSubmit: silence on unrelated prompt", ctx_of(out) == "", out)

# Claude follows the pytest advice, ignores nothing else: feedback at Stop
hook("posttool", {**B, "prompt_id": "b6", **bash("PYTHONPATH=src pytest tests/unit -x")})
hook("stop", {**B, "stop_hook_active": False,
              "last_assistant_message": "Ran the suite with PYTHONPATH=src as before; all green."})
log = cli("log")
print("\n--- intrusion log after session B ---\n" + log)
check("feedback: followed recollection marked used", "outcome=used" in log, log)
check("feedback: unheeded recollection marked ignored", "outcome=ignored" in log, log)

# ---------------------------------------------------------------- session C: recall after an error
C = {"session_id": "C"}
code, out, _ = hook("failure", {**C, "prompt_id": "c1", **bash("pytest"),
                                "error": "Exit code 2\nModuleNotFoundError: No module named 'app'"})
c = ctx_of(out)
check("PostToolUseFailure: same error brings the fix back", "PYTHONPATH=src" in c, out)

# ---------------------------------------------------------------- session D: slow path (spreading activation)
D = {"session_id": "D"}
# Claude has just deployed to dev; the user's next request mentions only "staging". The prompt alone
# is too weak for the fast path, but together with recent activity it activates the deploy memory.
hook("posttool", {**D, "prompt_id": "d0", **bash("make deploy-dev")})
hook("posttool", {**D, "prompt_id": "d0", **bash("kubectl rollout status deploy/api -n dev")})
code, out, _ = hook("prompt", {**D, "prompt_id": "d1", "prompt": "looks good, now ship it to staging too"})
check("fast path stays silent on the weak cue", ctx_of(out) == "", out)
code, out, err = hook("deep", {**D, "prompt_id": "d1", "prompt": "looks good, now ship it to staging too"})
check("deep path wakes Claude (exit 2) using session context", code == 2 and "deploy-staging" in err,
      f"code={code} err={err} out={out}")
code, out, err = hook("deep", {**D, "prompt_id": "d2",
                               "prompt": "and once more: ship it to staging too, after the dev rollout"})
check("deep path never repeats itself in a session", code == 0, f"code={code} err={err}")

# ---------------------------------------------------------------- robustness
p = subprocess.run([sys.executable, str(HOOK), "pretool"], input="not json", capture_output=True, text=True, env=ENV)
check("malformed input never breaks Claude Code", p.returncode == 0 and p.stdout == "", p.stdout + p.stderr)
p = subprocess.run([sys.executable, str(HOOK), "pretool"], input=json.dumps({**B, **bash("pytest")}),
                   capture_output=True, text=True, env={**ENV, "SUBCON_INTERNAL": "1"})
check("recursion guard: internal LLM calls are invisible to the hooks", p.stdout == "", p.stdout)

# ---------------------------------------------------------------- precompact
code, out, _ = hook("precompact", {**B, "trigger": "auto", "custom_instructions": None})
check("PreCompact: compaction instructions keep corrections and used memories", "PYTHONPATH" in out and code == 0, out)

# ---------------------------------------------------------------- latency of the synchronous path
import sqlite3  # noqa: E402
sys.path.insert(0, str(ROOT / "scripts"))
from subcon import db as Dmod  # noqa: E402

conn = Dmod.connect(Path(DATA))
words = "alpha beta gamma delta epsilon zeta theta kappa lambda sigma omega docker compose redis kafka".split()
for i in range(2000):
    w = " ".join(words[(i * 7 + k) % len(words)] for k in range(6))
    Dmod.add_memory(conn, project=Dmod.project_key(PROJECT), kind="fact", content=f"synthetic memory {i}: {w}",
                    source="heuristic", importance=0.5, cue_text=w,
                    cue_tools="Bash" if i % 10 == 0 else "", cue_pattern=rf"^tool{i}\b" if i % 10 == 0 else "")
conn.close()
times = []
for i in range(10):
    t0 = time.perf_counter()
    hook("pretool", {"session_id": f"L{i}", "prompt_id": "x", **bash("docker compose up redis kafka")})
    times.append((time.perf_counter() - t0) * 1000)
times.sort()
print(f"\nPreToolUse latency with ~2000 memories (process start included): median {times[5]:.0f} ms, max {times[-1]:.0f} ms")
check("fast path stays well under the hook timeout", times[5] < 400, str(times))

err = Path(DATA) / "errors.log"
check("no errors logged", not err.exists() or not err.read_text().strip(), err.read_text() if err.exists() else "")
print(f"\n{'ALL PASSED' if not FAILED else f'{FAILED} FAILED'}   (data: {DATA})")
sys.exit(1 if FAILED else 0)
