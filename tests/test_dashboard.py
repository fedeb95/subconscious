#!/usr/bin/env python3
"""Dashboard: file generation, embedded data, script-injection safety, live server on localhost."""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "plugins" / "subconscious"
HOOK, CLI = ROOT / "scripts" / "hook.py", ROOT / "scripts" / "cli.py"
DATA, PROJECT = tempfile.mkdtemp(prefix="subcon-dash-"), tempfile.mkdtemp(prefix="proj-")
(Path(PROJECT) / ".git").mkdir()
ENV = dict(os.environ, SUBCON_DATA=DATA, SUBCON_OPT_USE_LLM="false")
ENV.pop("SUBCON_INTERNAL", None)
FAILED = 0


def check(name, cond, detail=""):
    global FAILED
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"\n     {detail}"))
    FAILED += 0 if cond else 1


def cli(*args):
    return subprocess.run([sys.executable, str(CLI), "--data", DATA, "--cwd", PROJECT, *args],
                          capture_output=True, text=True, env=ENV, timeout=30)


def hook(event, payload):
    subprocess.run([sys.executable, str(HOOK), event], input=json.dumps({"cwd": PROJECT, **payload}),
                   capture_output=True, text=True, env=ENV, timeout=30)


# an empty store renders too
out = Path(DATA) / "empty.html"
p = cli("dashboard", "--no-open", "--out", str(out))
check("empty store: dashboard is written", p.returncode == 0 and out.exists(), p.stderr)

hostile = "Never paste </script><script>alert(1)</script> into the shell"
cli("add", hostile, "--when", "pasting shell snippets", "--kind", "warning")
cli("add", "Use pnpm, not npm.", "--when", "installing packages", "--tool", "Bash", "--pattern", r"^npm\b",
    "--also", "dependencies ; add package")
hook("pretool", {"session_id": "S1", "prompt_id": "a", "tool_name": "Bash", "tool_input": {"command": "npm install left-pad"}})
hook("posttool", {"session_id": "S1", "prompt_id": "a", "tool_name": "Bash", "tool_input": {"command": "pnpm add left-pad"}})
hook("stop", {"session_id": "S1", "stop_hook_active": False, "last_assistant_message": "Switched to pnpm add."})

p = cli("dashboard", "--no-open")
page = Path(DATA) / "dashboard.html"
check("dashboard written to the data folder by default", p.returncode == 0 and page.exists(), p.stdout + p.stderr)
html = page.read_text(encoding="utf-8")
blob = re.search(r'<script type="application/json" id="data">(.*?)</script>', html, re.S)
check("data embedded as JSON, never as raw markup", blob is not None and "</script><script>alert" not in html, html[:300])
data = json.loads(blob.group(1).replace("<\\/", "</")) if blob else {}
check("hostile memory text survives intact inside the data", any(m["content"] == hostile for m in data.get("memories", [])))
check("intrusion and its outcome are in the data",
      any(i["outcome"] == "used" for i in data.get("injections", [])), data.get("injections"))
check("no network: the page loads nothing from outside", not re.search(r'(src|href)="https?://', html))

# live mode: localhost only, re-reads the store on every load
with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
srv = subprocess.Popen([sys.executable, str(CLI), "--data", DATA, "dashboard", "--serve", "--port", str(port)],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=ENV)
try:
    body = ""
    for _ in range(50):
        try:
            body = urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2).read().decode()
            break
        except Exception:
            time.sleep(0.1)
    check("live dashboard served on 127.0.0.1", "Use pnpm, not npm." in body, body[:200])
    cli("add", "Brand new memory after start", "--when", "whenever")
    body2 = urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2).read().decode()
    check("live dashboard reflects new memories on reload", "Brand new memory after start" in body2)
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/../subconscious.db", timeout=2)
        check("only the page is served", False)
    except urllib.error.HTTPError as e:
        check("only the page is served", e.code == 404, e.code)
finally:
    srv.terminate()
    srv.wait(timeout=5)

print("ALL PASSED" if not FAILED else f"{FAILED} FAILED")
sys.exit(1 if FAILED else 0)
