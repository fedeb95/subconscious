"""SQLite store (WAL, FTS5). One file for all projects; rows are scoped by project key, '*' = global.

Schema version 3 relearns the association graph with cross-side edges and noise filtering
(no table changes). Schema version 2 added non-lexical relevance:
  memories.cue_expansion - synonyms / paraphrases / hypothetical situations written at encoding time
  memories.assoc         - Hebbian associations learned from feedback (JSON token -> weight)
  token_df, cooc         - co-occurrence graph between tokens, per user turn (for PMI spreading)
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path

SCHEMA_VERSION = 3

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;

CREATE TABLE IF NOT EXISTS memories (
    id            TEXT PRIMARY KEY,
    project       TEXT NOT NULL,          -- project key, or '*' for global
    kind          TEXT NOT NULL,          -- lesson | preference | warning | fact | intent
    content       TEXT NOT NULL,          -- what surfaces
    cue_tools     TEXT DEFAULT '',        -- comma list of tool names that prime it ('' = any)
    cue_pattern   TEXT DEFAULT '',        -- regex on the tool target (command / file path)
    cue_text      TEXT DEFAULT '',        -- prospective cue: WHEN this should come back, in words
    cue_expansion TEXT DEFAULT '',        -- other words for the same situation (written once, at encoding)
    expanded_at   REAL,                   -- NULL = expansion still to do (background)
    assoc         TEXT DEFAULT '',        -- learned associations, JSON {token: weight}
    assoc_text    TEXT DEFAULT '',        -- the strong ones, flattened for FTS
    source        TEXT NOT NULL,          -- explicit | correction | failure | llm | heuristic
    importance    REAL NOT NULL,
    created_at    REAL NOT NULL,
    last_fired_at REAL,
    fire_count    INTEGER DEFAULT 0,
    used_count    INTEGER DEFAULT 0,
    ignored_count INTEGER DEFAULT 0,
    active        INTEGER DEFAULT 1
);
CREATE INDEX IF NOT EXISTS mem_project ON memories(project, active);

CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
    content, cue_text, cue_expansion, assoc_text,
    content='memories', content_rowid='rowid', tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS mem_ai AFTER INSERT ON memories BEGIN
  INSERT INTO memories_fts(rowid, content, cue_text, cue_expansion, assoc_text)
  VALUES (new.rowid, new.content, new.cue_text, new.cue_expansion, new.assoc_text);
END;
CREATE TRIGGER IF NOT EXISTS mem_ad AFTER DELETE ON memories BEGIN
  INSERT INTO memories_fts(memories_fts, rowid, content, cue_text, cue_expansion, assoc_text)
  VALUES ('delete', old.rowid, old.content, old.cue_text, old.cue_expansion, old.assoc_text);
END;
CREATE TRIGGER IF NOT EXISTS mem_au AFTER UPDATE OF content, cue_text, cue_expansion, assoc_text ON memories BEGIN
  INSERT INTO memories_fts(memories_fts, rowid, content, cue_text, cue_expansion, assoc_text)
  VALUES ('delete', old.rowid, old.content, old.cue_text, old.cue_expansion, old.assoc_text);
  INSERT INTO memories_fts(rowid, content, cue_text, cue_expansion, assoc_text)
  VALUES (new.rowid, new.content, new.cue_text, new.cue_expansion, new.assoc_text);
END;

-- Raw experience, written cheaply on every relevant event; consolidated later.
CREATE TABLE IF NOT EXISTS episodes (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id   TEXT,
    prompt_id    TEXT,
    project      TEXT,
    ts           REAL,
    kind         TEXT,     -- prompt | correction | tool | failure | resolution
    tool         TEXT,
    target       TEXT,     -- command / file path
    signature    TEXT,     -- normalised error signature (failures)
    text         TEXT,
    consolidated INTEGER DEFAULT 0,
    cooc_done    INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ep_session ON episodes(session_id, ts);
CREATE INDEX IF NOT EXISTS ep_pending ON episodes(consolidated, kind);

-- Every intrusion, with its outcome: the feedback loop and the audit log.
CREATE TABLE IF NOT EXISTS injections (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  TEXT,
    prompt_id   TEXT,
    memory_id   TEXT,
    ts          REAL,
    event       TEXT,      -- pretool | prompt | failure | deep
    score       REAL,
    situation   TEXT,
    outcome     TEXT       -- NULL (pending) | used | ignored
);
CREATE INDEX IF NOT EXISTS inj_session ON injections(session_id, ts);

-- Co-occurrence graph. A "window" is one user turn: the user's words plus what Claude did.
CREATE TABLE IF NOT EXISTS token_df (token TEXT PRIMARY KEY, df INTEGER NOT NULL, last_ts REAL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS cooc (
    a TEXT NOT NULL, b TEXT NOT NULL, n INTEGER NOT NULL, last_ts REAL,
    PRIMARY KEY (a, b)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS cooc_b ON cooc(b);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT) WITHOUT ROWID;
"""

_V2_MEMORY_COLUMNS = [
    ("cue_expansion", "TEXT DEFAULT ''"), ("expanded_at", "REAL"),
    ("assoc", "TEXT DEFAULT ''"), ("assoc_text", "TEXT DEFAULT ''"),
]


def _statements(script: str):
    buf = ""
    for line in script.splitlines(keepends=True):
        if line.strip().startswith("--") and not buf.strip():
            continue
        buf += line
        if sqlite3.complete_statement(buf):
            yield buf.strip()
            buf = ""


