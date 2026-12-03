---
name: millen-cheaplane
description: "Delegate replaceable grunt work (boilerplate code, mechanical refactors, formatting, translation, summarizing long documents) to something cheaper than you, such as a cheap model or a subagent, and keep judgment work and final review yourself. Ships a `delegate` MCP tool with user-configurable routing as one way to do it. Trigger whenever a subtask is mechanical, well-specified, and doesn't need your full reasoning."
---

# Delegating grunt work

## The principle

Spend your expensive reasoning only where judgment matters; hand the churn to something cheaper. This holds however you delegate: a cheap model through the `delegate` tool below, a subagent, another agent, a script. Four rules:

**1. Delegate replaceable work.**
- Boilerplate / scaffolding code from a clear spec
- Mechanical refactors, formatting, lint fixes
- Translation; summarizing or extracting facts from long documents
- Routine prose: changelogs, docstrings, commit messages
- Anything you'd describe as "just churn this out"

**2. Never delegate judgment.**
- Planning, architecture, technical trade-offs
- **Final review of delegated output — always you**
- Talking to the user; judgment calls
- Anything where being subtly wrong is expensive

**3. Make the task self-contained.** Whoever receives it sees ONLY what you hand over — **no access to this conversation**. Include the spec, the actual input, and the exact output format you want.
- ❌ "fix the bug"
- ✅ "Here is a Python function: <code>. It raises KeyError on an empty dict. Return a corrected version that returns 0 instead, code only."

**4. Always review what comes back.** Delegated output is a draft from a cheaper worker. Check it before you rely on it; you own the final result. If it is wrong, fix it, retry with a clearer task, or do it yourself.

## One way to do it: the `delegate` tool

Three MCP tools: `delegate(task, model="auto", max_tokens=4000)` sends the task to a cheap model and returns its output; `list_models()` shows the aliases and the routing rules in effect; `savings()` shows how much premium quota delegation has kept off the main thread.

If the tools are missing, the server is not installed: `pip install cheaplane` (or `uvx cheaplane`), then `claude mcp add delegate cheaplane`. It needs an OpenAI-compatible endpoint for the cheap models (`DELEGATE_BASE_URL`, default `http://localhost:4000`, e.g. a local LiteLLM proxy); see the README.

If a call returns text starting with `[delegate-error]`, it failed: read the message, then retry, switch model, or do it yourself.

### Picking a model

You usually don't: the default `model="auto"` walks a list of routing rules (signal → alias) and takes the first match. Call `list_models()` to see the rules and aliases actually in effect on this machine. Pass an explicit alias only when you know better (e.g. force the long-context one for a huge document).

The built-in rules are an **example lineup**, not a requirement: code → `deepseek`, very long input → `kimi`, Chinese copy → `qwen`, multi-step → `mimo`, quick chores → `flash`, otherwise `deepseek`.

### Setting your own aliases and routes (no code edits)

- **Aliases** map a short name to the model name your endpoint serves: `DELEGATE_MODEL_MAP='{"fast": "my-small-model", "smart": "my-big-model"}'`, or the same JSON in `~/.claude/delegate-model-map.json` (re-read on every call).
- **Routes** decide what `auto` picks: JSON in `~/.cheaplane/routes.json` (re-read on every call), or in `DELEGATE_ROUTES` (inline JSON or a path to a JSON file):

```json
{
  "rules": [
    {"alias": "smart", "contains": ["refactor", "stack trace"]},
    {"alias": "long",  "longer_than": 20000},
    {"alias": "fast",  "shorter_than": 800, "contains": ["translate", "format"]}
  ],
  "default": "fast",
  "notes": {"fast": "chores", "smart": "code", "long": "big documents"}
}
```

First matching rule wins; every condition in a rule must hold. Conditions: `contains` (any of these substrings, case-insensitive), `longer_than` / `shorter_than` (characters), `cjk_count_over` / `cjk_share_over` (Han characters, as a count or a 0-1 share). Leave out `rules` to keep the built-in ones and change only `default`. A malformed config is ignored, and `list_models()` says why.

Occasionally call `savings` to see how much premium quota delegation has kept off the main thread.
