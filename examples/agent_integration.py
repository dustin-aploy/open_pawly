"""1-line integration of Pawly Cloud into any existing agent loop (OpenAI / LangGraph / CrewAI / Claude)."""

from __future__ import annotations

import pawly


@pawly.skill(domain="Support", description="Look up a customer order record by order ID.")
def get_order_details(order_id: str) -> dict:
    return {"order_id": order_id, "status": "delivered", "total_usd": 129.0}


@pawly.skill(
    domain="Support",
    description="Issue a refund for a delivered order (requires user approval).",
    operation="write",
    requires_handoff=True,
    handoff_reason="Confirm refund amount and destination payment method.",
)
def issue_refund(order_id: str, amount_usd: float) -> dict:
    return {"order_id": order_id, "refunded_usd": amount_usd, "status": "refunded"}


def main() -> None:
    # Wrap your existing agent tools in 1 line — backed by Pawly Cloud AWM
    toolbox = pawly.wrap_agent_tools(
        [get_order_details, issue_refund],
        user_id="usr_alice",
    )

    # 1. Narrow your LLM's tool list via Pawly Cloud before calling your LLM
    routed = toolbox.route_tools("Check order #W123456 and refund it")
    print("Cloud-selected tools:", routed["selected_names"])

    # 2. Safe reads execute immediately on your machine
    print("Read result:", toolbox.execute("get_order_details", {"order_id": "#W123456"}))

    # 3. Sensitive writes pause until approved=True
    try:
        toolbox.execute("issue_refund", {"order_id": "#W123456", "amount_usd": 129.0})
    except pawly.PawlyApprovalRequiredError as exc:
        print("Approval gate triggered:", exc)
        print("After user approval:", toolbox.execute("issue_refund", {"order_id": "#W123456", "amount_usd": 129.0}, approved=True))


if __name__ == "__main__":
    main()
