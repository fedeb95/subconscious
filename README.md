# Subconscious

**Involuntary memory for Claude Code.** Memories from past sessions that surface on their own, without anyone asking for them: *before* an action (PreToolUse), when a related prompt arrives (UserPromptSubmit), or right after an error (PostToolUseFailure). Silence is the default: a memory surfaces only when it clears a threshold, and every intrusion is logged and evaluated (was it used, or ignored?).

It's an experiment built on the idea of spontaneous retrieval (Li & Laird, AAAI 2015) and on recent work on proactive memory for agents: Proactive Memory Agent (Meta, 2026), Madeleine (2026), MemCog / ProactiveMemBench. Background consolidation borrows from Letta's sleep-time compute.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/dashboard-dark.png">
  <img alt="The Subconscious dashboard: memory counts, intrusion precision, intrusions per day split into used, ignored and pending, and the list of memories with one opened to show its cue, expansion and learned words" src="docs/dashboard-light.png">
</picture>

<sub>The built-in dashboard (`/subconscious:dashboard`), shown here with demo data.</sub>

## How it works

```
               ┌──────────── ENCODING (what to remember) ──────────┐
PostToolUse ──►│ episodes: actions, errors, user corrections         │
Failure     ──►│ heuristic: "X fails, Y works" → lesson              │
Prompt      ──►│ "remember that…" → explicit memory                  │
Stop/Compact──►│ consolidation + CUE EXPANSION (small model,         │
               │ optional, in the background)                        │
Stop        ──►│ CO-OCCURRENCE graph words↔actions, per turn         │
               └──────────────────┬─────────────────────────────────┘
                                  ▼
                 SQLite + FTS5  (memories with a PROSPECTIVE CUE:
                 when they should come back, not just what they say;
                 + synonyms/situations + learned associations)
                                  │
               ┌──────────── RECALL (involuntary) ─────────────────┐
PreToolUse  ──►│ fast path, synchronous, no LLM (~60 ms):            │
Prompt      ──►│ regex trigger + the memory's associative profile,   │──► additionalContext
               │ with 1 hop of spreading on the graph (PMI) and IDF  │
Failure     ──►│ → score → threshold → budget → refractory period    │
               │                                                     │
Prompt      ──►│ slow path (asyncRewake): spreading activation over  │──► exit 2 = interrupts
               │ prompt + recent session activity, 2nd hop on        │    Claude only when
               │ entities, higher threshold, optional LLM gate       │    it's worth it
               └──────────────────┬─────────────────────────────────┘
                                  ▼
Stop ──► feedback: was the memory used? importance ± and Hebbian learning
         (the words that summoned it become associations; if ignored, they weaken)
```

**Score** = `relevance × (0.4 + 0.6 × importance) × strength`

- *relevance*: an exact trigger (tool + regex on the command or path) is worth 0.85. It is combined with the overlap between the situation and the memory's **profile**, which weighs its parts as follows: prospective cue 1.0, learned associations up to 0.8, expansion 0.6, content 0.5. Compound identifiers such as `pnpm-lock.yaml` count double; prefix matches ("deploy" ~ "deployment", and Italian inflections too) count 0.8. Every overlap is weighted by IDF, so words you use in every turn barely count.
- *importance*: **not decided by an LLM**. It starts from the source (explicit 0.9 > correction 0.8 > error 0.7 > distilled 0.6 > heuristic 0.55) and then changes only with evidence: it goes up when the memory is used and down when it's ignored.
- *strength*: a forgetting curve whose time constant grows with every successful use (spacing effect).

**Guardrails**: at most 1 memory per event, 2 per turn and 12 per session. The same memory doesn't come back within 30 minutes. No redundant reminders: if Claude is already doing the right thing, the memory stays silent. Memories are injected as `<recollection>`, i.e. as context, not as instructions.

## Relevance beyond words

Recall stays local and model-free, but it is no longer purely lexical. Three mechanisms make that possible:

1. **Cue expansion at write time.** Every memory gets multilingual synonyms and 3-5 *hypothetical situations* (requests, commands, paths) in which it should come back. Distilled memories get them during consolidation; explicit ones, corrections and heuristic lessons get them in the background, with a single batched model call. With `/subconscious:remember`, Claude writes them itself (`--also`) at no extra cost. The model only works when a memory is written: recall remains an index lookup.
2. **Co-occurrence graph.** Every turn is a window made of two sides: your words and what Claude did. Edges only ever link a word of yours to an action token; two tokens of the same command or path always appear together and would associate trivially. Before counting, machine noise is stripped: temp dirs, the home and project paths, ids like `claude-1003`, redirections and shell glue (`cd`, `cat`, `tail`…). Edges are weighted with normalized PMI and need a support that grows with history (2 turns, then 3 from 100 turns, 4 from 400). At recall time activation spreads one hop: if you always say "ship" and then `make deploy-staging` runs, "ship it to staging" recalls the deploy memory even though you never named it. The same counts provide the IDF. If something noisy still gets through in your setup, `/subconscious:associations ignore <word>` removes it and stops it from being learned again.
3. **Hebbian learning.** When a memory is used, the words of the situation that summoned it join its associations (growing weight, at most 30 per memory). When it's ignored, the associations present in that situation weaken. Ubiquitous words are never learned.

You can inspect all of this with `/subconscious:memories` (the `also:` and `learned:` lines) and `/subconscious:log` (graph size, memories awaiting expansion). Databases from the previous version are migrated automatically.

