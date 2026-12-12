# Pawly Examples

- [`byom_quickstart.py`](byom_quickstart.py) — Zero-key offline end-to-end demo of `pawly.runner` (3-step lifecycle: BYOM models → 6-rule `register()` + zero-LLM chain discovery → 3-state `needs_input` / `needs_approval` / `completed` takeover loop).
- [`pawly.yaml`](pawly.yaml) — Declarative config for `pawly register --config`, `pawly models --config`, `pawly runtime-prompt --config`, and `pawly mcp --config`.
- [`specs/`](specs/) — Sample skill specs across Python (`@pawly.skill`), OpenAPI 3.1, MCP JSON, `SKILL.md`, and Pawprint YAML.
- [`quickstart_cloud.py`](quickstart_cloud.py) — Optional Pawly Cloud managed memory & hosted approvals quickstart.
