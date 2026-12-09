#!/usr/bin/env python3
"""Build a demo store (made-up project "acme-api", 30 days of activity) and render the dashboard,
optionally screenshotting it for the README.

    python3 docs/demo.py                 # writes docs/demo-dashboard.html
    python3 docs/demo.py --screenshot    # also docs/dashboard-light.png and docs/dashboard-dark.png (needs playwright)

All data here is synthetic; it only exists to show what the dashboard looks like.
"""
from __future__ import annotations

import argparse
import random
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "plugins" / "subconscious" / "scripts"))

from subcon import assoc as A  # noqa: E402
from subcon import config as C  # noqa: E402
from subcon import dashboard as DB  # noqa: E402
from subcon import db as D  # noqa: E402

PROJECT = "/home/dev/acme-api"
DAY = 86400

MEMORIES = [
    # content, kind, source, importance, cue_text, tools, pattern, expansion, learned, scope
    ("Staging deploys go only through `make deploy-staging`, never `kubectl apply` by hand.",
     "warning", "explicit", 0.94, "deploying to staging", "", "",
     "deploy ; ship ; release ; roll out ; push to staging | ship it to staging | kubectl apply -f k8s/staging",
     {"ship": 0.73, "rollout": 0.52, "helm": 0.31}, PROJECT),
    ("Use pnpm in this repo, never npm: the lockfile is pnpm-lock.yaml.",
     "preference", "correction", 0.88, "installing or adding JavaScript packages", "Bash", r"(^|\s)(npm|yarn)\s",
     "dependencies ; add package ; install deps ; lockfile | npm install lodash | yarn add react",
     {"lodash": 0.35, "frontend": 0.31}, PROJECT),
    ("`pytest tests/` failed (ModuleNotFoundError: No module named 'app'). What worked instead: `PYTHONPATH=src pytest tests/ -q`",
     "lesson", "heuristic", 0.79, "pytest modulenotfounderror app", "Bash", r"(^|[;&|(]\s*)([A-Za-z_]\w*=\S*\s+)*pytest(\s|$)",
     "run the tests ; test suite ; unit tests | pytest tests/unit -x",
     {"unit": 0.58, "integration": 0.41}, PROJECT),
    ("Migrations are generated with `alembic revision --autogenerate`, never hand-written.",
     "warning", "explicit", 0.86, "creating or editing a database migration file", "Write,Edit", r"migrations/versions/",
     "schema change ; new table ; add column ; migrate | alembic/migrations/versions/0042_users.py", {}, PROJECT),
    ("Flaky end-to-end tests: rerun with `pytest --reruns 2` before debugging a single red run.",
     "lesson", "llm", 0.71, "an e2e or playwright test fails once", "Bash", r"e2e|playwright",
     "flaky ; intermittent ; red on CI ; retry | pytest e2e/checkout", {"checkout": 0.47, "playwright": 0.66}, PROJECT),
    ("Secrets live in `.env.local`, which is git-ignored. Never commit `.env*` files.",
     "warning", "llm", 0.83, "committing files or editing environment configuration", "Bash,Write", r"git (add|commit)|\.env",
     "secrets ; api key ; credentials ; dotenv | git add -A", {}, "*"),
    ("Run `ruff check --fix` before committing: CI fails on lint errors.",
     "preference", "llm", 0.64, "about to commit python changes", "Bash", r"git commit",
     "lint ; format ; pre-commit | git commit -m", {"lint": 0.4}, PROJECT),
    ("The frontend build needs Node 18; Node 20 breaks the legacy webpack config.",
     "fact", "heuristic", 0.12, "building the frontend", "Bash", r"webpack|npm run build",
     "", {}, PROJECT),
]

SITUATIONS = {
    0: [("prompt", "ok, ship it to staging"), ("pretool", "Bash kubectl apply -f k8s/staging/api.yaml"), ("deep", "looks good, now roll it out to staging")],
    1: [("pretool", "Bash npm install date-fns"), ("pretool", "Bash yarn add zod"), ("prompt", "add lodash to the frontend")],
    2: [("pretool", "Bash pytest tests/unit -x"), ("failure", "Bash pytest tests/ ModuleNotFoundError: No module named 'app'")],
    3: [("pretool", "Write alembic/migrations/versions/0051_add_invoices.py"), ("prompt", "add a column for the invoice due date")],
    4: [("failure", "Bash pytest e2e/checkout -x AssertionError: timeout waiting for #pay"), ("pretool", "Bash pytest e2e/playwright/login")],
    5: [("pretool", "Bash git add -A"), ("pretool", "Write .env.production")],
    6: [("pretool", "Bash git commit -m 'refactor billing service'")],
    7: [("pretool", "Bash npm run build")],
}

