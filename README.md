# Pawly (`open_pawly`)

<p align="center">
  <img src="docs/assets/icon.png" alt="Pawly" width="96">
</p>

<p align="center">
  <strong>Universal BYOM Decision &amp; Skill/Knowledge Takeover Runner for AI Agents — sub-second tool calls, half the per-skill cost, zero dependencies, zero source upload.</strong>
</p>

<p align="center">
  <a href="https://developer.aploy.ai/pawly/awm"><strong>Live Demo (Pawly AWM)</strong></a> ·
  <a href="https://pypi.org/project/pawly/">PyPI</a> ·
  <a href="examples/byom_quickstart.py">Offline Quickstart</a> ·
  <a href="examples/pawly.yaml">YAML Config</a> ·
  <a href="examples/specs/">Skill Specs</a>
</p>

---

## Architecture: Pawly Takes Over ALL Skills & Knowledge Bases

Pawly is **not** a chatbot and **not** tool #31 appended to your Agent Runtime's toolbox.
**Pawly takes over all of your scattered business skills and knowledge bases**, leaving your Agent Runtime focused purely on user conversation:

```text
Before Pawly:
  User <-> Your Agent Runtime (directly holding 30 raw skills + KB tools -> slow, expensive, fragile)

After Pawly Takeover:
  User <-> Your Agent Runtime (0 raw business skills; delegates via ONLY `pawly_run` + `pawly_approve`)
                  ↕  3-state handoff: `completed` | `needs_input` | `needs_approval`
           pawly.runner (takes over ALL skills + knowledge + your BYOM model pool)
                  · Zero-Token Instant Chaining (0ms / $0 deterministic read prefetching)
                  · Cache-Locked Autopilot (94.5% KV cache hit, 0 busts across model tiers)
                  · Exact-Math & Write Approval Guards
```

### Verified Benchmark Impact (Official τ³-bench · All 375 Real Enterprise Tasks)

*Same deterministic seeds, user simulator, and judge; pure tool-call latency strictly excludes user-chat turns (0.0s conservation error).*

| Setup (Your Own Models + Pawly) | 375-Task Success | Pure Latency / Skill | Cost / Skill | Total 375-Task Cost |
|---|---:|---:|---:|---:|
| Bare Light Model (Luna) | 58.1% | 1.76s | `$0.00060` | `$3.64` |
| Bare Standard Model (Terra) | 66.7% | 1.76s | `$0.00224` | `$15.67` |
| Bare Flagship Model (Sol High) | 70.9% | 2.53s | `$0.00525` | `$39.50` |
| **`Pawly Turbo` (`mode="turbo"`, single light model)** | **69.9%** (+11.7% same-model) | 2.00s | **`$0.00046`** | **`$4.76`** (beats Bare Standard at 3.3× lower cost) |
| **`Pawly Pro` (`mode="pro"`, light + standard BYOM)** | **71.2%** | **1.56s** | **`$0.00123`** | **`$11.18`** (beats Bare Flagship at 3.5× lower cost) |
| **`Pawly Autopilot` (`mode="autopilot"`, BYOM pool)** | **76.3%** (+5.3% vs Bare Sol) | **1.71s** (**0.74s** Telecom · **0.83s** Retail) | **`$0.00242`** (-54%) | **`$21.72`** (-45% vs Bare Sol) |

---

## Install (Zero Dependencies)

```bash
pip install -U pawly
```

---

## Complete 3-Step Usage

### Step 1: Configure Your BYOM Model Pool (Vendor-Agnostic)

How does Pawly know what each vendor's model can do? **3-Layer Hybrid Model Intelligence**:
1. **Built-in Capability & Cache-Pricing Catalog (`pawly models`)** — 30 pre-calibrated profiles across OpenAI, Anthropic Claude, Google Gemini, DeepSeek, and Qwen along a single unified capability scale (**`light` → `standard` → `flagship`**).
2. **Developer Overrides for Private / New Models** — List private models in unified capability order (`light → standard → flagship`), or explicitly declare `pawly.model("vllm/my-32b", tier="standard", base_url="http://localhost:8000/v1", output_per_m=0.8)`.
3. **Local Online Telemetry Self-Calibration** — Automatically tracks real observed latency, error rate, and KV-cache hits in `.pawly/model_telemetry.json` (zero upload).

### Step 2: Register & Validate ALL Skills + Knowledge Base (6 Pawly Skill Rules)

Every skill must pass Pawly's **6-Rule Skill Contract** at registration time (`r.register(...)` or `pawly register --config pawly.yaml`):

