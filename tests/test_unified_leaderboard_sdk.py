"""Comprehensive tests for the Unified Thin Pawly SDK (v0.8.0) + Cloud Leaderboard Engine."""

from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[5] if len(Path(__file__).resolve().parents) > 5 else None
if REPO_ROOT is not None:
    CLOUD_SRC = REPO_ROOT / "aploy" / "developer" / "pawly" / "pawly_cloud" / "src"
    if CLOUD_SRC.is_dir():
        for p in (REPO_ROOT, CLOUD_SRC):
            s = str(p)
            if s not in sys.path:
                sys.path.insert(0, s)

import pawly
from pawly.cli import main as cli_main
from pawly.server import handle_mcp_request

leaderboard_engine = pytest.importorskip("pawly_cloud.leaderboard_engine")
LeaderboardSessionStore = leaderboard_engine.LeaderboardSessionStore


class _InProcessCloudClient:
    """In-process CloudEngineClient adapter backed directly by pawly_cloud's LeaderboardSessionStore."""

    def __init__(self) -> None:
        self.store = LeaderboardSessionStore()

    def create_session(
        self,
        *,
        tools: list[dict[str, Any]],
        knowledge_docs: list[dict[str, Any]] | None = None,
        models: list[str] | None = None,
        router_profile: str = "sota_sol61",
        user_id: str = "",
        session_id: str | None = None,
        pawprint_boundaries: dict[str, list[str]] | None = None,
        api_url: str | None = None,
    ) -> dict[str, Any]:
        del api_url
        sess = self.store.create(
            tools=tools,
            knowledge_docs=knowledge_docs or [],
            models=models or [],
            router_profile=router_profile,
            user_id=user_id,
            session_id=session_id,
            pawprint_boundaries=pawprint_boundaries,
        )
        return {
            "session_id": sess.session_id,
            "engine": "pawly-leaderboard-cpu-v1",
            "gpu_required": False,
            "contract_tools": sess.contract_openai_tools,
            "instant_chains": sess.instant_chains,
            "nested_write_detected": sess.nested_write_detected,
            "has_kb": sess.has_kb,
            "kb_backend": sess.kb_engine.backend_name if sess.kb_engine is not None else "none",
        }

    def prepare_turn(
        self,
        session_id: str,
        *,
        messages: list[dict[str, Any]],
        is_retry: bool = False,
        api_url: str | None = None,
    ) -> dict[str, Any]:
        del api_url
        return self.store.require(session_id).prepare_turn(messages, is_retry=is_retry)

    def review_turn(
        self,
        session_id: str,
        *,
        content: str = "",
        tool_calls: list[dict[str, Any]] | None = None,
        usage: dict[str, Any] | None = None,
        enforce_approval: bool = True,
        api_url: str | None = None,
    ) -> dict[str, Any]:
        del api_url
        return self.store.require(session_id).review_turn(
            content=content,
            tool_calls=tool_calls or [],
            usage=usage,
            enforce_approval=enforce_approval,
        )

    def observe_tools(
        self,
        session_id: str,
        *,
        tool_messages: list[dict[str, Any]],
        api_url: str | None = None,
    ) -> dict[str, Any]:
        del api_url
        return self.store.require(session_id).observe_tools(tool_messages)

    def approve_action(
        self,
        session_id: str,
        *,
        approval_id: str,
        approved: bool = True,
        arguments: dict[str, Any] | None = None,
        api_url: str | None = None,
    ) -> dict[str, Any]:
        del api_url
        return self.store.require(session_id).resolve_approval(
            approval_id, approved=approved, arguments=arguments
        )

    def search_kb(self, session_id: str, *, query: str, api_url: str | None = None) -> dict[str, Any]:
        del api_url
        return {"content": self.store.require(session_id).search_kb(query)}

    def grep_kb(self, session_id: str, *, pattern: str, api_url: str | None = None) -> dict[str, Any]:
        del api_url
        return {"content": self.store.require(session_id).grep_kb(pattern)}


def _build_demo_skills():
    @pawly.skill(description="Look up a customer profile and order_ids by email address.")
    def find_user_by_email(email: str) -> dict:
        return {"user_id": "usr_alice", "name": "Alice", "order_ids": ["#W1001"]}

    @pawly.skill(description="Fetch line items and total amount for one order_id.")
    def get_order_details(order_id: str) -> dict:
        return {
            "order_id": order_id,
            "status": "delivered",
            "payment_method_id": "credit_card_4242",
            "items": [
                {"sku": "HD-100", "price": 85.50},
                {"sku": "CB-20", "price": 24.50},
            ],
        }

    @pawly.skill(
        description="Issue a refund for a delivered order.",
        write=True,
        require_approval=True,
        approval_reason="Confirm exact order_id and refund amount with the user.",
    )
    def issue_refund(order_id: str, amount: float, payment_method_id: str = "credit_card_4242") -> dict:
        return {
            "status": "refunded",
            "order_id": order_id,
            "amount": amount,
            "payment_method_id": payment_method_id,
        }

    return find_user_by_email, get_order_details, issue_refund


