from __future__ import annotations

import json
import pytest

import pawly


@pawly.skill(domain="Orders", description="Look up customer profile and order_ids by email.")
def find_user_by_email(email: str) -> dict:
    return {"user_id": "u_1", "order_ids": ["#O1", "#O2"]}


@pawly.skill(domain="Orders", description="Fetch full details for a single order_id.")
def get_order_details(order_id: str) -> dict:
    return {
        "order_id": order_id,
        "items": [
            {"id": "i1", "amount": "$10.10"},
            {"id": "i2", "amount": "$20.20"},
            {"id": "i3", "amount": "$30.30"},
        ],
    }


@pawly.skill(
    domain="Orders",
    description="Issue a refund for an order (requires approval).",
    operation="write",
    requires_handoff=True,
    handoff_reason="Verify refund amount with user.",
)
def issue_refund(order_id: str, amount: float) -> dict:
    return {"status": "refunded", "order_id": order_id, "amount": amount}


def test_byom_zero_token_instant_chaining_and_exact_math_digest():
    seen_reqs: list[pawly.PreparedRequest] = []

    def fake_llm(req: pawly.PreparedRequest) -> dict:
        seen_reqs.append(req)
        if len(seen_reqs) == 1:
            return {
                "content": "",
                "tool_calls": [{"id": "c1", "name": "find_user_by_email", "arguments": {"email": "a@b.com"}}],
                "usage": {"prompt_tokens": 2000, "cached_tokens": 0},
            }
        # On turn 2, both #O1 and #O2 must already be prefetched at 0 LLM cost AND exact-math sum($60.60) injected!
        tool_contents = [m["content"] for m in req.messages if m.get("role") == "tool"]
        assert any("#O1" in c and "sum(amount)=60.60" in c for c in tool_contents)
        assert any("#O2" in c and "sum(amount)=60.60" in c for c in tool_contents)
        # Tool definitions MUST remain 100% static across turns (0 KV cache bust!)
        assert req.tools == seen_reqs[0].tools
        return {
            "content": "Both orders total $60.60 each.",
            "tool_calls": [],
            "usage": {"prompt_tokens": 2800, "cached_tokens": 1950},
        }

    engine = pawly.Engine(
        tools=[find_user_by_email, get_order_details, issue_refund],
        model="gpt-6-luna",
        mode="turbo",
        llm=fake_llm,
    )
    res = engine.run("Check orders for a@b.com")
    assert res.status == "completed"
    assert res.metrics["llm_calls"] == 2
    assert res.metrics["zero_llm_calls"] == 2  # #O1 and #O2 chained locally at $0 LLM!
    assert res.metrics["total_tool_calls"] == 3
    assert res.metrics["zero_llm_offload_ratio"] == pytest.approx(2 / 3, rel=1e-3)
    assert res.metrics["router"]["active_model"] == "gpt-6-luna"


