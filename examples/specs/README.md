# [OSS Examples] Multi-Spec Skill Examples & Pawly Skill Contract

Pawly connects local skills in **any** standard specification format to the unified **Pawly Cloud Leaderboard Engine** (*Cloud Brain, Local Hands*):

- Keep all handler code, private prompts, and production credentials **100% local**.
- Register skills written in **any** of the 5 formats below into `.pawly/registry.json` with `pawly register`.
- Validate locally with `pawly doctor`, inspect with `pawly list`, run end-to-end with `pawly run`, or expose to Cursor / Claude Code via `pawly mcp`.

## Included Specs

| Folder | Spec Type | Best For |
| :--- | :--- | :--- |
| `python_decorator/` | `@pawly.skill` Python SDK | Native Python agents, local business logic & DB calls |
| `mcp_json/` | MCP Tool JSON (`inputSchema`) | Model Context Protocol servers & tool manifests |
| `openapi_http/` | OpenAPI 3.1 REST Spec | Existing HTTP microservices & internal APIs |
| `skill_md/` | `SKILL.md` Workflow Spec | Claude Skills & natural-language playbooks |
| `pawprint_yaml/` | Pawprint Boundary YAML | Declarative `allow / smart / review / block` guardrails |

## The Pawly Local Skill Contract

1. **Verb-noun `snake_case` names** (`search_products`, `issue_refund` — avoid generic names like `helper`, `run`, `handle`).
2. **Clear 1-sentence description** stating what the skill does, when to call it, and what it returns.
3. **Explicit typed parameters & JSON-serializable `dict` output**.
4. **Safety boundary**: mark sensitive, financial, or irreversible mutations with `write=True, require_approval=True` (or `x-pawly-require-approval: true` in OpenAPI / `require_approval: true` in MCP / `require_user_confirmation: true` in Pawprint YAML).
5. **No secrets in descriptions or schemas** — load credentials from local environment variables only.
6. **Idempotent write handlers** returning structured `{"status": "..."}` dicts.

## Register & Validate All Specs in 10 Seconds

```bash
pip install -U pawly
pawly login
pawly register ./examples/specs --knowledge ./examples/docs --strict
pawly list
pawly doctor
pawly run "Find wireless headphones under 350 USD and place an order" --user-id usr_demo
```
