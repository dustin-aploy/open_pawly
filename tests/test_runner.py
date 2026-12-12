"""End-to-end tests for `pawly.Runner`, 6-Rule Skill Registration Contract,
3-Layer Model Capability Catalog + Telemetry, 3-State Takeover Loop, and MCP Bridge."""

from __future__ import annotations

import io
import json
from pathlib import Path
import pytest

import pawly
from pawly.cli import main as cli_main
from pawly.models import _to_anthropic_messages, _to_anthropic_tools
from pawly.server import run_mcp_stdio


def test_3layer_model_capabilities_and_telemetry(tmp_path: Path) -> None:
    tele_path = tmp_path / "model_telemetry.json"

    def mock_llm(model: str, messages: list[dict], tools: list[dict], effort: str | None = None) -> dict:
        return {"content": "ok", "tool_calls": [], "usage": {"prompt_tokens": 1000, "completion_tokens": 25, "cached_tokens": 800}}

    r = pawly.runner(
        models=[
            "openai/gpt-6-luna",  # Layer 1: built-in catalog ("light")
            pawly.model("vllm/company-32b", tier="standard", base_url="http://127.0.0.1:8000/v1", output_per_m=0.8),  # Layer 2: user declared
            "vllm/company-72b-custom",  # Layer 2: inferred from unified capability order ("flagship")
        ],
        llm=mock_llm,
        telemetry_path=tele_path,
    )

    profiles = r.model_profiles()
    assert len(profiles) == 3
    assert profiles[0]["tier"] == "light" and profiles[0]["profile_source"] == "builtin_catalog"
    assert profiles[1]["tier"] == "standard" and profiles[1]["profile_source"] == "user_declared"
    assert profiles[1]["pricing_per_1m_usd"]["output"] == 0.8
    assert profiles[2]["tier"] == "flagship" and profiles[2]["profile_source"] == "ladder_inferred"

    # Layer 3: Online telemetry records observed calls & KV cache hits locally
    res = r.run("ping")
    assert res.status == "completed"
    updated = r.model_profiles()
    assert updated[0]["telemetry"]["calls"] == 1
    assert updated[0]["telemetry"]["cache_hit_ratio"] == 0.8
    assert tele_path.exists()

    # Anthropic protocol translation (zero external dependencies)
    sys_p, anth_msgs = _to_anthropic_messages([
        {"role": "system", "content": "Be brief."},
        {"role": "user", "content": "Hi"},
    ])
    assert sys_p == "Be brief." and anth_msgs == [{"role": "user", "content": "Hi"}]
    assert _to_anthropic_tools([{"type": "function", "function": {"name": "a", "description": "b", "parameters": {}}}])[0]["name"] == "a"


def test_skill_registration_6_rules_validation_and_chain_discovery() -> None:
    # Bad skills violating Rules 2, 3, 4, 5
    def helper(**kwargs) -> None:
        pass

    @pawly.skill(description="Delete a customer account permanently from billing database.")
    def delete_customer(customer_id: str) -> dict:
        return {"deleted": customer_id}

    @pawly.skill(description="Fetch data using secret sk-1234567890abcdefghij1234.")
    def fetch_secret_data(item_id: str) -> dict:
        return {"item_id": item_id}

    r = pawly.runner(models="openai/gpt-6-luna")
    with pytest.raises(pawly.SkillContractError) as exc_info:
        r.register(skills=[helper, delete_customer, fetch_secret_data], strict=True)

    rules = {iss.rule for iss in exc_info.value.report.errors}
    assert "clear_description" in rules
    assert "typed_parameters" in rules
    assert "explicit_write_approval" in rules
    assert "no_hardcoded_secrets" in rules

    # Conscious opt-out (`require_approval=False`) passes Rule 4 cleanly
    @pawly.skill(description="Send a non-sensitive internal status ping notification.", write=True, require_approval=False)
    def send_internal_ping(channel: str) -> dict:
        return {"ok": True, "channel": channel}

    @pawly.skill(description="Look up customer profile and order_ids by email.")
    def find_user_by_email(email: str) -> dict:
        return {"user_id": "u1", "order_ids": ["#W1"]}

    @pawly.skill(description="Fetch order details for one order_id.")
    def get_order_details(order_id: str) -> dict:
        return {"order_id": order_id}

    @pawly.skill(description="Issue a refund for a delivered order.", write=True, require_approval=True)
    def issue_refund(order_id: str, amount: float) -> dict:
        return {"refunded": amount}

    clean_runner = pawly.runner(models="openai/gpt-6-luna")
    report = clean_runner.register(
        skills=[send_internal_ping, find_user_by_email, get_order_details, issue_refund],
        knowledge={"refund.md": "# 退货政策\n30天内全额退款"},
        strict=True,
    )
    assert report.passed is True
    assert report.knowledge_docs == 1
    assert "issue_refund" in report.approval_protected
    assert any("find_user_by_email --(order_id)--> get_order_details" in ch for ch in report.instant_chains)
    assert any("kb_search --(doc_id)--> kb_read" in ch for ch in report.instant_chains)