def test_byom_autopilot_nested_schema_and_kb_early_escalation():
    # 1. Nested `$defs` write schema (like airline booking) auto-routes to mid-tier from developer's own pool!
    nested_book_tool = (
        {
            "type": "function",
            "function": {
                "name": "book_flight",
                "description": "Book multi-leg flights with passenger objects.",
                "parameters": {
                    "type": "object",
                    "$defs": {"FlightLeg": {"type": "object", "properties": {"flight_no": {"type": "string"}}}},
                    "properties": {
                        "legs": {"type": "array", "items": {"anyOf": [{"$ref": "#/$defs/FlightLeg"}]}},
                    },
                    "required": ["legs"],
                },
            },
        },
        lambda legs: {"status": "booked", "legs": legs},
    )
    # Custom BYOM vendor models (e.g. Claude / Gemini / OpenAI mix!)
    custom_pool = [
        pawly.ModelTier("claude-haiku-4", effort="high", cached_input_per_m=0.02, cache_write_per_m=0.25, output_per_m=1.2),
        pawly.ModelTier("claude-sonnet-4.5", effort="medium", cached_input_per_m=0.10, cache_write_per_m=1.25, output_per_m=5.0),
        pawly.ModelTier("claude-opus-4.5", effort="high", cached_input_per_m=0.20, cache_write_per_m=2.50, output_per_m=10.0),
    ]
    eng_nested = pawly.Engine(tools=[nested_book_tool], models=custom_pool, mode="autopilot")
    s_nested = eng_nested.session()
    s_nested.add_user_message("Book a flight from SFO to JFK.")
    req0 = s_nested.prepare()
    assert req0.model == "claude-sonnet-4.5"

    # 2. KB tool environment: simple Turn 0 starts on small tier, complex Turn 1 triggers one-way sticky escalation!
    kb_tool = (
        {
            "type": "function",
            "function": {
                "name": "KB_search",
                "description": "Search internal policy documents.",
                "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
            },
        },
        lambda query: {"hits": []},
    )
    eng_kb = pawly.Engine(tools=[kb_tool], models=custom_pool, mode="autopilot")
    s_kb = eng_kb.session()
    s_kb.add_user_message("Hi, I have a question about my account.")
    r0 = s_kb.prepare()
    assert r0.model == "claude-haiku-4"
    s_kb.record_usage(prompt_tokens=2200, cached_tokens=0)

    # Turn 1 reveals complex multi-account numeric dispute -> one-way sticky escalation to flagship!
    s_kb.add_user_message(
        "I need to compare all 3 of my checking accounts and credit cards from 01/15/2025 to 03/20/2025, "
        "dispute $125.50 and $89.00 charges, plus transfer both balances and check fee waivers."
    )
    r1 = s_kb.prepare()
    assert r1.model == "claude-opus-4.5"
    assert r1.escalated_this_turn is True
    assert len(s_kb.stats()["router"]["escalations"]) == 1

    # Mode "turbo" stays strictly on cheapest tier even for complex KB tasks!
    eng_turbo = pawly.Engine(tools=[kb_tool], models=custom_pool, mode="turbo")
    s_turbo = eng_turbo.session()
    s_turbo.add_user_message("Compare all 3 accounts from 01/15/2025 to 03/20/2025 and dispute $125.50 and $89.00.")
    assert s_turbo.prepare().model == "claude-haiku-4"


def test_byom_approval_gate_and_duplicate_write_guard():
    engine = pawly.Engine(tools=[issue_refund], model="gpt-6-luna", mode="turbo")
    sess = engine.session()
    sess.add_user_message("Refund #O1 for $50.")
    sess.prepare()

    # Duplicate tool calls in same batch get deduplicated automatically
    verdict = sess.review(
        {
            "content": "",
            "tool_calls": [
                {"id": "c1", "name": "issue_refund", "arguments": {"order_id": "#O1", "amount": 50.0}},
                {"id": "c2", "name": "issue_refund", "arguments": {"order_id": "#O1", "amount": 50.0}},
            ],
        }
    )
    assert len(verdict.tool_calls) == 1
    assert verdict.sanitized_removed == 1

    # Unapproved sensitive write raises PawlyApprovalRequiredError
    with pytest.raises(pawly.PawlyApprovalRequiredError):
        sess.run_tools(verdict.tool_calls, approved=False)

    # Once approved=True, executes cleanly
    out = sess.run_tools(verdict.tool_calls, approved=True)
    assert len(out.executed) == 1 and not out.executed[0]["error"]

    # Trying the exact same succeeded write again triggers duplicate-write guard retry!
    verdict2 = sess.review(
        {
            "content": "",
            "tool_calls": [{"id": "c3", "name": "issue_refund", "arguments": {"order_id": "#O1", "amount": 50.0}}],
        }
    )
    assert verdict2.should_retry is True
    assert "already succeeded" in verdict2.retry_reason
