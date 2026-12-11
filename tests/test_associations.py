#!/usr/bin/env python3
"""Non-lexical relevance: schema migration, cue expansion, Hebbian learning, co-occurrence spreading.
LLM disabled; everything goes through hook.py / cli.py as in real use, plus a few in-process probes.

    python3 tests/test_associations.py
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "plugins" / "subconscious"
HOOK, CLI = ROOT / "scripts" / "hook.py", ROOT / "scripts" / "cli.py"
sys.path.insert(0, str(ROOT / "scripts"))
from subcon import assoc as A  # noqa: E402
from subcon import config as C  # noqa: E402
from subcon import db as D  # noqa: E402
from subcon import recall as R  # noqa: E402
from subcon import text as D_text  # noqa: E402

FAILED = 0


def check(name, cond, detail=""):
    global FAILED
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"\n     {detail}"))
    FAILED += 0 if cond else 1


def env_for(data):
    e = dict(os.environ, SUBCON_DATA=data, SUBCON_OPT_USE_LLM="false")
    e.pop("SUBCON_INTERNAL", None)
    return e


def make(prefix):
    data, proj = tempfile.mkdtemp(prefix=prefix), tempfile.mkdtemp(prefix="proj-")
    (Path(proj) / ".git").mkdir()
    return data, proj


def hook(data, proj, event, payload):
    p = subprocess.run([sys.executable, str(HOOK), event], input=json.dumps({"cwd": proj, **payload}),
                       capture_output=True, text=True, env=env_for(data), timeout=30)
    ctx = json.loads(p.stdout)["hookSpecificOutput"]["additionalContext"] if p.stdout.strip() else ""
    return p.returncode, ctx, p.stderr


def cli(data, proj, *args):
    return subprocess.run([sys.executable, str(CLI), "--data", data, "--cwd", proj, *args],
                          capture_output=True, text=True, env=env_for(data)).stdout


def bash(cmd):
    return {"tool_name": "Bash", "tool_input": {"command": cmd}}


def turn(data, proj, sid, pid, prompt, *commands):
    hook(data, proj, "prompt", {"session_id": sid, "prompt_id": pid, "prompt": prompt})
    for c in commands:
        hook(data, proj, "posttool", {"session_id": sid, "prompt_id": pid, **bash(c)})


# ================================================================ 1. migration from schema v1
data, proj = make("subcon-mig-")
V1 = """
CREATE TABLE memories (id TEXT PRIMARY KEY, project TEXT NOT NULL, kind TEXT NOT NULL, content TEXT NOT NULL,
  cue_tools TEXT DEFAULT '', cue_pattern TEXT DEFAULT '', cue_text TEXT DEFAULT '', source TEXT NOT NULL,
  importance REAL NOT NULL, created_at REAL NOT NULL, last_fired_at REAL, fire_count INTEGER DEFAULT 0,
  used_count INTEGER DEFAULT 0, ignored_count INTEGER DEFAULT 0, active INTEGER DEFAULT 1);
CREATE VIRTUAL TABLE memories_fts USING fts5(content, cue_text, content='memories', content_rowid='rowid',
  tokenize='unicode61 remove_diacritics 2');
CREATE TRIGGER mem_ai AFTER INSERT ON memories BEGIN
  INSERT INTO memories_fts(rowid, content, cue_text) VALUES (new.rowid, new.content, new.cue_text); END;
CREATE TABLE episodes (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, prompt_id TEXT, project TEXT,
  ts REAL, kind TEXT, tool TEXT, target TEXT, signature TEXT, text TEXT, consolidated INTEGER DEFAULT 0);
CREATE TABLE injections (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, prompt_id TEXT, memory_id TEXT,
  ts REAL, event TEXT, score REAL, situation TEXT, outcome TEXT);
