#!/usr/bin/env python3
"""
Cheaplane — delegate MCP server
===============================
Gives a main agent (e.g. Claude Code on a premium subscription) one extra tool to
offload *replaceable grunt work* to cheaper models, while it keeps the judgment
work (planning, architecture, final review) for itself — saving premium quota
without losing main-thread quality.

⭐ Billing isolation (the core idea): this process makes a plain HTTP call to a
   local OpenAI-compatible proxy with its own key. It never shares a process or
   credentials with the main agent's subscription auth — the two are physically
   isolated and can't cross.

⭐ Auto-routing (v0.2, configurable since v0.3): with model="auto" (the default)
   Cheaplane picks a cheap model from the task itself by walking an ordered list
   of rules (signal → alias). The built-in rules are only an example lineup —
   code → deepseek, very long input → kimi, Chinese → qwen, multi-step → mimo,
   quick chores → flash. Define your own with DELEGATE_ROUTES or
   ~/.cheaplane/routes.json, no code edit. An explicit alias always wins.

⭐ Savings ledger (v0.2): each delegated call appends one line of METADATA ONLY
   (never the task content) to ~/.cheaplane/usage.jsonl, so the `savings` tool
   can show what you've kept off your premium quota. Opt out: DELEGATE_NO_LOG=1.

Dependencies: just the mcp SDK (1.x or 2.x); everything else is the Python stdlib.
"""
import os
import sys
import json
import time
import urllib.request
import urllib.error

try:
    # mcp >= 2.0 renamed FastMCP to MCPServer; the constructor, @tool() and run() are unchanged.
    from mcp.server.mcpserver import MCPServer as _Server
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server

# Upstream = local LiteLLM proxy by default; override via env to target any OpenAI-compatible endpoint
BASE_URL = os.environ.get("DELEGATE_BASE_URL", "http://localhost:4000")
API_KEY = os.environ.get("DELEGATE_API_KEY", "sk-litellm")  # a local proxy ignores the key; set a real one for real endpoints
TIMEOUT = int(os.environ.get("DELEGATE_TIMEOUT", "120"))    # per-call timeout (seconds); raise for long docs

# Savings ledger (metadata only — never task content). Opt out with DELEGATE_NO_LOG=1.
NO_LOG = os.environ.get("DELEGATE_NO_LOG") == "1"
LOG_PATH = os.path.expanduser(os.environ.get("DELEGATE_LOG", "~/.cheaplane/usage.jsonl"))

# Public list prices per 1M tokens (November 2026) — used ONLY for the savings estimate.
PREMIUM_IN, PREMIUM_OUT = 4.00, 20.00   # Claude Opus 5.5 API, for reference
CHEAP_IN, CHEAP_OUT = 0.30, 1.20        # DeepSeek V4 Flash, peak rate (conservative)

# Friendly aliases -> the model_name your proxy exposes for each cheap model.
# Defaults are the alias names themselves; remap without touching code via the
# DELEGATE_MODEL_MAP env var (JSON), e.g. '{"deepseek": "deepseek-v4-flash"}',
# or the hot-reload file below. A raw proxy model_name also works directly.
MODEL_ALIASES = {
    "deepseek": "deepseek",   # code / balanced
    "mimo":     "mimo",       # reasoning / multi-step
    "flash":    "flash",      # fast / formatting / translation
    "kimi":     "kimi",       # long documents, very large context
    "qwen":     "qwen",       # Chinese copywriting
}

def _warn(msg: str) -> None:
    # stderr only: stdout carries the MCP protocol stream.
    print(f"[cheaplane] {msg}", file=sys.stderr)


def _lower_keys(m: dict) -> dict:
    """Aliases are case-insensitive: store every key lowercased."""
    return {str(k).lower(): v for k, v in m.items()}


_env_map = os.environ.get("DELEGATE_MODEL_MAP")
if _env_map:
    try:
        _parsed = json.loads(_env_map)
    except (ValueError, TypeError):
        _parsed = None  # malformed JSON -> keep the defaults above
    if isinstance(_parsed, dict):
        MODEL_ALIASES.update(_lower_keys(_parsed))
    else:
        _warn("DELEGATE_MODEL_MAP is not a JSON object; ignored")

# Hot-reload config file: re-read on every call so edits apply to all running
# sessions without a restart. Takes priority over env var + defaults.
_MAP_FILE = os.path.expanduser("~/.claude/delegate-model-map.json")

