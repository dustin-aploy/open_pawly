# Open Pawly Multi-Spec Examples

Open Pawly is the **local open-source runtime & multi-spec adapter** for **Pawly Cloud AWM** (*Cloud Brain, Local Hands*):

- Keep all handler code, private prompts, and production credentials **100% local**.
- Register skills written in **any** of the 5 standard formats below into `.pawly/registry.json`.
- Route natural-language goals with **Pawly Cloud AWM** (`pawly try`) — only lightweight tool schemas are sent (zero source upload).
- Execute local handlers safely under local handoff boundaries and JSONL audit receipts (`pawly run`).

## Included Specs

| Folder | Spec Type | Best For |
| --- | --- | --- |
| `python_decorator/` | `@pawly.skill` Python SDK | Native Python agents, local business logic & DB calls |
| `mcp_json/` | MCP Tool JSON (`inputSchema`) | Model Context Protocol servers & tool manifests |
| `openapi_http/` | OpenAPI 3.1 REST Spec | Existing HTTP microservices & internal APIs |
| `skill_md/` | `SKILL.md` Workflow Spec | Claude Skills & natural-language playbooks |
| `pawprint_yaml/` | Pawprint Boundary YAML | Declarative `allow / smart / review / block` guardrails |

## Try All Specs in 10 Seconds

```bash
pip install pawly
pawly register ./examples/specs
pawly list
pawly try "find wireless headphones under 350 USD and place an order"
pawly run search_products --args '{"query": "headphones", "max_price": 350}'
```

You get **3 free Pawly Cloud AWM trial calls** with zero setup; run `pawly login` anytime to claim your free Pawly Cloud API key in 3 seconds.
