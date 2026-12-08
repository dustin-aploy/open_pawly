# Pawly (`open_pawly`)

<p align="center">
  <img src="docs/assets/icon.png" alt="Pawly" width="96">
</p>

<p align="center">
  <strong>Connect your skills to any AI agent — up to 80% lower LLM cost, built-in approval gates, and zero source upload.</strong>
</p>

<p align="center">
  <a href="https://developer.aploy.ai/pawly/awm"><strong>Live Interactive Demo (Pawly AWM)</strong></a> ·
  <a href="https://pypi.org/project/pawly/">PyPI</a> ·
  <a href="https://developer.aploy.ai/pricing/agent">Pricing ($0/mo)</a> ·
  <a href="examples/specs/">Skill Spec Examples</a>
</p>

---

## Why Developers Use Pawly

Once an AI agent moves past a demo, three problems hit immediately: **LLM tool-calling bills explode**, **agents call the wrong write tool**, and **there is no reliable audit trail**.

Pawly solves all three without forcing you to rewrite your agent:

- **Up to 80% lower LLM cost** — Stop stuffing hundreds of tool schemas into every prompt. Pawly routes each user goal to the exact right local skill(s) in milliseconds.
- **Built-in safety & approval gates** — Sensitive writes (payments, refunds, deletes, external sends) pause automatically for user confirmation and log auditable `.pawly/receipts.jsonl` receipts.
- **Zero source upload** — Your handler code, private prompts, and API keys stay 100% on your machine. Only lightweight skill schemas leave your repo.
- **Works with your existing stack** — Drop into plain Python, OpenAI Agents, LangGraph, CrewAI, Claude Skills, or OpenClaw in minutes.

Try the interactive live action map here: **[https://developer.aploy.ai/pawly/awm](https://developer.aploy.ai/pawly/awm)**

---

## 30-Second Quickstart

```bash
pip install -U pawly

# 1. Create starter skills (Python, MCP, OpenAPI, SKILL.md, Pawprint) and validate them
pawly init --spec all && pawly doctor

# 2. Route & run a goal locally (reads execute automatically; sensitive writes pause for approval)
pawly achieve "find wireless headphones under 350 USD and place an order"

# 3. Approve the paused write step locally
pawly resume <run_id> --approve --args '{"sku": "WH-1000XM5", "quantity": 1}'
```

When you are ready to scale:

```bash
pawly login     # Free Starter (no card required)
pawly billing   # Optional: bind a card for +$5 free credit ($1 / 1,000 calls, custom spend cap)
```

---

## 1. Connect Your Own Skills

Point Pawly at any folder containing your skills:

```bash
pawly register ./skills
pawly doctor
```

### Supported Skill Formats

| Format | Example | Best For |
| --- | --- | --- |
| **Python `@pawly.skill`** | [`examples/specs/python_skill.py`](examples/specs/python_skill.py) | Local Python functions & business logic |
| **MCP JSON** | [`examples/specs/mcp_tools.json`](examples/specs/mcp_tools.json) | Existing MCP servers & tool catalogs |
| **OpenAPI 3.1** | [`examples/specs/openapi_shop.json`](examples/specs/openapi_shop.json) | Existing REST APIs & internal microservices |
| **`SKILL.md`** | [`examples/specs/SKILL.md`](examples/specs/SKILL.md) | Markdown agent skills & SOP workflows |
| **Pawprint YAML** | [`examples/specs/pawprint.yaml`](examples/specs/pawprint.yaml) | Declarative permissions & risk policies |

### 5 Rules for Skills That Route Cleanly

Run `pawly doctor` anytime to verify your skills automatically:

1. **Use a clear `verb_noun` name** — e.g. `search_products`, `issue_refund` (avoid generic names like `run` or `helper`).
2. **Write one specific description** — say what the skill does, when to use it, and what it returns.
3. **Declare typed parameters & return a JSON-serializable `dict`** — add type annotations and sensible defaults.
4. **Mark risky writes for approval** — set `operation="write", requires_handoff=True` on payments, refunds, deletes, or external sends.
5. **Never hardcode secrets** — read API keys from environment variables only; never place tokens in descriptions or schemas.

---

## 2. Use Pawly in Your Existing Agent System

### Option A: Plain Python (5 lines)

```python
import pawly

@pawly.skill(domain="Commerce", description="Search local products by query and max price.")
def search_products(query: str, max_price: float = 350.0) -> dict:
    return {"results": [{"sku": "WH-1000XM5", "price": 298.0}]}

@pawly.skill(
    domain="Commerce",
    description="Submit a checkout order for a SKU (requires user approval).",
    operation="write",
    requires_handoff=True,
)
def place_order(sku: str, quantity: int = 1) -> dict:
    return {"status": "order_submitted", "sku": sku, "quantity": quantity}

app = pawly.connect(skills=[search_products, place_order])
res = app.achieve("Find wireless headphones under 350 USD and order one")

if res.status == "handoff_required":
    final = app.resume(res.run_id, approved=True, arguments={"sku": "WH-1000XM5"})
```

**Optional per-user persistent memory** (remembers preferences across sessions):

```python
app.remember("usr_alice", "preferred_channel", "slack")
res = app.achieve("Send the weekly launch report", user_id="usr_alice")
```

### Option B: Drop Into an Existing Framework (1-line wrapper)

Wrap your existing tool executor instead of replacing your agent loop:

```python
from pawly import (
    Pawly,
    wrap_openai_tools,       # OpenAI Agents SDK
    wrap_langgraph_transitions,  # LangGraph
    wrap_crewai_tasks,       # CrewAI
    wrap_claude_skills,      # Claude Skills
    wrap_openclaw_tools,     # OpenClaw
)

controller = Pawly.from_yaml("examples/specs/pawprint.yaml")
guarded_tools = wrap_openai_tools(your_tools, controller=controller)
```

See runnable integration scripts in [`examples/adapter_integration_basic.py`](examples/adapter_integration_basic.py) and [`examples/basic_usage.py`](examples/basic_usage.py).

### Option C: Let Your AI Coding Agent Wire It (Cursor / Claude Code / Codex)

```bash
pawly agent-prompt
```

Paste the output into your coding agent to register and validate your repo's skills automatically.

---

## Essential CLI Commands

| Command | What It Does |
| --- | --- |
| `pawly init --spec all` | Scaffold starter skills in all 5 formats |
| `pawly register ./skills` | Register local skills (zero source upload) |
| `pawly doctor` | Validate skills against the 5 rules + check auth status |
| `pawly route "<goal>"` | Dry-run routing plan without executing side effects |
| `pawly achieve "<goal>"` | Route goal, run safe reads locally, pause writes for approval |
| `pawly resume <run_id> --approve` | Execute a paused write step after approval |
| `pawly memory set --user-id <id> --key <k> --value <v>` | Save per-user preference for user-aware routing |
| `pawly receipts` | Inspect local `.pawly/receipts.jsonl` audit trail |
| `pawly login` / `pawly billing` | Connect your Pawly account or manage pay-as-you-go billing |

---

## Links & License

- **Live Demo (Pawly AWM)**: [https://developer.aploy.ai/pawly/awm](https://developer.aploy.ai/pawly/awm)
- **Pricing**: [https://developer.aploy.ai/pricing/agent](https://developer.aploy.ai/pricing/agent) (\$0/month subscription, pure pay-as-you-go)
- **SkillShield & Cloud Docs**: [`docs/oss_vs_cloud.md`](docs/oss_vs_cloud.md)
- **License**: Apache-2.0
