# Open Pawly Multi-Spec Examples & 6-Point Skill Contract

Open Pawly is the **local open-source runtime & multi-spec adapter** for **Pawly Cloud AWM** (*Cloud Brain, Local Hands*):

- Keep all handler code, private prompts, and production credentials **100% local**.
- Register skills written in **any** of the 5 standard formats below into `.pawly/registry.json`.
- Validate your local specs with `pawly doctor`, plan with `pawly route`, and run end-to-end with `pawly achieve`.

## Included Specs

| Folder | Spec Type | Best For |
| --- | --- | --- |
| `python_decorator/` | `@pawly.skill` Python SDK | Native Python agents, local business logic & DB calls |
| `mcp_json/` | MCP Tool JSON (`inputSchema`) | Model Context Protocol servers & tool manifests |
| `openapi_http/` | OpenAPI 3.1 REST Spec | Existing HTTP microservices & internal APIs |
| `skill_md/` | `SKILL.md` Workflow Spec | Claude Skills & natural-language playbooks |
| `pawprint_yaml/` | Pawprint Boundary YAML | Declarative `allow / smart / review / block` guardrails |

## The 6-Point Pawly Local Skill Spec Contract

1. **Verb-noun `snake_case` names** (`search_products`, `issue_refund` — avoid `helper`, `run`, `handle`).
2. **Clear 1-sentence description** stating what the skill does, when to call it, and what it returns.
3. **Explicit typed parameters & JSON-serializable `dict` output**.
4. **Safety boundary**: mark sensitive/financial/irreversible mutations with `operation="write", requires_handoff=True` (or `require_user_confirmation: true`).
5. **No secrets in descriptions or schemas** — load credentials from local environment variables only.
6. **Idempotent write handlers** returning structured `{"status": "..."}` dicts for `.pawly/receipts.jsonl`.

## Run All Specs in 10 Seconds

```bash
pip install -U pawly
pawly register ./examples/specs
pawly doctor
pawly route "find wireless headphones under 350 USD and place an order"
pawly achieve "find wireless headphones under 350 USD and place an order"
```

3 free Cloud AWM calls are included out of the box → `pawly login` unlocks **50 free Starter calls** (no card required) → `pawly billing` binds a card (+**$5 free credit**) for unlimited pay-as-you-go & paid skills.