def _get_aliases() -> dict:
    """Return the alias map, preferring the hot-reload file over startup-time defaults."""
    try:
        with open(_MAP_FILE) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return MODEL_ALIASES
    if not isinstance(data, dict):
        _warn(f"{_MAP_FILE} is not a JSON object; ignored")
        return MODEL_ALIASES
    return {**MODEL_ALIASES, **_lower_keys(data)}


# Routing rules for model="auto": an ordered list, first match wins, else the
# default alias. Each rule names an alias plus conditions; ALL conditions given in
# a rule must hold (a rule with none always matches):
#   contains        : list of substrings, case-insensitive — at least one present
#   longer_than     : task length in characters is more than this
#   shorter_than    : task length in characters is less than this
#   cjk_count_over  : more than this many CJK ideographs (Han characters)
#   cjk_share_over  : CJK ideographs make up more than this share (0-1) of the task
# These built-in rules are an EXAMPLE lineup. Replace them without touching code:
# DELEGATE_ROUTES (inline JSON, or a path to a JSON file), else
# ~/.cheaplane/routes.json if it exists. Read on every call, so edits apply live.
# Order matters here: code beats length (code models handle long code), length
# beats language (long Chinese docs still want the long-context model).
DEFAULT_ROUTES = {
    "rules": [
        {"alias": "deepseek", "contains": ["```", "def ", "class ", "function", "refactor", "regex",
                                           "stack trace", "compile", "typescript", "interface", "sql",
                                           "json", "yaml", "unit test", "bug", "lint", "docstring"]},
        {"alias": "kimi", "longer_than": 12000},
        {"alias": "qwen", "cjk_count_over": 20, "cjk_share_over": 0.15},
        {"alias": "mimo", "contains": ["step by step", "multi-step", "pipeline", "workflow",
                                       "orchestrate", "subtasks", "break this down"]},
        {"alias": "flash", "shorter_than": 600, "contains": ["translate", "format", "reword", "rewrite",
                                                             "fix typo", "rename", "bullet", "summarize"]},
    ],
    "default": "deepseek",
    "notes": {
        "deepseek": "code / balanced",
        "mimo":     "reasoning / multi-step agent chains",
        "flash":    "fast / formatting / translation",
        "kimi":     "long documents, very large context",
        "qwen":     "Chinese copywriting",
    },
}

_ROUTES_FILE = os.path.expanduser("~/.cheaplane/routes.json")
_RULE_KEYS = {"alias", "contains", "longer_than", "shorter_than", "cjk_count_over", "cjk_share_over"}


def _check_routes(cfg) -> dict:
    """Validate a routes config; raise ValueError on anything malformed (typos included)."""
    if not isinstance(cfg, dict):
        raise ValueError("routes config must be a JSON object")
    unknown = set(cfg) - {"rules", "default", "notes"}
    if unknown:
        raise ValueError(f"unknown top-level keys {sorted(unknown)}")
    rules = cfg.get("rules", DEFAULT_ROUTES["rules"])
    if not isinstance(rules, list):
        raise ValueError('"rules" must be a list')
    for i, r in enumerate(rules):
        if not isinstance(r, dict) or not isinstance(r.get("alias"), str) or not r["alias"]:
            raise ValueError(f"rule {i} needs an \"alias\" string")
        bad = set(r) - _RULE_KEYS
        if bad:
            raise ValueError(f"rule {i} has unknown keys {sorted(bad)}")
        c = r.get("contains")
        if c is not None and not (isinstance(c, list) and all(isinstance(x, str) for x in c)):
            raise ValueError(f'rule {i}: "contains" must be a list of strings')
        for k in ("longer_than", "shorter_than", "cjk_count_over", "cjk_share_over"):
            if k in r and (isinstance(r[k], bool) or not isinstance(r[k], (int, float))):
                raise ValueError(f'rule {i}: "{k}" must be a number')
    default = cfg.get("default", DEFAULT_ROUTES["default"])
    if not isinstance(default, str) or not default:
        raise ValueError('"default" must be a non-empty string')
    notes = cfg.get("notes", {})
    if not isinstance(notes, dict):
        raise ValueError('"notes" must be an object')
    return {"rules": rules, "default": default, "notes": notes}


