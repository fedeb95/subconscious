---
description: Show recent involuntary recollections, what triggered them, whether they were used, and overall intrusion precision
argument-hint: [--n 20]
allowed-tools: Bash(python3:*)
---

Run both commands and show the output to the user as is. Do not editorialise beyond one line: if intrusion precision is below 50%, suggest raising the threshold in the plugin settings (`/config`).

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/cli.py" --data "${CLAUDE_PLUGIN_DATA}" stats
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/cli.py" --data "${CLAUDE_PLUGIN_DATA}" log $ARGUMENTS
```
