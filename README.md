<div align="center">

<img src="https://raw.githubusercontent.com/dustin-aploy/pawly/main/docs/assets/icon.png" alt="Pawly" width="84" />

<h1>Pawly</h1>

<p>
  <strong>Agent System 1 — powered by its core ~20ms Action World Model (AWM).</strong><br />
  Official Python SDK, CLI &amp; MCP client. Register local skills &amp; knowledge bases in 3 lines — make lightweight models beat bare <code>gpt-6.1-sol</code> at <strong>8× lower LLM cost</strong> and <strong>2.7× faster latency</strong>, with <strong>0-byte prompt invasion</strong> and <strong>zero source upload</strong>.
</p>

<p>
  <a href="https://pypi.org/project/pawly/"><img src="https://img.shields.io/pypi/v/pawly?color=a3e635&labelColor=0f172a&style=flat-square" alt="PyPI version" /></a>
  <a href="https://pypi.org/project/pawly/"><img src="https://img.shields.io/pypi/pyversions/pawly?color=38bdf8&labelColor=0f172a&style=flat-square" alt="Python versions" /></a>
  <a href="https://github.com/dustin-aploy/pawly/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-818cf8?labelColor=0f172a&style=flat-square" alt="Apache-2.0" /></a>
  <a href="https://github.com/sierra-research/tau2-bench/pull/902"><img src="https://img.shields.io/badge/%CF%84%C2%B3--bench-World%20%231%20(88.4%25)-a3e635?labelColor=0f172a&style=flat-square" alt="tau3-bench World #1" /></a>
  <a href="https://pypi.org/project/pawly/"><img src="https://img.shields.io/badge/dependencies-0-34d399?labelColor=0f172a&style=flat-square" alt="Zero dependencies" /></a>
  <a href="https://developer.aploy.ai/awm"><img src="https://img.shields.io/badge/Live%20AWM%20Demo-developer.aploy.ai-38bdf8?labelColor=0f172a&style=flat-square" alt="Live AWM Demo" /></a>
</p>

<p>
  <a href="#quickstart">Quickstart</a> &nbsp;·&nbsp;
  <a href="#benchmarks">Benchmarks</a> &nbsp;·&nbsp;
  <a href="#why-pawly">Why Pawly</a> &nbsp;·&nbsp;
  <a href="#how-it-works">How It Works</a> &nbsp;·&nbsp;
  <a href="#integrations">Integrations</a> &nbsp;·&nbsp;
  <a href="#pawly-cloud">Pawly Cloud</a> &nbsp;·&nbsp;
  <a href="#cli-reference">CLI</a>
</p>

<br />

<img src="https://raw.githubusercontent.com/dustin-aploy/pawly/main/docs/assets/pawly_github_hero.png?v=5" alt="Pawly — Agent System 1 powered by Core AWM" width="100%" />

</div>

---

## Quickstart

Zero external dependencies · Pure Python 3.10+ · **Zero YAML required** · **Cloud Brain, Local Hands** (your handler code and credentials never leave your machine).

### Recommended Path — Add Agent System 1 to Your Python Agent (3 Steps)

#### 1. Install & Sign In

```bash
pip install -U pawly && pawly login
```

*(500 free Task Runs/month, no credit card required.)*

#### 2. Register Your Skills & Policies (Unified Across All Formats)

Whether your tools are Python functions (`@pawly.skill`), a local folder, OpenAPI JSON, MCP JSON, or `SKILL.md`, register them once through **`pawly.register(...)`** — all formats share the exact same runtime interface:

