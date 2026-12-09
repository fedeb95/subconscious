#!/usr/bin/env python3
"""The optional LLM path (consolidation + slow-path gate), with a mock model instead of `claude -p`."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "plugins" / "subconscious"
HOOK, CLI = ROOT / "scripts" / "hook.py", ROOT / "scripts" / "cli.py"
DATA, PROJECT = tempfile.mkdtemp(prefix="subcon-llm-"), tempfile.mkdtemp(prefix="proj-")
(Path(DATA) / "config.json").write_text(json.dumps({"llm_command": [sys.executable, str(Path(__file__).resolve().parent / "mock_llm.py")]}))
ENV = dict(os.environ, SUBCON_DATA=DATA, SUBCON_OPT_USE_LLM="true")
FAILED = 0


def hook(event, payload):
    p = subprocess.run([sys.executable, str(HOOK), event], input=json.dumps({"cwd": PROJECT, **payload}),
                       capture_output=True, text=True, env=ENV, timeout=60)
    return p.returncode, p.stdout, p.stderr


def check(name, cond, detail=""):
    global FAILED
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"\n     {detail}"))
    FAILED += 0 if cond else 1


S = {"session_id": "S"}
hook("posttool", {**S, "prompt_id": "p1", "tool_name": "Bash", "tool_input": {"command": "npm install"}})
hook("prompt", {**S, "prompt_id": "p2", "prompt": "no, use pnpm here, not npm"})
hook("stop", {**S, "stop_hook_active": False, "last_assistant_message": "Switched to pnpm."})
listing = subprocess.run([sys.executable, str(CLI), "--data", DATA, "--cwd", PROJECT, "list"],
                         capture_output=True, text=True, env=ENV).stdout
print(listing)
check("LLM consolidation stores a lesson with a prospective cue", "pnpm-lock.yaml" in listing and "/llm/" in listing, listing)
check("importance comes from the source (correction=0.80), not from the model", "imp=0.80" in listing, listing)
check("invalid regex from the model is dropped, memory kept", "Bad regex" in listing and "[unclosed" not in listing, listing)

code, out, _ = hook("pretool", {"session_id": "T", "prompt_id": "t1", "tool_name": "Bash",
                                "tool_input": {"command": "yarn add left-pad"}})
check("model-written trigger fires on `yarn add`", "pnpm" in out, out)

subprocess.run([sys.executable, str(CLI), "--data", DATA, "--cwd", PROJECT, "add",
                "Deploy to staging only via `make deploy-staging`.", "--when", "deploying to staging kubectl"],
               capture_output=True, env=ENV)
hook("posttool", {"session_id": "U", "prompt_id": "u0", "tool_name": "Bash", "tool_input": {"command": "kubectl get pods -n dev"}})
code, _, err = hook("deep", {"session_id": "U", "prompt_id": "u1", "prompt": "now deploy it to staging with kubectl"})
check("slow path: model approves the interruption and adds why it applies", code == 2 and "about to deploy" in err, f"{code} {err}")

err_log = Path(DATA) / "errors.log"
check("no errors logged", not err_log.exists(), err_log.read_text() if err_log.exists() else "")
print("ALL PASSED" if not FAILED else f"{FAILED} FAILED")
sys.exit(1 if FAILED else 0)
