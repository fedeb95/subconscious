---
description: Open a read-only dashboard of the subconscious (memories, intrusions, precision, learned associations)
argument-hint: [--serve]
allowed-tools: Bash(python3:*)
---

If `$ARGUMENTS` contains `--serve`, start the live dashboard **in the background** (it keeps running and re-reads the store on every page load), then tell the user to open http://127.0.0.1:8765/ and that they can stop it by asking you to stop the background task:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/cli.py" --data "${CLAUDE_PLUGIN_DATA}" dashboard --serve
```

Otherwise generate the page and open it:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/cli.py" --data "${CLAUDE_PLUGIN_DATA}" dashboard
```

Then reply in one line with the path of the page. Do not summarise its contents unless asked.