WINDOWS = [
    ("ship it", ["make deploy-staging", "make smoke-test"]),
    ("looks good, ship", ["make deploy-staging"]),
    ("ship to staging please", ["make deploy-staging", "kubectl rollout status deploy/api -n staging"]),
    ("run the unit tests", ["PYTHONPATH=src pytest tests/unit -q"]),
    ("tests again", ["PYTHONPATH=src pytest tests -q"]),
    ("add date-fns", ["pnpm add date-fns"]),
    ("install the deps", ["pnpm install"]),
    ("new migration for invoices", ["alembic revision --autogenerate -m invoices", "alembic upgrade head"]),
    ("migrate the database", ["alembic upgrade head"]),
    ("the checkout e2e is red again", ["pytest --reruns 2 e2e/checkout"]),
    ("lint and commit", ["ruff check --fix .", "git commit -m 'lint'"]),
    ("profile the slow endpoint", ["py-spy record -o out.svg -- python app.py"]),
    ("bump fastapi", ["uv add fastapi", "uv lock"]),
    ("why is the docker image so big", ["docker history api:latest"]),
]


def build(ddir: Path) -> None:
    rnd = random.Random(42)
    now = time.time()
    conn = D.connect(ddir)
    ids = []
    for i, (content, kind, source, imp, cue, tools, pat, also, learned, scope) in enumerate(MEMORIES):
        mid = D.add_memory(conn, project=scope, kind=kind, content=content, source=source, importance=imp,
                           cue_tools=tools, cue_pattern=pat, cue_text=cue, cue_expansion=also)
        created = now - rnd.uniform(24, 29) * DAY + i * 3600
        conn.execute("UPDATE memories SET created_at = ?, expanded_at = ? WHERE id = ?",
                     (created, created + 600 if also else None, mid))
        if learned:
            D.set_assoc(conn, mid, learned)
        ids.append(mid)
    conn.execute("UPDATE memories SET active = 0 WHERE id = ?", (ids[7],))

    # 30 days of intrusions, more frequent recently, mostly used.
    weights = [9, 8, 7, 4, 5, 3, 3, 1]
    for d in range(30):
        for _ in range(rnd.choice([0, 1, 1, 2, 2, 3, 3, 4]) + (1 if d < 10 else 0)):
            k = rnd.choices(range(8), weights)[0]
            event, sit = rnd.choice(SITUATIONS[k])
            ts = now - d * DAY - rnd.uniform(0.2, 0.9) * DAY if d else now - rnd.uniform(0.05, 0.4) * DAY
            p_used = {0: .8, 1: .85, 2: .75, 3: .8, 4: .55, 5: .7, 6: .45, 7: .2}[k]
            outcome = None if (d == 0 and rnd.random() < .5) else ("used" if rnd.random() < p_used else "ignored")
            score = round(rnd.uniform(0.52, 0.86), 2)
            conn.execute(
                """INSERT INTO injections (session_id, prompt_id, memory_id, ts, event, score, situation, outcome)
                   VALUES (?,?,?,?,?,?,?,?)""", (f"demo{d}-{k}", f"p{d}", ids[k], ts, event, score, sit, outcome))
    for mid in ids:
        r = conn.execute("""SELECT COUNT(*) n, SUM(outcome = 'used') u, SUM(outcome = 'ignored') g, MAX(ts) last
                            FROM injections WHERE memory_id = ?""", (mid,)).fetchone()
        conn.execute("UPDATE memories SET fire_count = ?, used_count = ?, ignored_count = ?, last_fired_at = ? WHERE id = ?",
                     (r["n"], r["u"] or 0, r["g"] or 0, r["last"], mid))

    # Co-occurrence graph through the real learning code.
    for j in range(60):
        prompt, cmds = WINDOWS[j % len(WINDOWS)] if j % 3 else rnd.choice(WINDOWS)
        sid = f"win{j}"
        D.log_episode(conn, session_id=sid, prompt_id="x", project=PROJECT, kind="prompt", text=prompt)
        for c in cmds:
            D.log_episode(conn, session_id=sid, prompt_id="x", project=PROJECT, kind="tool", tool="Bash", target=c)
        A.update_cooc(conn, sid)
    for j in range(25):
        D.log_episode(conn, session_id="raw", prompt_id="y", project=PROJECT, kind="tool", tool="Bash", target=f"ls {j}")
    conn.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default=str(HERE))
    ap.add_argument("--screenshot", action="store_true")
    args = ap.parse_args()
    out_dir = Path(args.out_dir)
    ddir = Path(tempfile.mkdtemp(prefix="subcon-demo-"))
    build(ddir)
    conn = D.connect(ddir)
    data = DB.collect(conn, C.load(ddir), ddir)
    data["data_dir"] = "~/.claude/plugins/data/subconscious-subconscious-memory"
    html = out_dir / "demo-dashboard.html"
    html.write_text(DB.render(data), encoding="utf-8")
    print(f"wrote {html}")
    if args.screenshot:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            b = p.chromium.launch()
            for scheme in ("light", "dark"):
                pg = b.new_page(viewport={"width": 1280, "height": 1240}, color_scheme=scheme, device_scale_factor=2)
                pg.goto(html.resolve().as_uri())
                pg.wait_for_timeout(250)
                pg.select_option("#project", PROJECT)
                pg.locator(".mem-row").first.click()
                pg.wait_for_timeout(150)
                shot = out_dir / f"dashboard-{scheme}.png"
                pg.screenshot(path=str(shot))
                print(f"wrote {shot}")
            b.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
