---
description: Show learned word ↔ action associations, or tell the subconscious to ignore noisy words
argument-hint: [word] | ignore <word> [word...]
allowed-tools: Bash(python3:*)
---

If `$ARGUMENTS` starts with `ignore`, run the ignore command with the words that follow; otherwise show the associations (optionally of one word):

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/cli.py" --data "${CLAUDE_PLUGIN_DATA}" ignore <word> [<word>...]
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/cli.py" --data "${CLAUDE_PLUGIN_DATA}" graph [--word <word>]
```

Show the output as is. When listing, point out in one line any association that looks like machine noise (paths, ids, tool names) and suggest `/subconscious:associations ignore <word>` for it.
