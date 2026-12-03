# Changelog

## 0.3.0 — 2026-12-03

- **User-defined routing.** `model="auto"` now walks an ordered list of rules (signal → alias) that you can replace without touching code: `DELEGATE_ROUTES` (inline JSON or a path to a JSON file), or `~/.cheaplane/routes.json`, re-read on every call. Conditions: `contains`, `longer_than`, `shorter_than`, `cjk_count_over`, `cjk_share_over`. With nothing configured, routing behaves exactly as in 0.2.x.
- `list_models()` now reports the aliases and rules actually in effect, where they came from, and why a malformed routes config was ignored.
- The deepseek / kimi / qwen / mimo / flash lineup is documented as an example setup; the README gains a "Make it yours" section.
- `SKILL.md` leads with the delegation principle (what to delegate, what never to, self-contained tasks, always review), which applies to any way of delegating; the `delegate` tool is presented as one way to do it.

## 0.2.2 — 2026-11-29

- Replace the retired `deepseek-chat` model id with `deepseek-v4-flash`; refresh prices to November 2026.
