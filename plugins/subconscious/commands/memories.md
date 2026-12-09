---
description: List what the subconscious holds for this project (importance, cue, how often it surfaced and was used)
argument-hint: [--all]
allowed-tools: Bash(python3:*)
---

Run this and show the output to the user as is, then add one short line pointing out any memory that looks stale or wrong (they can remove it with `/subconscious:forget <id>`).

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/cli.py" --data "${CLAUDE_PLUGIN_DATA}" list $ARGUMENTS
```