def _migrate(conn: sqlite3.Connection) -> None:
    _migrate_v2(conn)
    _migrate_v3(conn)


def _migrate_v3(conn: sqlite3.Connection) -> None:
    """The graph learned by v2 is dominated by machine noise (temp dirs, paths, ids): forget it and
    relearn it, with the new rules, from the episodes still kept. Clean learned associations too."""
    from . import assoc as A
    conn.execute("BEGIN IMMEDIATE")
    try:
        if conn.execute("PRAGMA user_version").fetchone()[0] >= 3:
            conn.execute("COMMIT")
            return
        A.rebuild_graph(conn)
        A.clean_assoc(conn)
        conn.execute("PRAGMA user_version = 3")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def _migrate_v2(conn: sqlite3.Connection) -> None:
    conn.execute("BEGIN IMMEDIATE")  # serialise concurrent hook processes
    try:
        if conn.execute("PRAGMA user_version").fetchone()[0] >= 2:
            conn.execute("COMMIT")
            return
        had = conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'memories'").fetchone() is not None
        if had:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(memories)")}
            for col, ddl in _V2_MEMORY_COLUMNS:
                if col not in cols:
                    conn.execute(f"ALTER TABLE memories ADD COLUMN {col} {ddl}")
            ecols = {r[1] for r in conn.execute("PRAGMA table_info(episodes)")}
            if "cooc_done" not in ecols:
                conn.execute("ALTER TABLE episodes ADD COLUMN cooc_done INTEGER DEFAULT 0")
            for t in ("mem_ai", "mem_ad", "mem_au"):
                conn.execute(f"DROP TRIGGER IF EXISTS {t}")
            conn.execute("DROP TABLE IF EXISTS memories_fts")
        for stmt in _statements(SCHEMA):
            if not stmt.upper().startswith("PRAGMA"):  # journal_mode can't change inside a transaction
                conn.execute(stmt)
        if had:
            conn.execute("INSERT INTO memories_fts(memories_fts) VALUES ('rebuild')")
        conn.execute("PRAGMA user_version = 2")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def connect(ddir: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(ddir / "subconscious.db", timeout=3.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=3000")
    if conn.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
        conn.execute("PRAGMA journal_mode=WAL")
        _migrate(conn)
    return conn


def project_key(cwd: str | None) -> str:
    """Git root if any (walk up), else the cwd itself."""
    p = Path(cwd or os.getcwd()).resolve()
    for d in (p, *p.parents):
        if (d / ".git").exists():
            return str(d)
    return str(p)


def new_id(*parts: str) -> str:
    h = hashlib.sha1(("|".join(parts) + str(time.time_ns())).encode()).hexdigest()
    return "m" + h[:7]


def add_memory(conn, *, project: str, kind: str, content: str, source: str, importance: float,
               cue_tools: str = "", cue_pattern: str = "", cue_text: str = "",
               cue_expansion: str = "") -> str | None:
    content = content.strip()
    if not content:
        return None
    # De-duplicate: identical content in same scope just gets its importance bumped.
    row = conn.execute(
        "SELECT id, importance FROM memories WHERE project IN (?, '*') AND content = ?", (project, content)
    ).fetchone()
    if row:
        conn.execute("UPDATE memories SET importance = MIN(1.0, MAX(importance, ?) + 0.05), active = 1 WHERE id = ?",
                     (importance, row["id"]))
        if cue_expansion:
            set_expansion(conn, row["id"], cue_expansion)
        return row["id"]
    mid = new_id(project, content)
    conn.execute(
        """INSERT INTO memories (id, project, kind, content, cue_tools, cue_pattern, cue_text, cue_expansion,
                                 expanded_at, source, importance, created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (mid, project, kind, content, cue_tools, cue_pattern, cue_text, cue_expansion,
         time.time() if cue_expansion else None, source, importance, time.time()),
    )
    return mid


def set_expansion(conn, mid: str, expansion: str) -> None:
    conn.execute("UPDATE memories SET cue_expansion = ?, expanded_at = ? WHERE id = ?",
                 (expansion[:2000], time.time(), mid))


def get_assoc(mem) -> dict[str, float]:
    try:
        v = json.loads(mem["assoc"] or "{}")
        return {str(k): float(w) for k, w in v.items()} if isinstance(v, dict) else {}
    except Exception:
        return {}


def set_assoc(conn, mid: str, assoc: dict[str, float], fts_min: float = 0.3, keep: int = 30) -> None:
    top = dict(sorted(((k, round(w, 3)) for k, w in assoc.items() if w > 0.02), key=lambda kv: -kv[1])[:keep])
    conn.execute("UPDATE memories SET assoc = ?, assoc_text = ? WHERE id = ?",
                 (json.dumps(top, ensure_ascii=False), " ".join(k for k, w in top.items() if w >= fts_min), mid))


def log_episode(conn, *, session_id: str, prompt_id: str | None, project: str, kind: str,
                tool: str = "", target: str = "", signature: str = "", text: str = "") -> int:
    cur = conn.execute(
        """INSERT INTO episodes (session_id, prompt_id, project, ts, kind, tool, target, signature, text)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (session_id, prompt_id, project, time.time(), kind, tool, target[:1000], signature, text[:4000]),
    )
    return cur.lastrowid
