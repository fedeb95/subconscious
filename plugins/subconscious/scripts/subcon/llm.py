"""Optional small-model calls, background only. Guarded against recursion: the child process
gets SUBCON_INTERNAL=1 (every hook exits immediately on it) and hooks disabled via --settings."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess


def available(cfg: dict) -> bool:
    cmd = cfg.get("llm_command") or []
    return bool(cfg.get("use_llm")) and bool(cmd) and shutil.which(cmd[0]) is not None


def ask(cfg: dict, prompt: str) -> str | None:
    if not available(cfg):
        return None
    env = dict(os.environ, SUBCON_INTERNAL="1")
    try:
        p = subprocess.run(cfg["llm_command"], input=prompt, capture_output=True, text=True,
                           timeout=cfg.get("llm_timeout", 60), env=env)
    except Exception:
        return None
    return p.stdout if p.returncode == 0 else None


def parse_json(out: str | None, expect: type = list):
    if not out:
        return None
    fence = re.search(r"```(?:json)?\s*(.+?)```", out, re.S)
    if fence:
        out = fence.group(1)
    pairs = [("[", "]"), ("{", "}")] if expect is list else [("{", "}")]
    for opener, closer in pairs:
        i, j = out.find(opener), out.rfind(closer)
        if i != -1 and j > i:
            try:
                v = json.loads(out[i : j + 1])
            except json.JSONDecodeError:
                continue
            if isinstance(v, expect):
                return v
    return None
