# Subconscious

**Memoria involontaria per Claude Code.** Ricordi di sessioni passate che riaffiorano da soli, senza che nessuno li cerchi: *prima* di un'azione (PreToolUse), quando arriva un prompt correlato (UserPromptSubmit) o subito dopo un errore (PostToolUseFailure). Il silenzio è il comportamento di default. Un ricordo emerge solo se supera una soglia, e ogni intrusione viene registrata e valutata (è stata usata oppure ignorata?).

È un esperimento basato sull'idea del recupero spontaneo (Li & Laird, AAAI 2015) e sui lavori recenti sulla memoria proattiva negli agenti: Proactive Memory Agent (Meta, 2026), Madeleine (2026), MemCog / ProactiveMemBench. Il consolidamento in background riprende lo sleep-time compute di Letta.

## Come funziona

```
               ┌──────────── CODIFICA (cosa ricordare) ────────────┐
PostToolUse ──►│ episodi: azioni, errori, correzioni dell'utente    │
Failure     ──►│ euristica: "X fallisce, Y funziona" → lezione       │
Prompt      ──►│ "ricorda che…" → memoria esplicita                  │
Stop/Compact──►│ consolidamento + ESPANSIONE DEI CUE (modello piccolo,│
               │ opzionale, in background)                           │
Stop        ──►│ grafo di CO-OCCORRENZA parole↔azioni per turno      │
               └──────────────────┬─────────────────────────────────┘
                                  ▼
                 SQLite + FTS5  (memorie con CUE PROSPETTICO:
                 quando devono tornare, non solo cosa dicono;
                 + sinonimi/situazioni + associazioni apprese)
                                  │
               ┌──────────── RICHIAMO (involontario) ──────────────┐
PreToolUse  ──►│ percorso veloce, sincrono, nessun LLM (~60 ms):     │
Prompt      ──►│ trigger regex + profilo associativo della memoria,  │──► additionalContext
               │ con 1 salto di propagazione sul grafo (PMI) e IDF   │
Failure     ──►│ → punteggio → soglia → budget → periodo refrattario │
               │                                                     │
Prompt      ──►│ percorso lento (asyncRewake): attivazione diffusa   │──► exit 2 = interrompe
               │ su prompt + attività recente della sessione, 2° hop │    Claude solo se
               │ sulle entità, soglia più alta, gate LLM opzionale   │    ne vale la pena
               └──────────────────┬─────────────────────────────────┘
                                  ▼
Stop ──► feedback: il ricordo è stato usato? importanza ± e apprendimento hebbiano
         (le parole che l'hanno evocato diventano associazioni; se ignorato, si indeboliscono)
```

**Punteggio** = `rilevanza × (0.4 + 0.6 × importanza) × forza`

- *rilevanza*: un trigger esatto (strumento + regex sul comando o sul path) vale 0.85. A questo si combina la sovrapposizione tra la situazione e il **profilo** della memoria. Il profilo pesa le sue parti così: cue prospettico 1.0, associazioni apprese fino a 0.8, espansione 0.6, contenuto 0.5. Gli identificatori composti come `pnpm-lock.yaml` contano il doppio, le corrispondenze per prefisso ("pubblica" ~ "pubblicare") 0.8. Ogni sovrapposizione è pesata per IDF, così le parole che usi in ogni turno contano poco.
- *importanza*: **non la decide un LLM**. Parte dalla fonte (esplicita 0.9 > correzione 0.8 > errore 0.7 > distillata 0.6 > euristica 0.55) e poi cambia solo con l'evidenza: sale se il ricordo viene usato, scende se viene ignorato.
- *forza*: curva dell'oblio, la cui costante di tempo si allunga a ogni uso riuscito (effetto spaziatura).

**Guardrail**: al massimo 1 ricordo per evento, 2 per turno e 12 per sessione. Lo stesso ricordo non torna prima di 30 minuti. Niente promemoria ridondanti: se Claude sta già facendo la cosa giusta, il ricordo resta in silenzio. I ricordi vengono iniettati come `<recollection>`, cioè come contesto e non come istruzioni.

## Pertinenza oltre le parole

Il richiamo resta senza modelli e locale, ma non è più solo lessicale. Lo rendono possibile tre meccanismi:

1. **Espansione dei cue al salvataggio.** Ogni memoria riceve sinonimi in più lingue e 3-5 *situazioni ipotetiche* (richieste, comandi, path) in cui dovrebbe tornare. Le memorie distillate le ricevono già nel consolidamento. Quelle esplicite, le correzioni e le lezioni euristiche le ricevono in background con una sola chiamata batch al modello. Con `/subconscious:remember` è Claude stesso a scriverle (`--also`), senza costi aggiuntivi. Il modello lavora solo quando la memoria viene scritta: il richiamo resta un match nell'indice.
2. **Grafo di co-occorrenza.** Ogni turno (le tue parole più ciò che Claude ha fatto) è una finestra. Le coppie di token che ricorrono insieme diventano archi, pesati con la PMI normalizzata e un minimo di 2 occorrenze. Al richiamo l'attivazione si propaga di un salto: se dici sempre "ship" e poi parte `make deploy-staging`, "ship it to staging" richiama la memoria sul deploy anche se non la nomini. Lo stesso conteggio fornisce l'IDF.
3. **Apprendimento hebbiano.** Quando un ricordo viene usato, le parole della situazione che l'ha evocato entrano tra le sue associazioni (peso crescente, al massimo 30 per memoria). Se viene ignorato, le associazioni presenti in quella situazione si indeboliscono. Le parole onnipresenti non si imparano.