| # | Rule | Severity | What Pawly Checks |
|---|---|---|---|
| 1 | `verb_noun_name` | Warning | Descriptive `verb_noun` `snake_case` name (not `helper` / `run`) |
| 2 | `clear_description` | **Error** | Clear 1-sentence description of what it does & returns |
| 3 | `typed_parameters` | **Error** / Warn | Explicit typed parameters / valid JSON Schema (no bare `*args/**kwargs`) |
| 4 | `explicit_write_approval` | **Error** | Sensitive writes (`refund`, `pay`, `delete`, `cancel`, `transfer`...) must explicitly declare `write=True, require_approval=True` (or conscious `require_approval=False`) |
| 5 | `no_hardcoded_secrets` | **Error** | Zero API keys/tokens/passwords leaked in descriptions or schemas |
| 6 | `structured_output_contract` | Warning | Prefer JSON-serializable `dict` outputs with consistent ID keys for 0-LLM instant chaining |

```python
import pawly

@pawly.skill(description="Look up a customer profile and order_ids by email.")
def find_user_by_email(email: str) -> dict: ...

@pawly.skill(description="Fetch line items and total amount for one order_id.")
def get_order_details(order_id: str) -> dict: ...

@pawly.skill(
    description="Issue a refund for a delivered order.",
    write=True,
    require_approval=True,
    approval_reason="Confirm order ID and refund amount with the user.",
)
def issue_refund(order_id: str, amount: float) -> dict: ...

# 1. Initialize pawly.runner with your BYOM models (ordered light -> standard -> flagship)
r = pawly.runner(
    models=["openai/gpt-6-luna", "anthropic/claude-sonnet-4.5", "openai/gpt-6.1-sol"],
    mode="autopilot",
)

# 2. Register & validate ALL skills (Python / ./skills / OpenAPI / MCP / SKILL.md) + Knowledge Base
report = r.register(
    skills=[find_user_by_email, get_order_details, issue_refund, "./skills"],
    knowledge=pawly.knowledge("./policies"),  # Or custom RAG: pawly.knowledge(search=my_rag, read=my_doc)
    strict=True,                              # Blocks startup with SkillContractError if any error rule fails
)
print(report.summary())
# -> Pawly Registration [PASSED]: ...
#    Approval-protected writes: issue_refund
#    Discovered Zero-Token Instant Chains (0ms / $0 LLM):
#      - find_user_by_email --(order_id)--> get_order_details
#      - kb_search --(doc_id)--> kb_read
```

### Step 3: Replace Your Agent Runtime's Raw Skills with `pawly.runner`

#### A. MCP-Based Agent Runtimes (OpenClaw, Claude Code, Cursor, Codex, Dify, Coze)

Remove your scattered business MCPs/skills from the host Runtime (they now live in [`pawly.yaml`](examples/pawly.yaml)), validate once with `pawly register --config ./pawly.yaml`, and mount **only `pawly`**:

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

Paste the 3-line takeover rules from `pawly runtime-prompt --config ./pawly.yaml` into your host Runtime's system prompt. Your host Runtime handles conversation; `pawly.runner` returns 3 clean states (`completed` / `needs_input` / `needs_approval`).

#### B. Code-Based Agent Runtimes (LangGraph, CrewAI, AutoGen, Custom Chat Services)

Replace your Runtime's raw skill list (do **not** append alongside raw skills):

```python
# Before: my_agent = MyAgentRuntime(tools=[skill_1, ..., skill_30, kb_search, kb_read])
# After:  Pawly takes over all 30 skills + knowledge base
my_agent = MyAgentRuntime(
    system_prompt=my_persona + "\n" + r.runtime_prompt(),
    tools=r.takeover_callables(),  # ONLY [pawly_run, pawly_approve]
)
```

For headless workflows / backend APIs with no chat layer, call `r.run(task, session_id=...)` and `r.approve(approval_id)` directly. Run the zero-key offline demo right away: [`examples/byom_quickstart.py`](examples/byom_quickstart.py).

---

## CLI Reference

| Command | Description |
| --- | --- |
| `pawly models [--config pawly.yaml]` | Inspect Pawly's 30-model built-in capability catalog (`light` → `standard` → `flagship`) or resolved profiles |
| `pawly register --config pawly.yaml` | Validate & register all skills + knowledge against the 6 Pawly Skill Rules & preview 0-LLM chains |
| `pawly mcp --config pawly.yaml` | Start `pawly.runner` MCP server (replaces raw skills with `pawly_run` & `pawly_approve`) |
| `pawly runtime-prompt --config pawly.yaml` | Print the 3-line takeover rules for your host Agent Runtime |
| `pawly init --spec all` / `pawly doctor` | Scaffold starter specs & run diagnostics |
| `pawly login` / `pawly billing` / `pawly achieve` | Optional Pawly Cloud managed memory, hosted approvals & team registry |

---

## License

Apache-2.0 · [Live Demo](https://developer.aploy.ai/pawly/awm)
