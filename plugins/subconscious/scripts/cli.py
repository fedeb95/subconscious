#!/usr/bin/env python3
"""Inspect and curate the subconscious.  Used by the plugin's slash commands, also handy by hand.

  cli.py [--data DIR] [--cwd DIR] add "<content>" [--when "<situation>"] [--also "<other words>"]... [--tool Bash] [--pattern REGEX] [--global]
  cli.py [--data DIR] [--cwd DIR] list [--all]
  cli.py [--data DIR] log [--n 20]
  cli.py [--data DIR] forget <id>
  cli.py [--data DIR] stats
  cli.py [--data DIR] dashboard [--out FILE] [--no-open] [--serve [--port 8765]]
  cli.py [--data DIR] graph [--top 30] [--word WORD]
  cli.py [--data DIR] ignore WORD [WORD...]     never associate these words (and forget what was learned)
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from subcon import config as C  # noqa: E402
from subcon import db as D  # noqa: E402
from subcon import text as T  # noqa: E402


def _when(ts) -> str:
    return dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else "-"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="subconscious")
    ap.add_argument("--data")
    ap.add_argument("--cwd", default=os.getcwd())
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add")
    a.add_argument("content")
    a.add_argument("--when", default="", help="prospective cue: the situation in which this should come back")
    a.add_argument("--tool", action="append", default=[])
    a.add_argument("--pattern", default="", help="regex on the command / file path of the tool call")
    a.add_argument("--also", action="append", default=[],
                   help="other words / example situations for the same cue (cue expansion); repeatable")
    a.add_argument("--kind", default="preference", choices=["lesson", "preference", "warning", "fact"])
    a.add_argument("--global", dest="glob", action="store_true")
    ls = sub.add_parser("list")
    ls.add_argument("--all", action="store_true", help="include dormant memories")
    lg = sub.add_parser("log")
    lg.add_argument("--n", type=int, default=20)
    f = sub.add_parser("forget")
    f.add_argument("id")
    sub.add_parser("stats")
    dsh = sub.add_parser("dashboard", help="read-only HTML dashboard of the subconscious")
    dsh.add_argument("--out", help="where to write the page (default: <data>/dashboard.html)")
    dsh.add_argument("--no-open", action="store_true", help="don't open it in the browser")
    dsh.add_argument("--serve", action="store_true", help="serve it live on 127.0.0.1 instead of writing a file")
    dsh.add_argument("--port", type=int, default=8765)
    g = sub.add_parser("graph", help="strongest learned associations")
    g.add_argument("--top", type=int, default=30)
    g.add_argument("--word", help="only associations of this word")
    ig = sub.add_parser("ignore", help="never learn associations for these words")
    ig.add_argument("words", nargs="+")
    args = ap.parse_args(argv)

    ddir = C.data_dir(args.data)
    cfg = C.load(ddir)
    conn = D.connect(ddir)
    proj = D.project_key(args.cwd)

    if args.cmd == "add":
        if args.pattern:
            try:
                re.compile(args.pattern)
            except re.error as e:
                print(f"invalid --pattern: {e}")
                return 1
        mid = D.add_memory(conn, project="*" if args.glob else proj, kind=args.kind, content=args.content,
                           source="explicit", importance=cfg["importance_by_source"]["explicit"],
                           cue_tools=",".join(args.tool), cue_pattern=args.pattern,
                           cue_text=args.when or " ".join(T.distinctive(args.content, 15)),
                           cue_expansion=" ; ".join(x.strip() for x in args.also if x.strip()))
        print(f"stored {mid} ({'global' if args.glob else proj})")
    elif args.cmd == "list":
        q = "SELECT * FROM memories WHERE project IN (?, '*')" + ("" if args.all else " AND active = 1") + \
            " ORDER BY importance DESC, created_at DESC"
        rows = conn.execute(q, (proj,)).fetchall()
        if not rows:
            print("No memories for this project yet.")
        for r in rows:
            scope = "global" if r["project"] == "*" else "project"
            state = "" if r["active"] else " [dormant]"
            print(f"{r['id']}  imp={r['importance']:.2f}  {r['kind']}/{r['source']}/{scope}  "
                  f"fired={r['fire_count']} used={r['used_count']} ignored={r['ignored_count']}{state}")
            print(f"    {T.clip(r['content'], 220)}")
            cue = " | ".join(x for x in [r["cue_text"], r["cue_tools"], r["cue_pattern"] and f"/{r['cue_pattern']}/"] if x)
            if cue:
                print(f"    when: {T.clip(cue, 200)}")
            if r["cue_expansion"]:
                print(f"    also: {T.clip(r['cue_expansion'], 200)}")
            learned = D.get_assoc(r)
            if learned:
                top = sorted(learned.items(), key=lambda kv: -kv[1])[:8]
                print("    learned: " + ", ".join(f"{k}({w:.2f})" for k, w in top))
    elif args.cmd == "log":
        rows = conn.execute(
            """SELECT i.*, m.content FROM injections i LEFT JOIN memories m ON m.id = i.memory_id
               ORDER BY i.ts DESC LIMIT ?""", (args.n,)).fetchall()
        if not rows:
            print("Nothing has surfaced yet.")
        for r in rows:
            print(f"{_when(r['ts'])}  {r['event']:<8} {r['memory_id']}  score={r['score']:.2f}  "
                  f"outcome={r['outcome'] or 'pending'}")
            print(f"    on: {T.clip((r['situation'] or '').replace(chr(10), ' '), 140)}")
            print(f"    -> {T.clip(r['content'] or '(deleted)', 160)}")
    elif args.cmd == "forget":
        n = conn.execute("DELETE FROM memories WHERE id = ?", (args.id,)).rowcount
        print("forgotten" if n else "no such memory")
    elif args.cmd == "dashboard":
        from subcon import dashboard as DB
        if args.serve:
            conn.close()
            DB.serve(ddir, cfg, args.port)
            return 0
        out = DB.write(conn, cfg, ddir, Path(args.out).expanduser() if args.out else None)
        print(f"dashboard written to {out}")
        if not args.no_open:
            import webbrowser
            opened = False
            try:
                opened = webbrowser.open(out.resolve().as_uri())
            except Exception:
                pass
            print("opened in your browser" if opened else "open it in a browser to view it")
    elif args.cmd == "graph":
        from subcon import dashboard as DB
        edges = DB.collect(conn, cfg, ddir)["graph"]["edges"]
        if args.word:
            w = T.stem(args.word.lower())
            edges = [e for e in edges if e[0].startswith(w) or e[1].startswith(w)]
        if not edges:
            print("No associations yet." if not args.word else f"No associations for '{args.word}'.")
        for a, b, n, npmi in edges[:args.top]:
            print(f"{a:>24} <-> {b:<24} turns={n:<4} npmi={npmi:.2f}")
    elif args.cmd == "ignore":
        import json
        f = ddir / "config.json"
        try:
            user = json.loads(f.read_text()) if f.exists() else {}
        except Exception:
            user = {}
        words = sorted(set(user.get("ignore_tokens", [])) | {w.lower() for w in args.words})
        user["ignore_tokens"] = words
        f.write_text(json.dumps(user, indent=2, ensure_ascii=False) + "\n")
        T.set_user_ignore(words)
        gone = set()
        for w in args.words:
            for form in {w.lower(), T.stem(w.lower())}:
                gone.add(form)
        ph = ",".join("?" * len(gone))
        n = conn.execute(f"DELETE FROM cooc WHERE a IN ({ph}) OR b IN ({ph})", (*gone, *gone)).rowcount
        conn.execute(f"DELETE FROM token_df WHERE token IN ({ph})", tuple(gone))
        from subcon import assoc as A
        A.clean_assoc(conn)
        print(f"ignoring {', '.join(args.words)}: removed {n} associations; list saved in {f}")
    elif args.cmd == "stats":
        m = conn.execute("SELECT COUNT(*) n, SUM(active) a FROM memories").fetchone()
        i = conn.execute("""SELECT COUNT(*) n, SUM(outcome='used') u, SUM(outcome='ignored') g FROM injections""").fetchone()
        e = conn.execute("SELECT COUNT(*) FROM episodes WHERE consolidated = 0").fetchone()[0]
        win = conn.execute("SELECT value FROM meta WHERE key = 'windows'").fetchone()
        edges = conn.execute("SELECT COUNT(*) FROM cooc WHERE n >= 2").fetchone()[0]
        pend = conn.execute("SELECT COUNT(*) FROM memories WHERE active = 1 AND expanded_at IS NULL").fetchone()[0]
        judged = (i["u"] or 0) + (i["g"] or 0)
        prec = f"{(i['u'] or 0) / judged:.0%}" if judged else "n/a"
        print(f"memories: {m['n']} ({m['a'] or 0} active)")
        print(f"intrusions: {i['n']}  used: {i['u'] or 0}  ignored: {i['g'] or 0}  intrusion precision: {prec}")
        print(f"unconsolidated episodes: {e}   memories awaiting cue expansion: {pend}")
        print(f"association graph: {int(win[0]) if win else 0} turns observed, {edges} edges with support >= 2")
        print(f"data: {ddir}")
        err = ddir / "errors.log"
        if err.exists() and err.stat().st_size:
            print(f"errors logged: see {err} (last modified {_when(err.stat().st_mtime)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