```python
import pawly

@pawly.skill(description="Search local catalog products by query and max price.")
def search_products(query: str, max_price: float = 350.0) -> dict:
    return {"results": [{"sku": "WH-1000XM5", "price": 298.0}]}

@pawly.skill(
    description="Place a checkout order for a SKU (pauses for explicit user approval).",
    write=True,
    require_approval=True,
    approval_reason="Confirm SKU, quantity, and total amount with the user.",
)
def place_order(sku: str, quantity: int = 1) -> dict:
    return {"status": "order_submitted", "sku": sku, "quantity": quantity}

# Unified registration (zero YAML) — mix Python functions, directories, OpenAPI, MCP, SKILL.md & policies:
app = pawly.register(
    skills=[search_products, place_order],   # Or pass "./skills", "./orders_openapi.json", etc.
    knowledge="./policies",                  # Optional: mount local policy/SOP docs
)
```

#### 3. Plug Into Your Existing Agent & Run

Swap 30+ raw tools for Pawly's **2 takeover tools** (`pawly_run`, `pawly_approve`). Your System Prompt stays **100% untouched (0-byte invasion)** — and you can even downgrade your System-2 LLM to a lightweight model for **8× lower cost**:

```python
from langgraph.prebuilt import create_react_agent  # Also works with OpenAI Agents SDK, CrewAI, etc.

# ❌ Before: 30+ raw tools stuffed into an expensive model (slow & costly)
# agent = create_react_agent("openai:gpt-6.1-sol", tools=[search_products, place_order, ...], prompt=YOUR_PROMPT)

# ✅ After: expose only Pawly's 2 takeover tools — keep your prompt untouched
agent = create_react_agent(
    model="openai:gpt-6-luna",               # Lightweight System-2 LLM + Pawly (System 1) beats bare Sol
    tools=app.takeover_callables(),          # Only [pawly_run, pawly_approve] exposed
    prompt=YOUR_SYSTEM_PROMPT,               # 0 bytes added to your system prompt
)

# Run your Agent normally:
res = agent.invoke({
    "messages": [("user", "Find wireless headphones under $350 and place an order")]
})
print(res["messages"][-1].content)
```

**What happens at runtime:**
1. Your **Agent (System 2)** receives the user message and calls `pawly_run(task="...")`.
2. **Pawly (Agent System 1 · Core AWM)** plans in `~20 ms`, executes `search_products` locally (and searches `./policies` if needed), then pauses before `place_order` and returns `status="needs_approval"`.
3. Your Agent asks the user to confirm (*"Found WH-1000XM5 for $298 — place the order?"*), then calls `pawly_approve(approval_id, approved=True)` to execute locally and log a signed receipt.

---

### Other Agent Hosts & Patterns

<details>
<summary><strong>A. Raw OpenAI / Anthropic / DeepSeek / vLLM Loop (No Framework)</strong></summary>

```python
import json, pawly
from openai import OpenAI

app = pawly.register(skills=[search_products, place_order], knowledge="./policies")
client = OpenAI()

resp = client.chat.completions.create(
    model="gpt-6-luna",
    messages=[{"role": "user", "content": "Find headphones under $350 and place an order"}],
    tools=app.openai_tools(),  # Or app.anthropic_tools() for Claude
)
for tc in resp.choices[0].message.tool_calls or []:
    out = app.call_takeover_tool(tc.function.name, json.loads(tc.function.arguments))
    # Append tool result to messages; on status == "needs_approval", ask user & call pawly_approve
```

</details>

<details>
<summary><strong>B. Cursor, Claude Code, Codex, OpenClaw &amp; Dify (MCP · Zero Python, Zero YAML)</strong></summary>