def test_unified_sdk_exposes_all_plane2_contract_tools_and_runs_0llm_chaining_and_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PAWLY_CPU_NEURAL_GATE", "0")
    find_user_by_email, get_order_details, issue_refund = _build_demo_skills()
    cloud = _InProcessCloudClient()

    seen_tools_per_turn: list[list[str]] = []

    def mock_llm(req: pawly.PreparedRequest) -> dict[str, Any]:
        tool_names = [t["function"]["name"] for t in req.tools]
        seen_tools_per_turn.append(tool_names)
        tool_msgs = [m for m in req.messages if m.get("role") == "tool"]

        if not tool_msgs:
            # Turn 1: call KB search + find_user_by_email (Cloud Plane 3C should 0-LLM chain get_order_details!)
            return {
                "content": "",
                "tool_calls": [
                    {"id": "c_kb", "name": "kb_search", "arguments": {"query": "refund policy days"}},
                    {"id": "c_usr", "name": "find_user_by_email", "arguments": {"email": "alice@example.com"}},
                ],
                "usage": {"prompt_tokens": 900, "cached_tokens": 0},
            }

        if not any(m.get("name") == "issue_refund" for m in tool_msgs):
            # Verify 0-LLM instant chain already fetched get_order_details with exact arithmetic digest!
            order_msgs = [m for m in tool_msgs if m.get("name") == "get_order_details"]
            assert order_msgs, f"Expected 0-LLM chained get_order_details in messages: {tool_msgs}"
            assert "110.00" in order_msgs[0]["content"]
            return {
                "content": "",
                "tool_calls": [
                    {
                        "id": "c_ref",
                        "name": "issue_refund",
                        "arguments": {
                            "order_id": "#W1001",
                            "amount": 110.0,
                            "payment_method_id": "credit_card_4242",
                        },
                    }
                ],
                "usage": {"prompt_tokens": 1300, "cached_tokens": 850},
            }

        return {
            "content": f"Refund of $110.00 issued for order #W1001 via {req.model}.",
            "tool_calls": [],
            "usage": {"prompt_tokens": 1500, "cached_tokens": 1200},
        }

    app = pawly.register(
        skills=[find_user_by_email, get_order_details, issue_refund],
        knowledge=pawly.knowledge(
            {
                "refund_policy.md": "# Refund Policy\nDelivered orders can be refunded in full within 30 days to the original payment method.",
                "shipping.md": "# Shipping FAQ\nStandard delivery takes 3-5 business days.",
            }
        ),
        models=["openai/gpt-6-luna", "anthropic/claude-sonnet-4.5", "openai/gpt-6.1-sol"],
        llm=mock_llm,
        workspace=tmp_path / ".pawly",
        client=cloud,
        strict=True,
    )

    # 1. ALL registered tools + kb_search + kb_grep are exposed directly to LLM (no 2-tool hiding!)
    openai_schemas = app.openai_tools()
    exposed_names = {t["function"]["name"] for t in openai_schemas}
    assert {"find_user_by_email", "get_order_details", "issue_refund", "kb_search", "kb_grep"} <= exposed_names
    assert "pawly_run" not in exposed_names

    # Plane 2 static contract note injected on tool descriptions (0-byte system prompt delta)
    by_name = {t["function"]["name"]: t["function"]["description"] for t in openai_schemas}
    assert "[Pawly Tool Contract]" in by_name["issue_refund"]

    # Anthropic tool schema conversion works identically
    anth_names = {t["name"] for t in app.anthropic_tools()}
    assert anth_names == exposed_names

    # 2. Run end-to-end: executes reads + 0-LLM chained read, pauses at sensitive write approval
    out1 = app.run("Refund alice@example.com's latest delivered order", user_id="usr_alice")
    assert out1.needs_approval is True
    assert out1.approval is not None
    assert out1.approval.tool == "issue_refund"
    assert any(s["skill"] == "get_order_details" and s["zero_llm"] is True for s in out1.executed_steps)

    # 3. Approve write -> executes local handler & completes cleanly
    out2 = app.approve(out1.approval.id, approved=True)
    assert out2.status == "completed"
    assert "$110.00" in out2.reply
    assert any(s["skill"] == "issue_refund" for s in out2.executed_steps)
    assert all("find_user_by_email" in names and "issue_refund" in names for names in seen_tools_per_turn)


