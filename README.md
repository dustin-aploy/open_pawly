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

<img src="https://raw.githubusercontent.com/dustin-aploy/pawly/main/docs/assets/pawly_github_hero.png?v=4" alt="Pawly — Agent System 1 powered by Core AWM" width="100%" />

</div>

---

## Quickstart

Zero external dependencies · Pure Python 3.10+ · **Cloud Brain, Local Hands** (your handler code and credentials never leave your machine).

```bash
pip install -U pawly
pawly login
```

### 1. Python SDK — Register Skills & Knowledge Bases in 3 Steps

```python
import pawly

@pawly.skill(domain="Commerce", description="Search local catalog products by query and max price.")
def search_products(query: str, max_price: float = 350.0) -> dict: ...

@pawly.skill(
    domain="Commerce",
    description="Place a checkout order for a SKU (pauses for explicit user approval).",
    write=True,
    require_approval=True,
    approval_reason="Confirm SKU, quantity, and total amount with the user.",
)
def place_order(sku: str, quantity: int = 1) -> dict: ...

# Register local skills & knowledge docs (schema-only sync — code & secrets stay local)
app = pawly.connect(
    skills=[search_products, place_order],
    knowledge=pawly.knowledge("./policies", name="store_policies"),
)

# Pawly Cloud plans & routes -> safe local reads execute -> sensitive writes pause for approval
res = app.achieve("Find wireless headphones under 350 USD and place an order", user_id="usr_alice")
if res.status == "handoff_required":
    final = app.resume(res.run_id, approved=True, arguments={"sku": "WH-1000XM5", "quantity": 1})
```

<details>
<summary><strong>Drop into LangGraph, OpenAI Agents SDK, CrewAI, or custom Python loops (2 lines)</strong></summary>

```python
# Pattern A: Expose ONLY 2 takeover tools (`pawly_run`, `pawly_approve`) — 0-byte prompt bloat
tools = app.takeover_callables()

# Pattern B: Guard existing Python tool functions directly with Pawly Cloud routing & write approval
toolbox = pawly.wrap_agent_tools([search_products, place_order])
guarded_tools = toolbox.as_callables()
```

</details>

### 2. CLI & MCP Takeover — Cursor, Claude Code, Codex, OpenClaw & Dify

Scaffold `pawly.yaml`, starter `skills/` (`@pawly.skill`, OpenAPI, MCP JSON, `SKILL.md`, Pawprint), and sample `policies/` docs, then validate &amp; register locally in 5 seconds:

```bash
pawly init
pawly register --config pawly.yaml
pawly doctor
```

Mount **only `pawly`** in your MCP host config instead of exposing 30 raw tools to your agent:

```json
{
  "mcpServers": {
    "pawly": {
      "command": "pawly",
      "args": ["mcp", "--config", "./pawly.yaml"]
    }
  }
}
```

---

## Benchmarks

Evaluated on the full **τ³-bench** benchmark (**1,500 episodes** across 4 enterprise domains, official 4-trial protocol, **0-byte system-prompt invasion**, official model API tariffs · [Leaderboard PR #902](https://github.com/sierra-research/tau2-bench/pull/902)):

<p align="center">
  <img src="https://raw.githubusercontent.com/dustin-aploy/pawly/main/docs/assets/pawly_github_benchmarks.png?v=4" alt="Pawly Agent System 1 tau3-bench World #1 Pareto Frontier and All-4 Domain Breakdown" width="100%" />
</p>

| System | Airline | Retail | Telecom | **Core-3 Avg** | Banking KB *(700 docs)* | **All-4 Avg** | Core-3 LLM Cost *(per 1k solved)* | Tool Latency |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| Bare `gpt-6-luna` | 53.0% | 75.4% | 89.5% | 72.6% | 20.6% | 59.6% | `$5.7` | 0.91s |
| Bare `gpt-6.1-terra` | 74.0% | 77.2% | 89.5% | 80.2% | 28.9% | 67.4% | `$19.0` | 1.65s |
| Bare `gpt-6.1-sol` *(flagship)* | 72.0% | 78.9% | 92.1% | 81.0% | 40.2% | 70.8% | `$47.1` | 2.75s |
| **★ `gpt-6-luna + Pawly`** *(single model)* | 72.0% | 80.7% | 95.6% | **82.7%** *(+10.1pp)* | 29.9% | **69.6%** *(+10.0pp)* | **`$5.9` (`8×` cheaper)** | **`1.02s` (`2.7×` faster)** |
| **◆ `BYOM Pool + Pawly Router`** *(4-trial)* | **85.5% #1** | **81.4%** | **98.5% #1** | **88.4% #1** | **52.3%** | **79.4% #1** | **`$22.5` (`-52%` cost)** | **1.71s (`1.5×` faster)** |

- **World #1 across All 4 Domains (`79.4%`) and Core-3 Ops (`88.4%`)** — `+7.4pp` Core-3 and `+8.6pp` All-4 over bare `gpt-6.1-sol` at `26%–52%` lower LLM inference cost, and `+7.8pp` above prior #1 `GPT-5.2`.
- **Lightweight beats flagship**: single-model `gpt-6-luna + Pawly` (`82.7%`) surpasses bare `gpt-6.1-sol` (`81.0%`) at **`8×` lower LLM cost** and **`2.7×` faster** tool latency.
- **Fast, zero-bloat Agent System 1**: Pawly's core **AWM (Action World Model)** plans &amp; routes in **`~20 ms`** using schema-only sync — zero source code or credentials ever leave your machine.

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
  <img src="https://raw.githubusercontent.com/dustin-aploy/pawly/main/docs/assets/pawly_github_architecture.png?v=4" alt="Pawly Agent System 1 Core AWM Architecture and Latency Comparison" width="100%" />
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
| `pawly init --spec all` | Scaffold `.pawly/`, `pawly.yaml`, sample policy docs & multi-spec skill templates |
| `pawly register --config pawly.yaml` | Validate and register all local skills & knowledge bases into `.pawly/registry.json` |
| `pawly list` / `pawly doctor` | Inspect registered skills & knowledge manifests and check schema & auth health |
| `pawly login` / `pawly whoami` | Connect your workspace to **Pawly Cloud** via 1-click browser auth (zero source upload) |
| `pawly route "<goal>"` | Dry-run multi-step planning via Pawly Cloud without side effects |
| `pawly achieve "<goal>"` / `pawly resume <run_id>` | Execute safe local reads, pause sensitive writes for confirmation, and resume on approval |
| `pawly exec <skill>` | Invoke a single locally registered Python skill under local approval boundaries |
| `pawly mcp --config pawly.yaml` | Launch the MCP JSON-RPC 2.0 stdio bridge (`pawly_run` & `pawly_approve`) |
| `pawly memory` / `pawly receipts` | Manage per-user memories in Pawly Cloud or inspect local JSONL audit receipts |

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