Register your local tools/docs once (or skip step 2 to use Pawly's 1-Click Cloud Platform Skills directly):

```bash
pip install -U pawly && pawly login
pawly register ./skills --knowledge ./policies   # Optional: register your local tools & docs
```

Mount **`pawly`** in your MCP host config — **no YAML or `--config` flag needed**:

```json
{
  "mcpServers": {
    "pawly": {
      "command": "pawly",
      "args": ["mcp"]
    }
  }
}
```

</details>

<details>
<summary><strong>C. Guard Existing Tool Functions Without Changing Tool Names (1-Line Wrapper)</strong></summary>

```python
# Keep your existing tool names intact while enforcing Pawly routing & write approval gates:
guarded_tools = pawly.wrap_agent_tools([search_products, place_order]).as_callables()
```

</details>

<details>
<summary><strong>D. Standalone Test / CLI (Without Starting a Host Agent)</strong></summary>

```python
# Unified run/approve API across Python functions, OpenAPI HTTP, knowledge docs & bound handlers:
out = app.run("Find wireless headphones under 350 USD and place an order", user_id="usr_alice")
if out.needs_approval:
    out = app.approve(out.approval.id, approved=True, arguments={"sku": "WH-1000XM5", "quantity": 1})
```

```bash
# Or test directly from your terminal (run `pawly init` first if you want starter sample files):
pawly achieve "Find wireless headphones under 350 USD and place an order"
```

</details>

---

## Benchmarks

Evaluated on the full **τ³-bench** benchmark (**1,500 episodes** across 4 enterprise domains, official 4-trial protocol, **0-byte system-prompt invasion**, official model API tariffs · [Leaderboard PR #902](https://github.com/sierra-research/tau2-bench/pull/902)):

<p align="center">
  <img src="https://raw.githubusercontent.com/dustin-aploy/pawly/main/docs/assets/pawly_github_benchmarks.png?v=5" alt="Pawly Agent System 1 tau3-bench World #1 Pareto Frontier and All-4 Domain Breakdown" width="100%" />
</p>

| System | Airline | Retail | Telecom | **Core-3 Avg** | Banking KB *(700 docs)* | **All-4 Avg** | Core-3 LLM Cost *(per 1k solved)* | Core-3 Step Latency *(incl. LLM)* |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| Bare `gpt-6-luna` | 78.0% | 78.1% | 61.4% | 72.5% | 20.6% | 59.5% | `$5.6` | 1.57s |
| Bare `gpt-6.1-terra` | 82.0% | 74.6% | 84.2% | 80.3% | 28.9% | 67.4% | `$18.9` | 1.98s |
| Bare `gpt-6.1-sol` *(flagship)* | 78.0% | 71.1% | 93.9% | 81.0% | 40.2% | 70.8% | `$47.1` | 2.75s |
| **★ `gpt-6-luna + Pawly`** *(single model)* | 78.0% | 78.9% | 91.2% | **82.7%** *(+10.2pp)* | 29.9% | **69.5%** *(+10.0pp)* | **`$5.9` (`8×` cheaper)** | **`1.02s` (`2.7×` faster)** |
| **◆ `BYOM Pool + Pawly Router`** *(4-trial)* | **85.5% #1** | **81.4%** | **98.5% #1** | **88.4% #1** | **52.3%** | **79.4% #1** | **`$22.6` (`-52%` cost)** | **1.43s (`1.9×` faster)** |

<sub><strong>Methodology:</strong> <code>Core-3 LLM Cost (per 1k solved)</code> = total Agent-only LLM spend ÷ solved tasks × 1,000 under official cache-aware API tariffs (excludes user simulator &amp; judge). Raw Core-3 spend is <code>$1.11</code>–<code>$10.68</code> per 1-trial run (278 tasks) and <code>$22.39</code> across 4 trials for <code>BYOM Pool + Pawly Router</code> (1,112 eps, 991 solved → <code>$22.6</code>/1k solved). <code>Core-3 Step Latency</code> measures end-to-end tool-step time incl. System-2 LLM inference and 0ms Pawly-offloaded steps (same-window balanced Pawly <code>1.02s</code>, <code>2.7×</code> faster vs bare Sol <code>2.75s</code>; 4-trial SOTA router <code>1.43s</code>, <code>1.9×</code> faster).</sub>

- **World #1 across All 4 Domains (`79.4%`) and Core-3 Ops (`88.4%`)** — `+7.4pp` Core-3 and `+8.6pp` All-4 over bare `gpt-6.1-sol` at `26%–52%` lower LLM inference cost, and `+7.8pp` above prior #1 `GPT-5.2`.
- **Lightweight beats flagship**: single-model `gpt-6-luna + Pawly` (`82.7%`) surpasses bare `gpt-6.1-sol` (`81.0%`) at **`8×` lower LLM cost** and **`2.7×` faster** end-to-end step latency (incl. LLM inference).
- **Fast, zero-bloat Agent System 1**: Pawly's core **AWM (Action World Model)** plans &amp; routes in **`~20 ms`** (end-to-end step latency above includes System-2 LLM inference + tool execution) using schema-only sync — zero source code or credentials ever leave your machine.

---

## Why Pawly

Every production AI agent hits the same four walls. Your LLM is **System 2** (reasoning); **Pawly is Agent System 1**, powered by its core **AWM (Action World Model)**, solving all four without touching your prompts:

| Production Pain Point | Raw Agent Loop | With Pawly (Agent System 1) |
| :--- | :--- | :--- |
| **Context bloat** | 30+ raw tools & long SOPs stuffed into every turn | Host agent holds only **2 tools** (`pawly_run`, `pawly_approve`) — **0-byte prompt invasion** |
| **Slow multi-step latency** | `find_user` → wait for LLM → `get_order` → wait for LLM (`2.75s`/step) | **Core AWM (`~20 ms`)** executes routine multi-step paths directly — **`2.7×` faster** (`1.02s`/step) |
| **High LLM bill** | Overpay `gpt-6.1-sol` on simple lookups & routine steps | **Smart BYOM Routing** matches each step to the optimal model tier — cutting LLM cost by **`52%–8×`** |
| **Risky writes & compliance** | Silent duplicate refunds, unguarded mutations & zero audit trail | Explicit human approval handoffs (`handoff_required`) & signed local JSONL receipts |

---

## How It Works

<p align="center">
  <img src="https://raw.githubusercontent.com/dustin-aploy/pawly/main/docs/assets/pawly_github_architecture.png?v=5" alt="Pawly Agent System 1 Core AWM Architecture and End-to-End Latency Comparison (incl. LLM)" width="100%" />
</p>

1. **Register locally (zero source upload)**: Point `pawly` at your `@pawly.skill` functions, OpenAPI/MCP/Pawprint specs, `SKILL.md` files, and local knowledge folders (`pawly.knowledge("./policies")`). Only lightweight schemas are synced.
2. **Connect in one command**: Run `pawly login` (or set `PAWLY_API_KEY`) to connect your thin SDK / MCP server to **Pawly Cloud**.
3. **Execute in ~20 ms with local control**: Pawly's core **AWM** orchestrates `~20 ms` planning, fast multi-step paths, BYOM model routing, and adaptive user habits — while your local process executes handlers, pauses sensitive writes for explicit approval, and writes local `.pawly/receipts.jsonl` audit logs.

---

## Integrations

| Layer | Supported Out of the Box |
| :--- | :--- |
| **BYOM Models** | OpenAI · Anthropic Claude · Google Gemini · DeepSeek · Qwen · OpenRouter · Ollama · vLLM · any OpenAI/Anthropic-compatible endpoint |
| **Agent Runtimes & MCP Hosts** | LangGraph · OpenAI Agents SDK · CrewAI · Claude Code · Cursor · Codex · OpenClaw · Dify · Custom Python loops |
| **Skill & Knowledge Registration** | `@pawly.skill` Python · OpenAPI 3.1 JSON · MCP JSON · `SKILL.md` · Pawprint YAML · Local `.md/.txt/.json/.csv` folders · External RAG connectors |

---

## Pawly Cloud

This repository (`pawly`) is the **official Apache-2.0 client SDK, CLI & MCP bridge** — auditable on your machine so you can verify zero source-code upload and local credential isolation. Connect to **Pawly Cloud** (`pawly login`) to unlock the full **Agent System 1** runtime powered by core **AWM**:

| Layer | **Pawly Client SDK (`pawly`)** *(Apache-2.0)* | **Pawly Cloud** *(Agent System 1)* |
| :--- | :---: | :---: |
| **Core AWM Engine** | Local `@pawly.skill`, OpenAPI, MCP, `SKILL.md`, Pawprint & `pawly.knowledge(...)` manifests + schema validation | **Core Hosted AWM** (`~20 ms`) across 661+ verified actions & your synced schemas |
| **Latency & Cost Optimization** | Local handler execution, human approval pauses (`handoff_required`) & 2-tool MCP bridge | **~20 ms Fast Action Paths & Smart BYOM Routing** (`2.7×` faster, up to `8×` lower LLM cost, τ³-bench World #1) |
| **Platform Skills & Auth** | Register your own custom tools & credentials locally | **1-Click Anti-Ban Platform Skills** (X, Google Calendar, Telegram) with encrypted Vault & OAuth App Pool sharding |
| **User Personalization** | Pass `user_id` & manage memories via SDK/CLI | **Cross-Session Adaptive User-Habit Engine** that learns user habits from real feedback & respects explicit vetoes |
| **IP & Observability** | Local `.pawly/receipts.jsonl` audit logs | **Pawly SkillShield** isolated execution + centralized console at [developer.aploy.ai](https://developer.aploy.ai/pawly) |

---

## CLI Reference

| Command | What it does |
| :--- | :--- |
| `pawly login` / `pawly whoami` | Connect your workspace to **Pawly Cloud** via 1-click browser auth (zero source upload) |
| `pawly register ./skills --knowledge ./policies` | Validate &amp; register local skills (`.py`, OpenAPI, MCP, `SKILL.md`, Pawprint) and policy docs — zero YAML required |
| `pawly mcp` | Launch the MCP JSON-RPC 2.0 stdio bridge (`pawly_run` &amp; `pawly_approve`) for Cursor / Claude Code |
| `pawly list` / `pawly doctor` | Inspect registered skills &amp; knowledge manifests and check schema &amp; auth health |
| `pawly route "<goal>"` | Dry-run multi-step planning via Pawly's core AWM without side effects |
| `pawly achieve "<goal>"` / `pawly resume <run_id>` | Standalone CLI test: run safe local reads, pause sensitive writes for confirmation, and resume on approval |
| `pawly exec <skill>` | Invoke a single locally registered Python skill under local approval boundaries |
| `pawly memory` / `pawly receipts` | Manage per-user memories in Pawly Cloud or inspect local JSONL audit receipts |
| `pawly init` | *(Optional)* Generate starter sample skills, docs &amp; an optional declarative `pawly.yaml` for team CI |

---

## Community & Contributing

Contributions, new skill/knowledge adapters, MCP host examples, and bug reports are warmly welcome!

- **Try the Live AWM Explorer**: [developer.aploy.ai/awm](https://developer.aploy.ai/awm)
- **Explore Examples**: [`examples/quickstart_cloud.py`](https://github.com/dustin-aploy/pawly/blob/main/examples/quickstart_cloud.py) · [`examples/agent_integration.py`](https://github.com/dustin-aploy/pawly/blob/main/examples/agent_integration.py) · [`examples/pawly.yaml`](https://github.com/dustin-aploy/pawly/blob/main/examples/pawly.yaml) · [`examples/specs/`](https://github.com/dustin-aploy/pawly/tree/main/examples/specs)
- **Found Pawly useful?** Give the repo a **⭐ Star** — it helps more agent builders discover Pawly!

<div align="center">
  <a href="https://star-history.com/#dustin-aploy/pawly&Date">
    <img src="https://api.star-history.com/svg?repos=dustin-aploy/pawly&type=Date" alt="Star History Chart" width="600" />
  </a>
</div>

---

<div align="center">
  <sub>Apache-2.0 License · Built by <a href="https://developer.aploy.ai/pawly">Aploy (Neuma AI)</a></sub>
</div>