## Installation

Requires `python3` (3.9 or later, standard library only) on the PATH. CI tests the plugin on Linux and macOS with Python 3.10 and 3.13.

The repository is also a Claude Code plugin marketplace:

```bash
claude plugin marketplace add fedeb95/subconscious
claude plugin install subconscious@subconscious-memory
```

Or, inside a session: `/plugin marketplace add fedeb95/subconscious`, then `/plugin install subconscious@subconscious-memory`.

To work on the code, load it straight from the folder:

```bash
claude --plugin-dir ./plugins/subconscious
```

The `use_llm` and `threshold` options can be changed from `/config`.

## Repository layout

```
.claude-plugin/marketplace.json   the marketplace (a single plugin)
plugins/subconscious/             the plugin: hooks, Python scripts, commands, dashboard
tests/                            end-to-end tests (no dependencies, no real model)
.github/workflows/tests.yml       CI: Linux and macOS, Python 3.10 and 3.13
```

## Commands

| Command | What it does |
|---|---|
| `/subconscious:remember <text>` | Claude turns the text into a memory with a prospective cue, synonyms and example situations (`--also`), plus a regex trigger when it fits, and stores it |
| `/subconscious:memories [--all]` | What the memory holds for this project: importance, cue, how often each memory surfaced and was used |
| `/subconscious:log` | Recent intrusions, what triggered them, their outcome, and the overall **intrusion precision** |
| `/subconscious:forget <id>` | Delete a memory |
| `/subconscious:associations [word]` | Strongest learned associations, or those of one word; `ignore <word>…` to drop noisy words for good |
| `/subconscious:dashboard [--serve]` | Open the dashboard (below) |

You can also start a prompt with "remember that…" (or the Italian "ricorda che…"): it is stored as an explicit memory.

## Dashboard

`/subconscious:dashboard` writes a read-only page to the plugin's data folder and opens it in your browser. It's a single self-contained HTML file: no dependencies, nothing loaded from the network, light and dark mode. It shows:

- **at a glance**: active and dormant memories, intrusions in the last 30 days, intrusion precision (used / judged), size of the association graph, work still queued (cue expansion, raw episodes);
- **intrusions per day**, split into used / ignored / pending, with a tooltip on hover and a table view;
- **memories**, searchable and filterable by kind, source and project. Each one opens to show its prospective cue, exact trigger, expansion, learned words with their weights, strength, and a button that copies the command to forget it;
- **recent intrusions**: what surfaced, at which moment (before an action, on a prompt, after an error, in the background), with what score and outcome, and the situation that triggered it;
- **associations**: the strongest learned word↔action edges, or the neighbours of a word you type.

The screenshot at the top of this README comes from `python3 docs/demo.py --screenshot`, which builds a synthetic store for a made-up project and renders it (Playwright is needed only for the screenshot).

`/subconscious:dashboard --serve` serves the same page live on `http://127.0.0.1:8765/` and re-reads the store on every reload. From a shell: `python3 plugins/subconscious/scripts/cli.py dashboard [--serve] [--port N] [--out FILE] [--no-open]`.

## Advanced configuration

Advanced settings go in `config.json`, inside the plugin's data folder (`~/.claude/plugins/data/subconscious-…/`). See `plugins/subconscious/scripts/subcon/config.py` for every key: `deep_threshold`, `max_per_turn`, `refractory_minutes`, `half_life_days`, `llm_command`…

- `SUBCON_DISABLE=1` turns the plugin off for a session.
- `SUBCON_DEBUG=1` logs every hook's latency to `timing.log`.
- Errors never block Claude Code: they go to `errors.log`.

## Cost and privacy

- The fast path never calls a model.
- With `use_llm` on, `claude -p --model haiku` runs **only in the background**, in three cases: (1) to consolidate a session, and only if there was a correction, a fix or at least two errors; (2) to expand the cues of new memories, in batches of 8, once per memory; (3) to approve a slow-path interruption. It uses your Claude Code authentication. Child processes run with hooks disabled and `SUBCON_INTERNAL=1`, to prevent recursion.
- Everything stays local, in a SQLite file. Uninstalling the plugin deletes the data folder (unless you pass `--keep-data`).
- The consolidation prompt asks the model not to store secrets, but the plugin doesn't actively filter them. Check with `/subconscious:memories`.

## Tests

```bash
python3 tests/test_scenario.py      # 22 end-to-end checks, no LLM
python3 tests/test_associations.py  # migrations, expansion, Hebbian, co-occurrence, noise filtering (23 checks)
python3 tests/test_llm_path.py      # consolidation and gate with a mock model
python3 tests/test_dashboard.py     # dashboard file, embedded data safety, live server
```

## Known limitations

- Without a model, a new memory that shares no words with the situation stays silent until the graph and Hebbian learning have accumulated experience. The graph associates; it doesn't understand meaning. Next steps are a local embedding daemon and, later, an associative encoder learned from your own logs, Madeleine-style (situation → used memory pairs).
- Spreading is tuned conservatively: an association alone rarely clears the fast-path threshold, but it helps a lot when there's also a literal cue.
- "Used" is measured by a proxy: the memory's novel tokens show up in what Claude says or does next. It's noisy, but good enough to adjust importance over time.
- Thresholds are hand-tuned. Calibrating them properly needs a replay of real traces, or a benchmark such as Terminal-Bench or ProactiveMemBench, comparing results with and without the plugin.

## License

MIT, see `LICENSE`.