def test_3state_takeover_loop_needs_input_then_needs_approval_then_completed(tmp_path: Path) -> None:
    kb_dir = tmp_path / "policies"
    kb_dir.mkdir()
    (kb_dir / "refund_policy.md").write_text("# 退货退款政策\n已签收 30 天内支持无理由全额退款。\n", encoding="utf-8")

    @pawly.skill(description="Look up user profile and order_ids by email.")
    def find_user(email: str) -> dict:
        return {"user_id": "u_alice", "order_ids": ["#W1001"]}

    @pawly.skill(description="Get details for one order_id.")
    def get_order(order_id: str) -> dict:
        return {"order_id": order_id, "status": "delivered", "amount": "$120.00", "days_since_delivery": 5}

    executed_refunds: list[dict] = []

    @pawly.skill(
        description="Issue a refund for a delivered order.",
        write=True,
        require_approval=True,
        approval_reason="退款涉及资金划转，需向用户确认订单号与金额。",
    )
    def issue_refund(order_id: str, amount: float) -> dict:
        executed_refunds.append({"order_id": order_id, "amount": amount})
        return {"status": "refunded", "order_id": order_id, "amount": amount}

    def universal_llm(model: str, messages: list[dict], tools: list[dict], effort: str | None = None) -> dict:
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        if not tool_msgs:
            # Missing email -> ask host Agent Runtime to collect it cleanly (`needs_input`)
            return {
                "content": "",
                "tool_calls": [{
                    "id": "c_ask",
                    "type": "function",
                    "function": {
                        "name": "request_user_input",
                        "arguments": json.dumps({"question": "请提供您的注册邮箱以便查询订单。", "missing_fields": ["email"]}),
                    },
                }],
                "usage": {"prompt_tokens": 800, "completion_tokens": 30, "cached_tokens": 0},
            }
        if not any(m.get("name") == "find_user" for m in tool_msgs):
            # Host Runtime fed back the user's email -> run KB + user lookup (0-LLM chains kb_read & get_order!)
            assert "alice@example.com" in str(tool_msgs[-1].get("content"))
            return {
                "content": "",
                "tool_calls": [
                    {"id": "c_kb", "type": "function", "function": {"name": "kb_search", "arguments": json.dumps({"query": "退货政策"})}},
                    {"id": "c_u", "type": "function", "function": {"name": "find_user", "arguments": json.dumps({"email": "alice@example.com"})}},
                ],
                "usage": {"prompt_tokens": 1100, "completion_tokens": 40, "cached_tokens": 800},
            }
        if not any(m.get("name") == "issue_refund" for m in tool_msgs):
            names = [m.get("name") for m in tool_msgs]
            assert "kb_read" in names and "get_order" in names
            return {
                "content": "",
                "tool_calls": [
                    {"id": "c_ref", "type": "function", "function": {"name": "issue_refund", "arguments": json.dumps({"order_id": "#W1001", "amount": 120.0})}},
                ],
                "usage": {"prompt_tokens": 1600, "completion_tokens": 30, "cached_tokens": 1100},
            }
        return {
            "content": "已核对政策并为订单 #W1001 完成 $120.00 退款。",
            "tool_calls": [],
            "usage": {"prompt_tokens": 1800, "completion_tokens": 35, "cached_tokens": 1600},
        }

    r = pawly.runner(
        models=["openai/gpt-6-luna", "anthropic/claude-sonnet-4.5", "openai/gpt-6.1-sol"],
        llm=universal_llm,
    )
    report = r.register(skills=[find_user, get_order, issue_refund], knowledge=kb_dir, strict=True)
    assert report.passed is True

    # State 1: needs_input (missing email)
    out1 = r.run("帮我把最近那笔订单退掉", session_id="s_1")
    assert out1.status == "needs_input" and out1.needs_input is True
    assert out1.missing_fields == ["email"]

    # State 2: host Agent Runtime passes user's answer -> runs 0-LLM chains -> pauses at needs_approval
    out2 = r.run("我的邮箱是 alice@example.com", session_id="s_1")
    assert out2.status == "needs_approval" and out2.needs_approval is True
    assert out2.approval is not None and out2.approval.tool == "issue_refund"
    assert out2.stats["zero_llm_calls"] >= 2
    assert executed_refunds == []

    # State 3: host Agent Runtime confirms with user -> approve() finishes cleanly
    out3 = r.approve(out2.approval.id, approved=True)
    assert out3.status == "completed"
    assert "#W1001" in out3.reply
    assert executed_refunds == [{"order_id": "#W1001", "amount": 120.0}]


