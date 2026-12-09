---
description: Store a memory with a prospective cue, so it resurfaces on its own in the right situation
argument-hint: <what to remember>
allowed-tools: Bash(python3:*)
---

The user wants this remembered for future sessions:

$ARGUMENTS

Turn it into ONE memory for the Subconscious plugin and store it with the command below. Choose:

- `content`: self-contained and imperative, at most 250 characters, in the user's language.
- `--when`: the prospective cue. Describe the *situation* in which it should come back to mind (what the agent would be doing), not the topic. Use the words that will actually appear in that situation: command names, file names, error text.
- `--tool` and `--pattern` (optional, only when the trigger is a specific action): the tool name (`Bash`, `Edit`, `Write`...) and a Python regex matched against the command or file path, e.g. `--tool Bash --pattern "^(npm|yarn) "` or `--tool Edit --pattern "migrations/"`.
- `--also` (repeat it 2-4 times): other ways the same situation shows up, so it can be recalled even when none of the cue's words appear. Give synonyms and verbs the user might use, mixing their language and English ("deploy, pubblicare, rilasciare, ship, mandare in prod"), and short concrete examples of requests, commands or file paths.
- `--global` only if it applies to every project (a personal preference), otherwise omit it.
- `--kind`: `preference`, `lesson`, `warning` or `fact`.

Never store secrets, tokens or passwords: if the request contains one, refuse that part.

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/cli.py" --data "${CLAUDE_PLUGIN_DATA}" add "<content>" --when "<situation>" --also "<synonyms>" --also "<example situation>" [--tool <Tool>] [--pattern "<regex>"] [--kind <kind>] [--global]
```

Then confirm in one line what you stored and when it will resurface.
