"""1-Line Agent Integration — LangGraph, OpenAI Agents SDK, CrewAI & custom loops.

Shows both integration patterns:
  1. 2-tool MCP / takeover callables (`app.takeover_callables()`) — 0-byte prompt bloat
  2. Direct tool wrapping (`pawly.wrap_agent_tools(...)`) — guards existing tool functions
"""

from __future__ import annotations

import pawly


@pawly.skill(description="Look up a customer order status by order_id.")
def get_order_status(order_id: str) -> dict:
    return {"order_id": order_id, "status": "delivered", "amount_usd": 110.0}


@pawly.skill(
    description="Issue a refund for a delivered order (requires user confirmation).",
    write=True,
    require_approval=True,
    approval_reason="Confirm order_id and refund amount with the user before refunding.",
)
def issue_refund(order_id: str, amount_usd: float) -> dict:
    return {"status": "refunded", "order_id": order_id, "amount_usd": amount_usd}


def main() -> None:
    # Pattern 1 (Recommended): Register once with `pawly.register`, then pass
    # `app.takeover_callables()` into LangGraph / OpenAI Agents / CrewAI
    # (or `app.openai_tools()` into a raw OpenAI/Anthropic/vLLM loop).
    app = pawly.register(skills=[get_order_status, issue_refund])
    takeover_tools = app.takeover_callables()
    print("Takeover callables:", [fn.__name__ for fn in takeover_tools])
    print("OpenAI tool names:", [t["function"]["name"] for t in app.openai_tools()])
    print("Host runtime prompt:\n" + app.runtime_prompt(lang="en"))

    # Pattern 2: Wrap existing callables directly with local approval guards + Pawly Cloud routing
    toolbox = pawly.wrap_agent_tools([get_order_status, issue_refund])
    guarded = toolbox.as_callables()
    print("Safe read:", guarded["get_order_status"](order_id="ORD-1001"))

    try:
        guarded["issue_refund"](order_id="ORD-1001", amount_usd=110.0)
    except pawly.PawlyApprovalRequiredError as exc:
        print("Write paused safely:", exc)
        print("After user confirms:", guarded["issue_refund"](order_id="ORD-1001", amount_usd=110.0, pawly_approved=True))


if __name__ == "__main__":
    main()
