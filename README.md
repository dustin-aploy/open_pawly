# Pawly (`open_pawly`)

<p align="center">
  <img src="docs/assets/icon.png" alt="Pawly" width="96">
</p>

<p align="center">
  <strong>Lightweight Cloud SDK to connect your local skills and existing AI agents to Pawly Cloud — zero dependencies, zero source upload.</strong>
</p>

<p align="center">
  <a href="https://developer.aploy.ai/pawly/awm"><strong>Live Demo (Pawly AWM)</strong></a> ·
  <a href="https://pypi.org/project/pawly/">PyPI</a> ·
  <a href="https://developer.aploy.ai/pricing/agent">Pricing ($0/mo)</a> ·
  <a href="examples/specs/">Skill Spec Examples</a>
</p>

---

## What Pawly Gives Your Agent

**Pawly Cloud** is a model-agnostic Action World Model (AWM) runtime. This open-source SDK (`open_pawly`) is a thin, zero-dependency Python client that connects your local skills and existing agents to **Pawly Cloud** (`https://api.aploy.ai`):

- **Higher task accuracy, zero retraining** — Routes goals to the exact right skills, prefetches read dependencies, and blocks premature transfers or duplicate writes.
- **Lower latency & lower cost per completed goal (CPSG)** — Stops stuffing bloated tool catalogs into every LLM prompt; supports KV-cache-friendly routing and deterministic local execution.
- **Built-in approval gates & user-aware memory** — Sensitive writes pause automatically for user confirmation; per-user preferences persist across sessions via Pawly Cloud.
- **Zero source upload** — Only lightweight skill schemas leave your machine. Your code, private data, and secrets always stay local.

Try the interactive live demo: **[https://developer.aploy.ai/pawly/awm](https://developer.aploy.ai/pawly/awm)**

---

## 30-Second Quickstart (Cloud Pawly)

```bash
pip install -U pawly

# 1. Connect to Pawly Cloud (Free Starter — no card required)
pawly login

# 2. Scaffold starter skills & validate them against the 5 skill rules
pawly init --spec all && pawly doctor

# 3. Route via Pawly Cloud & execute safe reads locally (sensitive writes pause for approval)
pawly achieve "find wireless headphones under 350 USD and place an order"
pawly resume <run_id> --approve --args '{"sku": "WH-1000XM5", "quantity": 1}'
```

Optional pay-as-you-go billing when you scale:

```bash
pawly billing   # $0/mo subscription · $1 / 1,000 calls · optional custom spend cap
```

---

## 1. Connect Your Skills to Pawly Cloud

Point Pawly at any folder containing your skills:

```bash
pawly register ./skills
pawly doctor
```

Supported formats (schema-only upload, handlers run locally):

| Format | Example | Best For |
| --- | --- | --- |
| **Python `@pawly.skill`** | [`examples/specs/python_decorator/`](examples/specs/python_decorator/) | Local Python functions & business logic |
| **MCP JSON** | [`examples/specs/mcp_json/`](examples/specs/mcp_json/) | Existing MCP servers & tool catalogs |
| **OpenAPI 3.1** | [`examples/specs/openapi_http/`](examples/specs/openapi_http/) | Existing REST APIs & microservices |
| **`SKILL.md`** | [`examples/specs/skill_md/`](examples/specs/skill_md/) | Markdown agent skills & SOPs |

### 5 Rules for Skills That Route Cleanly

1. **Clear `verb_noun` name** — e.g. `search_products`, `issue_refund` (avoid generic `run` or `helper`).
2. **One specific description** — state what it does, when to use it, and what it returns.
3. **Typed parameters & JSON-serializable `dict` return** — add type annotations and defaults.
4. **Gate risky writes** — set `operation="write", requires_handoff=True` on payments, refunds, deletes, or external sends.
5. **Never hardcode secrets** — read API keys from environment variables only.

---

## 2. Drop Pawly Into Your Existing Agent (3 Lines)

### Option A: Wrap Any Existing Agent's Tools (OpenAI / LangGraph / CrewAI / Claude / OpenClaw)

Keep your existing LLM loop — just wrap your tools with **Pawly Cloud**:

```python
import pawly

# 1-line drop-in wrapper backed by Pawly Cloud
toolbox = pawly.wrap_agent_tools(
    [search_products, place_order],   # also: wrap_openai_tools / wrap_langgraph_tools / wrap_crewai_tools / wrap_claude_skills / wrap_openclaw_tools
    user_id="usr_alice",
)

# Before calling your LLM, narrow to only the top-K skills selected by Pawly Cloud:
routed = toolbox.route_tools("Find wireless headphones under 350 USD")
# Execute locally with automatic approval gates & audit receipts:
out = toolbox.execute("search_products", {"query": "wireless headphones", "max_price": 350})
```

See runnable examples: [`examples/quickstart_cloud.py`](examples/quickstart_cloud.py) and [`examples/agent_integration.py`](examples/agent_integration.py).

### Option B: Direct Goal Execution + User-Aware Memory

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
app.remember("usr_alice", "preferred_brand", "Sony")

res = app.achieve("Find wireless headphones under 350 USD and order one", user_id="usr_alice")
if res.status == "handoff_required":
    final = app.resume(res.run_id, approved=True, arguments={"sku": "WH-1000XM5"})
```

### Option C: Let Your AI Coding Agent Wire It

```bash
pawly agent-prompt
```

Paste the prompt into Cursor / Claude Code / Codex to register and validate your repo's skills automatically.

---

## CLI Reference

| Command | Description |
| --- | --- |
| `pawly login` / `pawly whoami` | Authenticate with Pawly Cloud |
| `pawly billing` | Manage pay-as-you-go billing & optional custom spend cap |
| `pawly init --spec all` | Scaffold starter skills |
| `pawly register ./skills` | Register local skill schemas (zero source upload) |
| `pawly doctor` | Validate skills against the 5 rules & check Cloud auth |
| `pawly route "<goal>"` | Dry-run Cloud routing plan without executing side effects |
| `pawly achieve "<goal>"` | Plan via Cloud, execute safe reads locally, pause risky writes |
| `pawly resume <run_id> --approve` | Execute paused write step after approval |
| `pawly memory set --user-id <id> --key <k> --value <v>` | Save per-user persistent preference in Pawly Cloud |
| `pawly receipts` | Inspect local `.pawly/receipts.jsonl` audit receipts |

---

## Links & License

- **Live Demo (Pawly AWM)**: [https://developer.aploy.ai/pawly/awm](https://developer.aploy.ai/pawly/awm)
- **Pricing**: [https://developer.aploy.ai/pricing/agent](https://developer.aploy.ai/pricing/agent)
- **License**: Apache-2.0
