# Open Pawly vs. Pawly Cloud

| Layer | Where It Runs | What It Does |
| --- | --- | --- |
| **Open Pawly (`pip install pawly`)** | Your machine (Apache-2.0) | Skill registration (Python, MCP, OpenAPI, `SKILL.md`, Pawprint), local handler execution, approval gates, `.pawly/receipts.jsonl` audit trail, and framework adapters |
| **Pawly Cloud** | Hosted (`developer.aploy.ai`) | Millisecond multi-step skill routing (Pawly AWM), per-user persistent memory, SkillShield IP protection, and pay-as-you-go billing |

## Privacy Boundary

- **Stays 100% local**: handler source code, private prompts, API keys, database credentials, and local execution receipts.
- **Sent to Pawly**: lightweight skill metadata (name, description, typed parameter schema, read/write flag) plus the user goal.

## Pricing

- **\$0 / month** subscription
- **Free Starter** included via `pawly login` (no card required)
- **Pay-as-you-go**: bind a card via `pawly billing` for **+\$5 free credit**, then **\$1 / 1,000 calls** (optional custom monthly spend cap)

Try the live action map: **[https://developer.aploy.ai/pawly/awm](https://developer.aploy.ai/pawly/awm)**