Puoi vedere tutto con `/subconscious:memories` (righe `also:` e `learned:`) e con `/subconscious:log` (dimensione del grafo, memorie in attesa di espansione). I database della versione precedente vengono migrati in automatico.

## Installazione

Serve `python3` (3.9 o successivo, solo libreria standard) nel PATH. In CI il plugin è testato su Linux e macOS con Python 3.10 e 3.13.

Il repository è anche un marketplace di plugin per Claude Code:

```bash
claude plugin marketplace add fedeb95/subconscious
claude plugin install subconscious@subconscious-memory
```

In alternativa, dentro una sessione: `/plugin marketplace add fedeb95/subconscious`, poi `/plugin install subconscious@subconscious-memory`.

Per lavorare sul codice puoi caricarlo direttamente dalla cartella:

```bash
claude --plugin-dir ./plugins/subconscious
```

Le opzioni `use_llm` e `threshold` si cambiano da `/config`.

## Struttura del repository

```
.claude-plugin/marketplace.json   il marketplace (un solo plugin)
plugins/subconscious/             il plugin: hook, script Python, comandi
tests/                            test end-to-end (nessuna dipendenza, nessun modello reale)
.github/workflows/tests.yml       CI: Linux e macOS, Python 3.10 e 3.13
```

## Comandi

| Comando | A cosa serve |
|---|---|
| `/subconscious:remember <testo>` | Claude trasforma il testo in una memoria con cue prospettico, sinonimi e situazioni d'esempio (`--also`), ed eventualmente un trigger regex, e la salva |
| `/subconscious:memories [--all]` | Cosa contiene la memoria per questo progetto: importanza, cue, quante volte è emersa ed è stata usata |
| `/subconscious:log` | Le ultime intrusioni, cosa le ha innescate, l'esito e la **precisione delle intrusioni** |
| `/subconscious:forget <id>` | Cancella una memoria |

Puoi anche scrivere nel prompt "ricorda che…": viene salvato come memoria esplicita.

## Configurazione avanzata

Le impostazioni avanzate si mettono in `config.json`, dentro la cartella dati del plugin (`~/.claude/plugins/data/subconscious-…/`). Vedi `plugins/subconscious/scripts/subcon/config.py` per tutte le chiavi: `deep_threshold`, `max_per_turn`, `refractory_minutes`, `half_life_days`, `llm_command`…

- `SUBCON_DISABLE=1` disattiva il plugin per una sessione.
- `SUBCON_DEBUG=1` registra la latenza di ogni hook in `timing.log`.
- Gli errori non bloccano mai Claude Code: finiscono in `errors.log`.

## Costi e privacy

- Il percorso veloce non chiama mai un modello.
- Con `use_llm` attivo, `claude -p --model haiku` gira **solo in background** in tre casi: (1) per consolidare una sessione, e solo se c'è stata una correzione, una risoluzione o almeno due errori; (2) per espandere i cue delle memorie nuove, in batch da 8, una volta sola per memoria; (3) per approvare un'interruzione del percorso lento. Usa la tua autenticazione di Claude Code. I processi figli girano con gli hook disattivati e con `SUBCON_INTERNAL=1`, per evitare ricorsioni.
- Tutto resta in locale, in un file SQLite. Disinstallando il plugin, la cartella dati viene cancellata (a meno di usare `--keep-data`).
- Il prompt di consolidamento chiede di non salvare segreti, ma il plugin non li filtra in modo attivo. Controlla con `/subconscious:memories`.

## Test

```bash
python3 tests/test_scenario.py      # 22 controlli end-to-end, senza LLM
python3 tests/test_associations.py  # migrazione, espansione, hebbiano, co-occorrenza (14 controlli)
python3 tests/test_llm_path.py      # consolidamento e gate con un modello finto
```

## Limiti noti

- Senza modello, una memoria nuova che non ha parole in comune con la situazione resta muta finché il grafo e l'apprendimento hebbiano non accumulano esperienza. Il grafo serve ad associare, non capisce il significato. I passi successivi sono un demone di embedding locali e, più avanti, un encoder associativo appreso dai tuoi log alla Madeleine (coppie situazione → memoria usata).
- La propagazione è tarata in modo prudente: l'associazione da sola raramente supera la soglia del percorso veloce, mentre aiuta molto quando c'è anche un indizio letterale.
- "Usato" si misura con un'approssimazione: i token nuovi del ricordo compaiono in ciò che Claude dice o fa dopo. È rumorosa, ma basta per regolare l'importanza nel tempo.
- Le soglie sono tarate a mano. Per calibrarle davvero serve un replay di trace reali, oppure un benchmark come Terminal-Bench o ProactiveMemBench, confrontando i risultati con e senza il plugin.

## Licenza

MIT, vedi `LICENSE`.
