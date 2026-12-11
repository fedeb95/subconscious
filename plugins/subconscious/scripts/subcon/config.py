"""Configuration: defaults < data_dir/config.json < plugin userConfig (CLAUDE_PLUGIN_OPTION_*) < SUBCON_* env."""
from __future__ import annotations

import json
import os
from pathlib import Path

DEFAULTS: dict = {
    # --- gating ---
    "threshold": 0.5,              # min score for the fast path
    "deep_threshold": 0.6,         # stricter bar for the slow path (it interrupts)
    "min_relevance": 0.3,          # a memory must be at least this relevant, however important
    "max_per_event": 1,            # at most N recollections per hook event
    "max_per_turn": 2,             # ... and per user turn (prompt_id)
    "max_per_session": 12,         # ... and per session
    "refractory_minutes": 30,      # same memory can't resurface in the same session within this window
    "max_fires_per_session": 2,    # same memory surfaces at most N times per session
    "max_chars": 500,              # per recollection
    # --- memory dynamics ---
    "half_life_days": 45,          # base forgetting time-constant, stretched by successful use
    "importance_by_source": {"explicit": 0.9, "correction": 0.8, "failure": 0.7, "llm": 0.6, "heuristic": 0.55},
    "used_bonus": 0.08,
    "ignored_penalty": 0.06,
    "deactivate_below": 0.15,      # importance floor: below this a memory goes dormant
    # --- LLM (optional, background only) ---
    "use_llm": True,
    "llm_command": ["claude", "-p", "--model", "haiku", "--output-format", "text",
                    "--settings", "{\"disableAllHooks\": true}"],
    "llm_timeout": 60,
    "consolidate_min_episodes": 1, # only consolidate when there is something salient
    # --- associations ---
    "ignore_tokens": [],           # words never to learn associations for (see `cli.py ignore`)
}


def data_dir(explicit: str | None = None) -> Path:
    d = explicit or os.environ.get("SUBCON_DATA") or os.environ.get("CLAUDE_PLUGIN_DATA")
    p = Path(d) if d else Path.home() / ".claude" / "subconscious"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _coerce(v: str):
    low = v.strip().lower()
    if low in ("true", "1", "yes", "on"):
        return True
    if low in ("false", "0", "no", "off"):
        return False
    try:
        return float(v) if "." in v else int(v)
    except ValueError:
        return v


def load(ddir: Path) -> dict:
    cfg = json.loads(json.dumps(DEFAULTS))
    f = ddir / "config.json"
    if f.exists():
        try:
            cfg.update(json.loads(f.read_text()))
        except Exception:
            pass
    for prefix in ("CLAUDE_PLUGIN_OPTION_", "SUBCON_OPT_"):
        for k, v in os.environ.items():
            if k.startswith(prefix):
                key = k[len(prefix):].lower()
                if key in cfg and not isinstance(cfg[key], (dict, list)):
                    cfg[key] = _coerce(v)
    from . import text as T
    T.set_user_ignore(cfg.get("ignore_tokens"))
    return cfg
