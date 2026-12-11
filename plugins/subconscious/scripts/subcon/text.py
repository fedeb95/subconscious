"""Tokenisation and situation/cue extraction. Pure stdlib, no LLM."""
from __future__ import annotations

import json
import re

# Small bilingual (EN/IT) stopword list: enough to stop FTS from matching on glue words.
STOP = set(
    """
    a an the and or but if then else of to in on at by for with from as is are was were be been being
    it its this that these those there here i you he she we they me my your our their not no yes do does
    did done can could should would will shall may might must have has had just also only very so than
    too into out up down over under again more most some any all each other such own same about after
    before while when where why how what which who whom please let lets get got make made use used using
    il lo la i gli le un uno una di da del della dei delle degli in con su per tra fra e ed o ma se che
    chi cui non come dove quando perché perche anche più piu molto poco questo questa questi queste
    quello quella sono sei è e' era erano essere ho hai ha abbiamo avete hanno fare fai fa facciamo
    al allo alla ai agli alle dal dalla dai nel nella nei sul sulla sui mi ti ci vi si ne lo
    poi già gia ora adesso qui qua là la allora quindi però pero cosa tutto tutti ogni
    true false null none json txt md now ok okay good looks look too please thanks fine sure
    bene grazie ok va vai fammi dai
    """.split()
)

_WORD = re.compile(r"[A-Za-zÀ-ÿ_][A-Za-zÀ-ÿ0-9_\-\.]{1,}")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_PATHLIKE = re.compile(r"(?:[\w.\-]+/)+[\w.\-]+")
_NUM = re.compile(r"\b\d+(?:\.\d+)*\b")
_HEX = re.compile(r"\b0x[0-9a-fA-F]+\b|\b[0-9a-f]{7,40}\b")
_QUOTED_PATH = re.compile(r"(/[\w.\-]+)+")


def stem(w: str) -> str:
    """Deliberately crude EN/IT suffix stripping, applied identically to cues and situations
    (deploying/deploy, tests/test, migrazioni/migrazione, tabelle/tabella)."""
    if len(w) > 6 and w.endswith("ing"):
        w = w[:-3]
    elif len(w) > 5 and w.endswith("ed"):
        w = w[:-2]
    elif len(w) > 4 and w.endswith("s") and not w.endswith("ss"):
        w = w[:-1]
    if len(w) > 5 and w[-1] in "aeio":
        w = w[:-1]
    return w


def tokens(text: str, keep_compound: bool = True) -> list[str]:
    """Lower-cased content tokens. Splits snake/camel/kebab identifiers but also
    keeps the compound (e.g. `docker-compose`, `test_db`) so exact identifiers match strongly."""
    if not text:
        return []
    out: list[str] = []
    for m in _WORD.finditer(text):
        w = m.group(0).strip(".-_")
        if not w:
            continue
        low = w.lower()
        parts = re.split(r"[_\-\./]+", _CAMEL.sub("_", w))
        parts = [p.lower() for p in parts if len(p) > 1]
        if keep_compound and len(parts) > 1 and low not in STOP:
            out.append(low)
        for p in parts:
            if p not in STOP and not p.isdigit():
                out.append(stem(p))
    return out


def distinctive(text: str, limit: int = 40) -> list[str]:
    """Unique tokens in order of first appearance, dropping very short ones."""
    seen: dict[str, None] = {}
    for t in tokens(text):
        if len(t) >= 3 and t not in seen:
            seen[t] = None
        if len(seen) >= limit:
            break
    return list(seen)


# ---------------------------------------------------------------- machine noise
# Tool calls are full of tokens that say where things run, not what is being done: temp dirs
# (/tmp/claude-1003/...), the home folder and user name, the project's own absolute path,
# redirections, ids. They co-occur in every turn and would otherwise dominate the association graph.

INFRA = set("""
    tmp temp var usr opt private folders users home root null proc sys bin sbin lib64 cache caches
    claude anthropic local share config
    cd ls cat echo tail head grep rg sed awk xargs sort uniq wc less mkdir rm cp mv chmod touch pwd
    which export source bash sh zsh true false set
""".split())

_EPHEMERAL = re.compile(
    r"(?:/private)?/(?:tmp|var/folders)/\S*"   # temp files and dirs, whole path
    r"|\S*/\.claude/\S*"                       # Claude Code's own state
    r"|/dev/null|\b\d?>&\d\b|\b\d>"              # redirections
)
_HEXISH = re.compile(r"^(?=.*\d)[0-9a-f\-]{8,}$")


def _path_parts(p: str) -> set[str]:
    return {stem(x.lower()) for x in re.split(r"[/\\]+", p or "") if x} | {x.lower() for x in re.split(r"[/\\]+", p or "") if x}


_MACHINE: set[str] | None = None


def machine_tokens() -> set[str]:
    global _MACHINE
    if _MACHINE is None:
        import getpass
        import os
        import tempfile
        toks = set(INFRA)
        toks |= _path_parts(os.path.expanduser("~"))
        toks |= _path_parts(tempfile.gettempdir())
        try:
            toks.add(getpass.getuser().lower())
        except Exception:
            pass
        _MACHINE = toks
    return _MACHINE


