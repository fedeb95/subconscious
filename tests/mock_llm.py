#!/usr/bin/env python3
"""Stand-in for `claude -p` in tests: answers the two prompts the plugin sends."""
import json
import os
import sys

prompt = sys.stdin.read()
assert os.environ.get("SUBCON_INTERNAL") == "1", "recursion guard not set for the child process"
if "memory-consolidation process" in prompt:
    print("Here you go:\n```json\n" + json.dumps([
        {"content": "In this repo, use pnpm (never npm): the lockfile is pnpm-lock.yaml.",
         "kind": "preference", "scope": "project", "derived_from": "correction",
         "cue_text": "installing or adding JavaScript dependencies, running package scripts",
         "cue_tools": ["Bash"], "cue_pattern": r"(^|\s)(npm|yarn)\s"},
        {"content": "Bad regex should be dropped, memory kept.", "kind": "fact", "scope": "global",
         "derived_from": "other", "cue_text": "never", "cue_tools": [], "cue_pattern": "([unclosed"},
    ]) + "\n```")
elif "Would interrupting the agent" in prompt:
    print(json.dumps({"interrupt": "staging" in prompt, "why": "the user is about to deploy to staging"}))
else:
    print("[]")