def test_app_tools_wrappers_enforce_plane3_payment_guard_and_write_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PAWLY_CPU_NEURAL_GATE", "0")
    find_user_by_email, get_order_details, issue_refund = _build_demo_skills()
    cloud = _InProcessCloudClient()

    app = pawly.register(
        skills=[find_user_by_email, get_order_details, issue_refund],
        workspace=tmp_path / ".pawly",
        client=cloud,
    )
    wrapped = {fn.__name__: fn for fn in app.tools(user_id="usr_alice", session_id="s_wrap")}
    assert {"find_user_by_email", "get_order_details", "issue_refund"} <= set(wrapped)

    # Step 1: Call read -> 0-LLM instant chain also fetches get_order_details!
    r1 = wrapped["find_user_by_email"](email="alice@example.com")
    assert isinstance(r1, dict) and "executed" in r1
    assert any(step["skill"] == "get_order_details" and step["zero_llm"] for step in r1["executed"])

    # Step 2: Proposing a DIFFERENT payment method without user request hits Plane 3B Payment Guard!
    r_bad_pm = wrapped["issue_refund"](order_id="#W1001", amount=110.0, payment_method_id="gift_card_9999")
    assert r_bad_pm["status"] == "guard_retry"
    assert "Payment Guard" in r_bad_pm["hint"]

    # Step 3: Using original payment method pauses cleanly at Write Approval Gate,
    # then app.approve() executes locally without needing an internal BYOM LLM!
    r_apr = wrapped["issue_refund"](order_id="#W1001", amount=110.0, payment_method_id="credit_card_4242")
    assert r_apr["status"] == "needs_approval"
    assert r_apr["approval"]["tool"] == "issue_refund"
    resumed = app.approve(r_apr["approval"]["id"], approved=True)
    assert resumed.status == "completed"
    assert "refunded" in resumed.reply


def test_mcp_server_exposes_all_plane2_tools_kb_and_approval(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PAWLY_CPU_NEURAL_GATE", "0")
    find_user_by_email, get_order_details, issue_refund = _build_demo_skills()
    cloud = _InProcessCloudClient()

    app = pawly.register(
        skills=[find_user_by_email, get_order_details, issue_refund],
        knowledge=pawly.knowledge({"policy.md": "Refunds allowed within 30 days."}),
        workspace=tmp_path / ".pawly",
        client=cloud,
    )

    list_resp = handle_mcp_request(app, {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    assert list_resp is not None
    names = [t["name"] for t in list_resp["result"]["tools"]]
    assert "find_user_by_email" in names
    assert "get_order_details" in names
    assert "issue_refund" in names
    assert "kb_search" in names
    assert "pawly_approve" in names
    assert "pawly_run" not in names

    # Calling sensitive write over MCP pauses and returns approval_id, then pawly_approve executes it!
    call1 = handle_mcp_request(
        app,
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "issue_refund", "arguments": {"order_id": "#W1001", "amount": 50.0}},
        },
    )
    payload1 = json.loads(call1["result"]["content"][0]["text"])
    assert payload1["status"] == "needs_approval"
    aid = payload1["approval"]["id"]

    call2 = handle_mcp_request(
        app,
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "pawly_approve", "arguments": {"approval_id": aid, "approved": True}},
        },
    )
    payload2 = json.loads(call2["result"]["content"][0]["text"])
    assert payload2["status"] == "completed"
    assert any(step["skill"] == "issue_refund" for step in payload2["executed"])


def test_cli_register_validate_login_status_and_models(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PAWLY_HOME", str(tmp_path / ".pawly_home"))

    skills_file = tmp_path / "demo_skills.py"
    skills_file.write_text(
        'import pawly\n\n'
        '@pawly.skill(description="Look up customer order details by order_id.")\n'
        'def get_order_details(order_id: str) -> dict:\n'
        '    return {"order_id": order_id, "status": "delivered"}\n\n'
        '@pawly.skill(description="Issue refund for an order.", write=True, require_approval=True, approval_reason="Confirm amount.")\n'
        'def issue_refund(order_id: str, amount: float) -> dict:\n'
        '    return {"status": "refunded", "order_id": order_id, "amount": amount}\n',
        encoding="utf-8",
    )
    docs_dir = tmp_path / "policies"
    docs_dir.mkdir()
    (docs_dir / "refund_policy.md").write_text("# Refund Policy\nFull refund within 30 days.\n", encoding="utf-8")

    assert cli_main(["register", str(skills_file), "--knowledge", str(docs_dir), "--strict", "--json"]) == 0
    assert cli_main(["list", "--json"]) == 0
    assert cli_main(["validate"]) == 0
    assert cli_main(["doctor"]) == 0
    assert cli_main(["login", "--api-key", "pawly_test_key_1234567890abcdef"]) == 0
    assert cli_main(["whoami"]) == 0
    assert cli_main(["status"]) == 0
    assert cli_main(["models"]) == 0
    assert cli_main(["logout"]) == 0
