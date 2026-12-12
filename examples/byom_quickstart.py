"""Complete offline-runnable Pawly Runner quickstart — zero API keys, zero external dependencies.

Demonstrates the full 3-step Pawly Runner lifecycle:
  Step 1: Configure BYOM model pool (vendor-agnostic; built-in capability catalog + overrides)
  Step 2: Register & validate ALL skills + knowledge against the 6 Pawly Skill Rules
  Step 3: Take over all skills from your Agent Runtime (`completed` | `needs_input` | `needs_approval`)
"""

from __future__ import annotations

import json
import pawly


# Define business skills following the 6 Pawly Skill Rules
@pawly.skill(description="Look up a customer profile and order_ids by email.")
def find_user_by_email(email: str) -> dict:
    return {"user_id": "usr_alice", "name": "Alice", "order_ids": ["#W1001"]}


@pawly.skill(description="Fetch line items and total amount for one order_id.")
def get_order_details(order_id: str) -> dict:
    return {
        "order_id": order_id,
        "status": "delivered",
        "days_since_delivery": 6,
        "items": [{"sku": "HD-100", "price": "$85.50"}, {"sku": "CB-20", "price": "$24.50"}],
    }


@pawly.skill(
    description="Issue a refund for a delivered order.",
    write=True,
    require_approval=True,
    approval_reason="退款涉及资金划转，需向用户确认订单号与金额。",
)
def issue_refund(order_id: str, amount: float) -> dict:
    return {"status": "refunded", "order_id": order_id, "amount": amount}


# Offline mock LLM using Pawly's universal vendor-agnostic signature (omit `llm=` in production)
def demo_universal_llm(model: str, messages: list[dict], tools: list[dict], effort: str | None = None) -> dict:
    tool_msgs = [m for m in messages if m.get("role") == "tool"]
    if not tool_msgs:
        return {
            "content": "",
            "tool_calls": [{
                "id": "c_ask",
                "type": "function",
                "function": {
                    "name": "request_user_input",
                    "arguments": json.dumps({"question": "请提供您的注册邮箱以便核对订单。", "missing_fields": ["email"]}),
                },
            }],
            "usage": {"prompt_tokens": 700, "completion_tokens": 25, "cached_tokens": 0},
        }
    if not any(m.get("name") == "find_user_by_email" for m in tool_msgs):
        return {
            "content": "",
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "kb_search", "arguments": json.dumps({"query": "退货政策"})}},
                {"id": "c2", "type": "function", "function": {"name": "find_user_by_email", "arguments": json.dumps({"email": "alice@example.com"})}},
            ],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 35, "cached_tokens": 700},
        }
    if not any(m.get("name") == "issue_refund" for m in tool_msgs):
        return {
            "content": "",
            "tool_calls": [
                {"id": "c3", "type": "function", "function": {"name": "issue_refund", "arguments": json.dumps({"order_id": "#W1001", "amount": 110.0})}},
            ],
            "usage": {"prompt_tokens": 1500, "completion_tokens": 30, "cached_tokens": 1000},
        }
    return {
        "content": f"已核对退货政策（30天无理由全额退），并为订单 #W1001 办理 $110.00 退款（路由模型：{model}）。",
        "tool_calls": [],
        "usage": {"prompt_tokens": 1700, "completion_tokens": 35, "cached_tokens": 1500},
    }


def main() -> None:
    # Step 1: Configure BYOM model pool (ordered by capability: light -> standard -> flagship)
    r = pawly.runner(
        models=[
            "openai/gpt-6-luna",
            "anthropic/claude-sonnet-4.5",
            "openai/gpt-6.1-sol",
        ],
        mode="autopilot",
        llm=demo_universal_llm,  # Omit in production to call your BYOM providers directly!
    )

    # Step 2: Register & validate ALL skills + knowledge base against the 6 Pawly Skill Rules
    report = r.register(
        skills=[find_user_by_email, get_order_details, issue_refund],
        knowledge=pawly.knowledge({
            "refund_policy.md": "# 退货退款政策\n已签收订单 30 天内支持无理由全额退款。",
            "shipping_faq.md": "# 配送说明\n标准快递 3-5 个工作日送达。",
        }),
        strict=True,
    )
    print(report.summary())

    # Step 3: Simulate host Agent Runtime delegating via pawly.runner (3-state handoff)
    print("\n--- Host Agent Runtime Turn 1: Missing email -> needs_input ---")
    out1 = r.run("帮我把刚收到的订单退掉", session_id="sess_alice")
    print("Status:", out1.status, "| Question for user:", out1.question)

    print("\n--- Host Agent Runtime Turn 2: User supplies email -> 0-LLM chains -> needs_approval ---")
    out2 = r.run("我的邮箱是 alice@example.com", session_id="sess_alice")
    print("Status:", out2.status, "| Approval:", out2.approval.to_dict() if out2.approval else None)

    print("\n--- Host Agent Runtime Turn 3: User confirms -> approve() -> completed ---")
    assert out2.approval is not None
    out3 = r.approve(out2.approval.id, approved=True)
    print("Status:", out3.status, "| Reply:", out3.reply)
    print("Stats:", json.dumps(out3.stats, indent=2, ensure_ascii=False))

    print("\n--- 3-Line Takeover Prompt for Host Agent Runtime ---")
    print(r.runtime_prompt(lang="zh"))
    print("Takeover Tools (REPLACES raw skills):", [t["name"] for t in r.takeover_tools()])


if __name__ == "__main__":
    main()