def test_mcp_takeover_and_cli_register_config(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    kb_dir = tmp_path / "policies"
    kb_dir.mkdir()
    (kb_dir / "sla.md").write_text("# SLA\nEnterprise response SLA is 15 minutes.\n", encoding="utf-8")

    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    (skills_dir / "orders.py").write_text(
        "import pawly\n\n"
        "@pawly.skill(description='Fetch order status and amount by order_id.')\n"
        "def get_order_status(order_id: str) -> dict:\n"
        "    return {'order_id': order_id, 'status': 'delivered'}\n",
        encoding="utf-8",
    )

    cfg = tmp_path / "pawly.yaml"
    cfg.write_text(
        "mode: autopilot\n"
        "models:\n"
        "  - openai/gpt-6-luna\n"
        "  - anthropic/claude-sonnet-4.5\n"
        "skills:\n"
        "  - ./skills\n"
        "knowledge:\n"
        "  - ./policies\n",
        encoding="utf-8",
    )

    # CLI: `pawly register --config pawly.yaml --json`
    rc = cli_main(["register", "--config", str(cfg), "--json"])
    assert rc == 0
    reg_out = json.loads(capsys.readouterr().out)
    assert reg_out["status"] == "registered"
    assert reg_out["report"]["passed"] is True
    assert "get_order_status" in reg_out["report"]["skills_registered"]

    # CLI: `pawly models --config pawly.yaml --json`
    rc = cli_main(["models", "--config", str(cfg), "--json"])
    assert rc == 0
    mod_out = json.loads(capsys.readouterr().out)
    assert mod_out["models"][0]["profile_source"] == "builtin_catalog"

    # CLI: `pawly runtime-prompt --config pawly.yaml --lang zh`
    rc = cli_main(["runtime-prompt", "--config", str(cfg), "--lang", "zh"])
    assert rc == 0
    rp_text = capsys.readouterr().out
    assert "pawly_run" in rp_text and "needs_input" in rp_text and "needs_approval" in rp_text

    # MCP JSON-RPC 2.0 takeover bridge
    def mock_llm(model: str, messages: list[dict], tools: list[dict], effort: str | None = None) -> dict:
        return {"content": f"SLA is 15 minutes (via {model}).", "tool_calls": [], "usage": {"prompt_tokens": 200, "completion_tokens": 15}}

    r = pawly.runner.from_config(cfg, llm=mock_llm)
    req_lines = "\n".join([
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
        json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "pawly_run", "arguments": {"task": "What is our SLA?"}}}),
    ]) + "\n"
    out_buf = io.StringIO()
    run_mcp_stdio(r, stdin=io.StringIO(req_lines), stdout=out_buf)
    responses = [json.loads(line) for line in out_buf.getvalue().splitlines() if line.strip()]
    assert [t["name"] for t in responses[1]["result"]["tools"]] == ["pawly_run", "pawly_approve"]
    call_payload = json.loads(responses[2]["result"]["content"][0]["text"])
    assert call_payload["status"] == "completed" and "15 minutes" in call_payload["reply"]
