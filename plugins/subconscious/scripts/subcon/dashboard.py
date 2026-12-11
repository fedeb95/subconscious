"""A small read-only dashboard over the subconscious: one self-contained HTML page (no network,
no dependencies) generated from the SQLite store, or served live on 127.0.0.1."""
from __future__ import annotations

import json
import math
import os
import time
from pathlib import Path

from . import db as D
from . import recall as R

ASSET = Path(__file__).resolve().parent / "dashboard.html"


def collect(conn, cfg: dict, ddir: Path, days: int = 30) -> dict:
    now = time.time()
    mems = []
    for r in conn.execute("SELECT * FROM memories ORDER BY importance DESC, created_at DESC"):
        m = dict(r)
        mems.append({
            "id": m["id"], "project": m["project"], "kind": m["kind"], "source": m["source"],
            "content": m["content"], "cue_text": m["cue_text"] or "", "cue_tools": m["cue_tools"] or "",
            "cue_pattern": m["cue_pattern"] or "", "also": m.get("cue_expansion") or "",
            "learned": sorted(D.get_assoc(m).items(), key=lambda kv: -kv[1])[:30],
            "importance": round(m["importance"], 3),
            "strength": round(R.strength(m, now, cfg["half_life_days"]), 3),
            "created": m["created_at"], "last_fired": m["last_fired_at"],
            "fired": m["fire_count"], "used": m["used_count"], "ignored": m["ignored_count"],
            "active": bool(m["active"]), "expanded": m.get("expanded_at") is not None,
        })
    inj = [dict(r) for r in conn.execute(
        """SELECT id, ts, event, score, outcome, memory_id, session_id, substr(situation, 1, 240) AS situation
           FROM injections WHERE ts > ? ORDER BY ts DESC LIMIT 5000""", (now - days * 86400,))]
    win = conn.execute("SELECT value FROM meta WHERE key = 'windows'").fetchone()
    N = int(win[0]) if win else 0
    edges = []
    from . import assoc as A
    from . import text as T
    min_n = A.min_support(N)
    if N >= 5:
        for a, b, n, da, dbf in conn.execute(
                """SELECT c.a, c.b, c.n, ta.df, tb.df FROM cooc c
                   JOIN token_df ta ON ta.token = c.a JOIN token_df tb ON tb.token = c.b WHERE c.n >= ?""", (min_n,)):
            if T.is_noise(a) or T.is_noise(b):
                continue
            p = n / N
            if not da or not dbf or p >= 1:
                continue
            npmi = math.log(p / ((da / N) * (dbf / N))) / -math.log(p)
            if npmi >= 0.35:
                edges.append([a, b, n, round(npmi, 3)])
        edges.sort(key=lambda e: -(e[3] * e[2] / (e[2] + 1)))
        edges = edges[:600]
    projects: dict[str, int] = {}
    for m in mems:
        projects[m["project"]] = projects.get(m["project"], 0) + 1
    for (p,) in conn.execute("SELECT DISTINCT project FROM episodes WHERE project IS NOT NULL"):
        projects.setdefault(p, 0)
    return {
        "generated_at": now, "days": days, "data_dir": str(ddir),
        "threshold": cfg["threshold"], "deep_threshold": cfg["deep_threshold"],
        "projects": [{"key": k, "label": "global" if k == "*" else (os.path.basename(k) or k), "memories": v}
                     for k, v in sorted(projects.items(), key=lambda kv: (kv[0] != "*", -kv[1]))],
        "memories": mems, "injections": inj,
        "graph": {"turns": N, "min_support": min_n,
                  "edges_total": conn.execute("SELECT COUNT(*) FROM cooc WHERE n >= ?", (min_n,)).fetchone()[0],
                  "edges": edges},
        "pending": {
            "episodes": conn.execute("SELECT COUNT(*) FROM episodes WHERE consolidated = 0").fetchone()[0],
            "expansion": conn.execute("SELECT COUNT(*) FROM memories WHERE active = 1 AND expanded_at IS NULL").fetchone()[0],
        },
    }


def render(data: dict) -> str:
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return ASSET.read_text(encoding="utf-8").replace("__SUBCONSCIOUS_DATA__", payload)


def write(conn, cfg, ddir: Path, out: Path | None = None) -> Path:
    out = out or (ddir / "dashboard.html")
    out.write_text(render(collect(conn, cfg, ddir)), encoding="utf-8")
    return out


def serve(ddir: Path, cfg: dict, port: int = 8765) -> None:
    """Live, read-only: every page load re-reads the store. Bound to localhost only."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path not in ("/", "/index.html"):
                self.send_error(404)
                return
            conn = D.connect(ddir)
            try:
                body = render(collect(conn, cfg, ddir)).encode("utf-8")
            finally:
                conn.close()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", port), H)
    print(f"Subconscious dashboard: http://127.0.0.1:{port}/  (Ctrl+C to stop)", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