"""
old = sqlite3.connect(Path(data) / "subconscious.db")
old.executescript(V1)
old.execute("""INSERT INTO memories (id, project, kind, content, cue_text, source, importance, created_at)
               VALUES ('mold001', ?, 'warning', 'Run the linter with `ruff check --fix` before committing.',
                       'before git commit ruff lint', 'explicit', 0.9, strftime('%s','now'))""",
            (D.project_key(proj),))  # resolved path, as the plugin stores it (macOS: /var -> /private/var)
old.commit()
old.close()
code, ctx, _ = hook(data, proj, "pretool", {"session_id": "M", "prompt_id": "m1", **bash("git commit -m 'lint ruff fixes'")})
conn = D.connect(Path(data))
cols = {r[1] for r in conn.execute("PRAGMA table_info(memories)")}
check("v1 database migrated in place (new columns, current version)",
      {"cue_expansion", "assoc", "assoc_text"} <= cols and conn.execute("PRAGMA user_version").fetchone()[0] == D.SCHEMA_VERSION, cols)
check("old memories survive the migration and are still recalled", "ruff check" in ctx, ctx)

# ================================================================ 2. cue expansion
data, proj = make("subcon-exp-")
cli(data, proj, "add", "Staging deploys go only through `make deploy-staging`, never `kubectl apply` by hand.",
    "--when", "deploying to staging", "--kind", "warning")
code, ctx, _ = hook(data, proj, "prompt", {"session_id": "E1", "prompt_id": "e1",
                                           "prompt": "pubblica la nuova versione sull'ambiente di collaudo"})
check("without expansion: an Italian paraphrase shares no words, stays silent", ctx == "", ctx)

data, proj = make("subcon-exp-")
cli(data, proj, "add", "Staging deploys go only through `make deploy-staging`, never `kubectl apply` by hand.",
    "--when", "deploying to staging", "--kind", "warning",
    "--also", "deploy ; pubblicare ; rilasciare ; release ; ship ; mandare in collaudo ; ambiente di collaudo ; rollout",
    "--also", "pubblica la build su staging | ship it to staging | kubectl apply -f k8s/staging")
code, ctx, _ = hook(data, proj, "prompt", {"session_id": "E2", "prompt_id": "e1",
                                           "prompt": "pubblica la nuova versione sull'ambiente di collaudo"})
check("with expansion: the paraphrase recalls it (pubblica ~ pubblicare, collaudo)", "deploy-staging" in ctx, ctx)
code, ctx, _ = hook(data, proj, "prompt", {"session_id": "E3", "prompt_id": "e1",
                                           "prompt": "rinomina la variabile nel parser dei CSV"})
check("with expansion: still silent on unrelated requests", ctx == "", ctx)
listing = cli(data, proj, "list")
check("expansion visible in /subconscious:memories", "also: deploy ; pubblicare" in listing, listing)

# ================================================================ 3. Hebbian learning
data, proj = make("subcon-heb-")
cli(data, proj, "add", "Flaky end-to-end tests: rerun them with `pytest --reruns 2 -p rerunfailures`, don't debug a single red run.",
    "--when", "running pytest tests", "--tool", "Bash", "--pattern", r"\bpytest\b", "--kind", "lesson")
ddir = Path(data)


def rel(text):
    conn = D.connect(ddir)
    stats = A.Stats(conn)
    m = dict(conn.execute("SELECT * FROM memories").fetchone())
    return R.lexical_relevance(m, R.weights_from_text(text), stats)


probe = "the playwright checkout suite is red again on CI"
r0 = rel(probe)
for i in range(3):
    sid = f"H{i}"
    code, ctx, _ = hook(data, proj, "pretool", {"session_id": sid, "prompt_id": "p", **bash("pytest e2e/playwright/checkout -x")})
    hook(data, proj, "posttool", {"session_id": sid, "prompt_id": "p", **bash("pytest --reruns 2 -p rerunfailures e2e/playwright/checkout")})
    hook(data, proj, "stop", {"session_id": sid, "stop_hook_active": False, "last_assistant_message": "Reran with reruns 2; green."})
r3 = rel(probe)
listing = cli(data, proj, "list")
check("used 3 times: situation words become learned associations", "learned:" in listing and "playwright" in listing, listing)
check(f"relevance to an unseen phrasing grows with use ({r0:.2f} -> {r3:.2f})", r3 > r0 + 0.15, f"{r0} {r3}")
for i in range(3):
    sid = f"I{i}"
    hook(data, proj, "pretool", {"session_id": sid, "prompt_id": "p", **bash("pytest e2e/playwright/login")})
    hook(data, proj, "stop", {"session_id": sid, "stop_hook_active": False, "last_assistant_message": "Login page copy updated."})
r6 = rel(probe)
check(f"ignored 3 times in the same context: associations weaken ({r3:.2f} -> {r6:.2f})", r6 < r3, f"{r3} {r6}")

# ================================================================ 4. co-occurrence spreading
data, proj = make("subcon-pmi-")
cli(data, proj, "add", "Staging deploys go only through `make deploy-staging`, never `kubectl apply` by hand.",
    "--when", "deploying to staging", "--kind", "warning")
query = {"prompt": "ok, ship it to staging"}
code, ctx, _ = hook(data, proj, "prompt", {"session_id": "P0", "prompt_id": "q", **query})
check("before learning: 'ship it to staging' is too weak a cue", ctx == "", ctx)
# A history in which this user says "ship" and what follows is `make deploy-staging`...
sid = "HIST"
for i in range(4):
    turn(data, proj, f"{sid}{i}", "s", f"looks fine, ship it (round {i})", "make deploy-staging", "make smoke-test")
# ...interleaved with plenty of unrelated work.
unrelated = [
    ("rename the csv parser variables", "rg parse_csv", "sed -i s/foo/bar/ src/csv.py"),
    ("add a unit test for the tokenizer", "pytest tests/test_tokenizer.py"),
    ("why is the docker image so big", "docker images", "docker history api:latest"),
    ("bump fastapi to the latest version", "uv add fastapi", "uv lock"),
    ("fix the typo in the readme", "git diff README.md"),
    ("profile the slow endpoint", "py-spy record -o out.svg -- python app.py"),
    ("clean up the old feature branches", "git branch --merged", "git branch -d old-thing"),
    ("explain the retry logic in the http client", "rg retry src/http"),
    ("regenerate the openapi schema", "make openapi"),
    ("check the database migrations", "alembic history"),
    ("format everything", "ruff format ."),
    ("update the changelog", "git log --oneline -20"),
]
for j, (pr, *cmds) in enumerate(unrelated):
    turn(data, proj, f"U{j}", "u", pr, *cmds)
for s in [f"{sid}{i}" for i in range(4)] + [f"U{j}" for j in range(len(unrelated))]:
    hook(data, proj, "stop", {"session_id": s, "stop_hook_active": False, "last_assistant_message": "done"})

conn = D.connect(Path(data))
stats = A.Stats(conn)
neigh = A.spread(conn, R.weights_from_text("ship it"), stats)
check(f"graph learned 'ship' -> deploy-staging ({stats.N} turns observed)",
      "deploy-staging" in neigh and "csv" not in neigh, neigh)
code, ctx, _ = hook(data, proj, "prompt", {"session_id": "P1", "prompt_id": "q", **query})
check("after learning: the same request now recalls the deploy memory", "deploy-staging" in ctx, ctx)
code, ctx, _ = hook(data, proj, "prompt", {"session_id": "P2", "prompt_id": "q", "prompt": "update the changelog for the release notes"})
check("spreading does not make unrelated requests noisy", "deploy-staging" not in ctx, ctx)
print(cli(data, proj, "stats"))

# ================================================================ 5. machine noise stays out of the graph
data, proj = make("subcon-noise-")
tmpdir = "/tmp/claude-1003"
for i in range(5):
    turn(data, proj, f"N{i}", "s", f"ship it please ({i})",
         f"cd {tmpdir}/build-{i} && make deploy-staging 2>&1 | tail -20",
         f"cat {proj}/k8s/staging.yaml > /dev/null")
chores = ["fix the flaky login test", "tidy the readme", "profile the import", "bump the linter",
          "check the logs", "rename the util module", "look at the failing build", "clean the cache"]
for j, pr in enumerate(chores * 2):
    turn(data, proj, f"C{j}", "c", pr,
         f"cd {tmpdir}/work-{j} && ls -la {proj}/src > {tmpdir}/out-{j}.txt",
         f"python3 {os.path.expanduser('~')}/.claude/hooks/x.py run_2025120{j % 10}")
for s_ in [f"N{i}" for i in range(5)] + [f"C{j}" for j in range(16)]:
    hook(data, proj, "stop", {"session_id": s_, "stop_hook_active": False, "last_assistant_message": "ok"})
conn = D.connect(Path(data))
edges = [tuple(r) for r in conn.execute("SELECT a, b, n FROM cooc")]
toks = {t for a, b, _ in edges for t in (a, b)}
proj_name = Path(proj).name.lower()
bad = {t for t in toks if t in ("tmp", "claude", "claude-1003", "tail", "cat", "null", "dev", "ls") or "1003" in t
       or proj_name in t or t.startswith("run_2025") or t.startswith("work-") or t.startswith("build-")}
check("no machine noise in the graph (temp dirs, ids, project path, shell glue)", not bad, sorted(bad))
words = set()
for r in conn.execute("SELECT text FROM episodes WHERE kind = 'prompt'"):
    words |= set(D_text.clean_tokens(r[0]))
same_side = [(a, b) for a, b, _ in edges if (a in words) == (b in words) and not (a in words and b in words)]
check("edges only link a user word to an action token", not same_side, same_side[:5])
stats = A.Stats(conn)
neigh = A.spread(conn, R.weights_from_text("ship it"), stats)
check("the real association survives the filtering ('ship' -> deploy-staging)", "deploy-staging" in neigh, neigh)
check("no self-association of a word with its own compound", ("deploy", "deploy-staging") not in {(a, b) for a, b, _ in edges})

out = cli(data, proj, "ignore", "staging")
conn2 = D.connect(Path(data))
check("`ignore` removes a word's associations and stops relearning it",
      conn2.execute("SELECT COUNT(*) FROM cooc WHERE a = 'stag' OR b = 'stag'").fetchone()[0] == 0
      and "staging" in json.loads((Path(data) / "config.json").read_text())["ignore_tokens"], out)
turn(data, proj, "N9", "s", "ship it", "make deploy-staging")
hook(data, proj, "stop", {"session_id": "N9", "stop_hook_active": False, "last_assistant_message": "ok"})
check("ignored words are not relearned",
      conn2.execute("SELECT COUNT(*) FROM cooc WHERE a = 'stag' OR b = 'stag'").fetchone()[0] == 0)
conn2.close()

# ================================================================ 6. upgrading a v2 store with a noisy graph
conn.execute("INSERT OR REPLACE INTO cooc VALUES ('claude-1003', 'tmp', 40, 0)")
mid = conn.execute("SELECT id FROM memories LIMIT 1").fetchone()
if mid is None:
    D.add_memory(conn, project=D.project_key(proj), kind="fact", content="x", source="explicit", importance=0.5)
    mid = conn.execute("SELECT id FROM memories LIMIT 1").fetchone()
D.set_assoc(conn, mid[0], {"tmp": 0.9, "claude-1003": 0.8, "ship": 0.5})
conn.execute("PRAGMA user_version = 2")
conn.close()
conn = D.connect(Path(data))
check("v2 -> v3: noisy graph forgotten", conn.execute("SELECT COUNT(*) FROM cooc WHERE a = 'claude-1003'").fetchone()[0] == 0)
check("v2 -> v3: noisy learned words removed, real ones kept",
      D.get_assoc(conn.execute("SELECT * FROM memories WHERE id = ?", (mid[0],)).fetchone()) == {"ship": 0.5})
conn.execute("UPDATE episodes SET ts = ts - 3600")  # those sessions ended a while ago
hook(data, proj, "stop", {"session_id": "after-upgrade", "stop_hook_active": False, "last_assistant_message": "ok"})
neigh = A.spread(conn, R.weights_from_text("ship it"), A.Stats(conn))
check("v2 -> v3: graph relearned from kept episodes at the next Stop", "deploy-staging" in neigh, neigh)

err = [p for p in Path(tempfile.gettempdir()).glob("subcon-*/errors.log") if p.stat().st_size]
check("no errors logged", not any("subcon-mig-" in str(p) or "subcon-exp-" in str(p) or "subcon-heb-" in str(p)
                                  or "subcon-pmi-" in str(p) or "subcon-noise-" in str(p) for p in err), [p.read_text()[-800:] for p in err])
print("ALL PASSED" if not FAILED else f"{FAILED} FAILED")
sys.exit(1 if FAILED else 0)