def _get_routes() -> tuple:
    """Return (routes, source, error). Falls back to the built-in rules on any problem."""
    raw = os.environ.get("DELEGATE_ROUTES", "").strip()
    try:
        if raw.startswith("{"):
            source, text = "DELEGATE_ROUTES (inline JSON)", raw
        else:
            path = os.path.expanduser(raw) if raw else _ROUTES_FILE
            if not raw and not os.path.isfile(path):
                return DEFAULT_ROUTES, "built-in example", None
            source = path if raw else "~/.cheaplane/routes.json"
            with open(path, encoding="utf-8") as f:
                text = f.read()
        return _check_routes(json.loads(text)), source, None
    except (OSError, ValueError) as e:
        return DEFAULT_ROUTES, "built-in example", f"ignored your routes config: {e}"


def _rule_matches(rule: dict, task: str, low: str, cjk: int) -> bool:
    if "contains" in rule and not any(s.lower() in low for s in rule["contains"]):
        return False
    if "longer_than" in rule and not len(task) > rule["longer_than"]:
        return False
    if "shorter_than" in rule and not len(task) < rule["shorter_than"]:
        return False
    if "cjk_count_over" in rule and not cjk > rule["cjk_count_over"]:
        return False
    if "cjk_share_over" in rule and not cjk > len(task) * rule["cjk_share_over"]:
        return False
    return True


def _pick_model(task: str, routes: dict = None) -> str:
    """Router for model='auto' — cheap, deterministic, explainable: first matching rule wins."""
    routes = routes or _get_routes()[0]
    low = task.lower()
    cjk = sum(1 for c in task if "\u4e00" <= c <= "\u9fff")
    for rule in routes["rules"]:
        if _rule_matches(rule, task, low, cjk):
            return rule["alias"]
    return routes["default"]


def _describe_rule(rule: dict) -> str:
    parts = []
    if "contains" in rule:
        shown = ", ".join(repr(x) for x in rule["contains"][:4])
        more = f" +{len(rule['contains']) - 4} more" if len(rule["contains"]) > 4 else ""
        parts.append(f"contains any of [{shown}{more}]")
    for k, label in (("longer_than", "longer than {} chars"), ("shorter_than", "shorter than {} chars"),
                     ("cjk_count_over", "more than {} CJK chars"), ("cjk_share_over", "CJK share over {}")):
        if k in rule:
            parts.append(label.format(rule[k]))
    return f"{' and '.join(parts) or 'always'} -> {rule['alias']}"


def _log(alias: str, real_model: str, usage: dict, task_chars: int, out_chars: int) -> None:
    """Append one metadata-only line to the savings ledger. Never logs content."""
    if NO_LOG:
        return
    try:
        parent = os.path.dirname(LOG_PATH)
        if parent:
            os.makedirs(parent, exist_ok=True)
        rec = {"ts": int(time.time()), "alias": alias, "model": real_model,
               "in_tok": usage.get("prompt_tokens"), "out_tok": usage.get("completion_tokens"),
               "task_chars": task_chars, "out_chars": out_chars}
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
    except Exception:
        pass  # bookkeeping must never break a delegation


mcp = _Server("delegate")