def strip_machine(text: str, project: str | None = None) -> str:
    """Remove the parts of a command or path that describe the machine, not the work."""
    import os
    if not text:
        return ""
    out = _EPHEMERAL.sub(" ", text)
    for prefix in filter(None, [project if project and project != "*" else None, os.path.expanduser("~")]):
        out = out.replace(prefix.rstrip("/") + "/", " ").replace(prefix, " ")
    return out


USER_IGNORE: set[str] = set()   # filled from config "ignore_tokens" (see `cli.py ignore`)


def set_user_ignore(words) -> None:
    USER_IGNORE.clear()
    for w in words or []:
        w = str(w).strip().lower()
        if w:
            USER_IGNORE.update({w, stem(w)})


def is_noise(t: str, extra: set[str] | frozenset = frozenset()) -> bool:
    if t in extra or t in machine_tokens() or t in USER_IGNORE:
        return True
    if len(t) > 30 or _HEXISH.match(t):
        return True
    # ids and versioned junk: claude-1003, run_20251203, a1b2c3d4 (keeps e2e, s3, k8s, py3, http2)
    if any(c.isdigit() for c in t) and (len(t) >= 6 or re.search(r"\d{3,}", t)):
        return True
    return False


def clean_tokens(text: str, project: str | None = None, limit: int = 40) -> list[str]:
    """distinctive() for association learning: machine paths stripped, noise tokens dropped."""
    extra = frozenset(_path_parts(project)) if project and project != "*" else frozenset()
    return [t for t in distinctive(strip_machine(text, project), limit * 2) if not is_noise(t, extra)][:limit]


def related(a: str, b: str) -> bool:
    """Same word in two shapes (deploy / deploy-staging, test / tests): not an association."""
    return a == b or a in b or b in a


def paths(text: str) -> list[str]:
    return list(dict.fromkeys(m.group(0) for m in _PATHLIKE.finditer(text or "")))


def error_signature(error: str, max_lines: int = 3) -> str:
    """Stable fingerprint of an error: first meaningful lines with numbers, hashes and
    absolute paths normalised, so the same failure on another day still matches."""
    lines = [l.strip() for l in (error or "").splitlines() if l.strip()]
    # Skip the generic "Exit code N" line but keep it as a hint.
    meaningful = [l for l in lines if not l.lower().startswith("exit code")] or lines
    sig = " | ".join(meaningful[:max_lines])
    sig = _HEX.sub("<h>", sig)
    sig = _QUOTED_PATH.sub(lambda m: "<p>/" + m.group(0).rsplit("/", 1)[-1], sig)
    sig = _NUM.sub("<n>", sig)
    return sig[:300]


def tool_situation(tool_name: str, tool_input: dict | None) -> str:
    """Flatten a tool call into the text the subconscious 'perceives'."""
    ti = tool_input or {}
    bits = [tool_name or ""]
    for key in ("command", "description", "file_path", "notebook_path", "path", "pattern", "url", "query", "prompt"):
        v = ti.get(key)
        if isinstance(v, str) and v:
            bits.append(v[:500])
    if tool_name in ("Edit", "MultiEdit"):
        old = ti.get("old_string") or ""
        bits.append(old[:200])
    if tool_name.startswith("mcp__"):
        try:
            bits.append(json.dumps(ti, ensure_ascii=False)[:400])
        except Exception:
            pass
    return "\n".join(b for b in bits if b)


def tool_match_target(tool_name: str, tool_input: dict | None) -> str:
    """The string that a memory's regex cue (cue_pattern) is matched against."""
    ti = tool_input or {}
    for key in ("command", "file_path", "notebook_path", "url", "path"):
        v = ti.get(key)
        if isinstance(v, str) and v:
            return v
    try:
        return json.dumps(ti, ensure_ascii=False)[:600]
    except Exception:
        return ""


def command_head(command: str, n: int = 2) -> str:
    """`npm run test -- --watch` -> `npm run`; strips env assignments and sudo."""
    first = re.split(r"&&|\|\||;|\|", command or "")[0]
    words = [w for w in re.split(r"\s+", first.strip()) if w]
    # drop leading VAR=value assignments and wrappers
    while words and (re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]) or words[0] in ("sudo", "time", "env", "nohup", "exec")):
        words = words[1:]
    if not words:
        return ""
    head = [words[0]]
    # keep a subcommand (`git push`, `npm run`, `docker compose`) but not paths/args (`pytest tests/`)
    for w in words[1:n]:
        if re.fullmatch(r"[a-z][a-z0-9\-]*", w):
            head.append(w)
        else:
            break
    return " ".join(head)


def clip(text: str, n: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


CORRECTION_MARKERS = re.compile(
    r"(?ix)\b("
    r"no[,!.]|non\s+(così|cosi|farlo|fare|usare|toccare)|sbagliat\w*|invece|ti\s+avevo\s+detto|"
    r"smettila|basta\s+con|mai\s+\w+|sempre\s+\w+|ricorda(ti)?\b|"
    r"wrong|instead|don'?t|do\s+not|never|always|stop\s+\w+ing|i\s+told\s+you|remember"
    r")"
)

EXPLICIT_REMEMBER = re.compile(
    r"(?is)^\s*(?:ricorda(?:ti)?(?:\s+che)?|remember(?:\s+that)?|nota\s+per\s+il\s+futuro|note\s+for\s+the\s+future)\s*[:,]?\s*(.+)$"
)
