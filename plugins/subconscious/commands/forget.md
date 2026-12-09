---
description: Delete a memory by id
argument-hint: <memory-id>
allowed-tools: Bash(python3:*)
---

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/cli.py" --data "${CLAUDE_PLUGIN_DATA}" forget $ARGUMENTS
```

Report the result in one line.