@mcp.tool()
def delegate(task: str, model: str = "auto", max_tokens: int = 4000) -> str:
    """Offload a self-contained subtask to a cheaper model and return its output.

    WHEN TO USE: hand off *replaceable grunt work* to save your premium tokens —
    boilerplate code, small bug fixes, formatting, translation, reading/summarizing
    long documents, drafting routine copy. Do NOT delegate judgment work (planning,
    architecture, final review, talking to the user) — keep that for yourself.

    The delegated model sees ONLY the `task` string and has NO access to this
    conversation. So make `task` fully self-contained (include all needed context).

    Args:
        task: Complete, self-contained instruction for the cheap model.
        model: "auto" (default) routes by task using the active rules — call
               list_models() to see them (the built-in example: code→deepseek,
               long docs→kimi, Chinese→qwen, multi-step→mimo, chores→flash).
               Or force an alias, or a raw proxy model_name.
        max_tokens: Output cap. Default 4000 (kept large so reasoning models that
               spend budget on hidden thinking still return non-empty text).

    Note: a call typically takes ~10-60s (longer for big inputs) and blocks until
    the cheap model returns, so prefer one focused task per call.

    Returns:
        The model's text output, or a string starting with "[delegate-error]" on failure.
    """
    if not task.strip():
        return "[delegate-error] empty task — pass the full, self-contained instruction."
    aliases = _get_aliases()
    alias = _pick_model(task) if model.lower() == "auto" else model
    real_model = aliases.get(alias.lower(), alias)  # alias keys are stored lowercased
    body = json.dumps({
        "model": real_model,
        "messages": [{"role": "user", "content": task}],
        "max_tokens": max_tokens,
    }).encode()
    req = urllib.request.Request(
        f"{BASE_URL}/v1/chat/completions",
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {API_KEY}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            d = json.load(r)
    except urllib.error.HTTPError as e:
        detail = e.read()[:300].decode("utf-8", "replace")
        return f"[delegate-error] HTTP {e.code} from {real_model}: {detail}"
    except Exception as e:
        return f"[delegate-error] {type(e).__name__}: {e} (is your proxy up at {BASE_URL}?)"

    ch = (d.get("choices") or [{}])[0]
    text = (ch.get("message") or {}).get("content") or ""
    if not text.strip():
        # A reasoning model may spend its budget on hidden thinking: content comes
        # back empty though the model is alive — hint to raise the cap.
        return (f"[delegate-error] empty output from {real_model} "
                f"(finish={ch.get('finish_reason')}); try a larger max_tokens.")
    _log(alias, real_model, d.get("usage") or {}, len(task), len(text))
    return text


@mcp.tool()
def savings() -> str:
    """Show what delegating has kept off your premium quota (estimates, list prices)."""
    try:
        with open(LOG_PATH, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        return ("No delegations logged yet — run a few delegate() calls first. "
                "(Logging disabled? unset DELEGATE_NO_LOG.)")
    now = time.time()
    tot = {"n": 0, "in": 0, "out": 0}
    week = {"n": 0, "in": 0, "out": 0}
    for ln in lines:
        try:
            r = json.loads(ln)
        except ValueError:
            continue  # skip a corrupt line rather than fail the report
        if not isinstance(r, dict):
            continue  # valid JSON but not a ledger record (e.g. a bare number)
        it, ot = r.get("in_tok"), r.get("out_tok")
        i = it if isinstance(it, int) else max(1, r.get("task_chars", 0) // 4)   # ~4 chars/token fallback
        o = ot if isinstance(ot, int) else max(1, r.get("out_chars", 0) // 4)
        tot["n"] += 1; tot["in"] += i; tot["out"] += o
        if now - r.get("ts", 0) <= 7 * 86400:
            week["n"] += 1; week["in"] += i; week["out"] += o
    if not tot["n"]:
        return "No delegations logged yet — run a few delegate() calls first."

    def cost(b, in_rate, out_rate):
        return (b["in"] * in_rate + b["out"] * out_rate) / 1e6

    prem = cost(tot, PREMIUM_IN, PREMIUM_OUT)
    cheap = cost(tot, CHEAP_IN, CHEAP_OUT)
    week_prem = cost(week, PREMIUM_IN, PREMIUM_OUT)
    mult = (prem / cheap) if cheap else 0.0
    return (f"Cheaplane savings — all time\n"
            f"  delegated calls : {tot['n']}\n"
            f"  tokens offloaded: ~{tot['in']:,} in / ~{tot['out']:,} out\n"
            f"  premium cost avoided (Opus list): ~${prem:,.2f}\n"
            f"  actually spent (DeepSeek-class) : ~${cheap:,.2f}  (≈{mult:.0f}× cheaper, in+out blended)\n"
            f"  last 7 days     : {week['n']} calls, ~${week_prem:,.2f} avoided\n"
            f"(estimates from logged token counts at public list prices; your main thread\n"
            f" runs on subscription quota — the real win is the quota you kept)")


@mcp.tool()
def list_models() -> str:
    """List the aliases delegate() can use and the active auto-routing rules."""
    routes, source, error = _get_routes()
    aliases = {k: v for k, v in _get_aliases().items() if not k.startswith("_")}
    notes = {**DEFAULT_ROUTES["notes"], **routes.get("notes", {})}
    names = list(aliases)
    for a in [r["alias"] for r in routes["rules"]] + [routes["default"]]:
        a = a.lower()
        if a not in names:
            names.append(a)  # routed to but not in the alias map: sent to the proxy as-is
    out = {
        "auto": {
            "what": "DEFAULT — first matching rule wins, else the default alias",
            "routes_from": source,
            "rules": [_describe_rule(r) for r in routes["rules"]],
            "default": routes["default"],
        },
        "aliases": {
            n: {"model": aliases.get(n, n), **({"use": notes[n]} if n in notes else {})}
            for n in names
        },
    }
    if error:
        out["auto"]["warning"] = error
    return json.dumps(out, ensure_ascii=False, indent=2)


def main() -> None:
    """Console-script entry point (`cheaplane`), also used by `python server.py`."""
    mcp.run()


if __name__ == "__main__":
    main()
