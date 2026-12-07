# Open Pawly and Pawly Cloud (Cloud Brain, Local Hands)

**Open Pawly** (`pip install pawly`) is the open-source CLI, multi-spec Skill Registry, and Python execution client. It runs handler code, holds local credentials, enforces sensitive-write handoff approvals, and writes `.pawly/receipts.jsonl` **100% on your machine** (zero source upload).

**Pawly Cloud** (`https://developer.aploy.ai`) is the hosted **Action World Model (AWM)** brain and production governance platform. Open Pawly sends only lightweight skill schemas (name, description, typed parameters, risk tag) to Pawly Cloud AWM for semantic multi-step planning across your local skills and 661+ verified world-model actions.

## 3-Stage Progression

1. **Open Pawly CLI / SDK (`pip install pawly`)** — 3 free unauthenticated Cloud AWM calls out of the box, unlimited local `pawly doctor` / `pawly exec` execution, multi-spec registry (`@pawly.skill`, MCP JSON, OpenAPI 3.1, `SKILL.md`, Pawprint YAML), and local JSONL receipts.
2. **Cloud Starter (`pawly login`, $0 · no card required)** — 50 free Cloud AWM routing calls/month, 1-click project API key, Cloud sessions, Hosted Auth, and Credential Vault basics.
3. **Production Pay-as-you-go / Cloud Plus ($29/mo) / Cloud Pro ($99/mo)** — run `pawly billing` to bind a payment method via Stripe (**+$5 free credit**) to unlock unlimited pay-as-you-go, paid/SkillShield-protected skills, multi-account OAuth, full user context & memory, and adaptive outcome/cost optimization.

Credential-Verified is an optional trust verification layer on top of Cloud Plus or Cloud Pro.

Start with the [Open Pawly Quickstart](../README.md#quickstart) or explore live routing on [Pawly AWM](https://developer.aploy.ai/skills).
