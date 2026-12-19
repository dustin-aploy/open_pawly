"""[Cloud Example] Minimal Pawly Cloud quickstart: local @pawly.skill handlers + Unified Leaderboard Cloud Engine."""

from __future__ import annotations

import pawly


@pawly.skill(
    domain="Commerce",
    description="Search local catalog products by query and maximum USD price.",
)
def search_products(query: str, max_price: float = 350.0) -> dict:
    return {
        "query": query,
        "results": [
            {"sku": "WH-1000XM5", "name": "Sony WH-1000XM5", "price": 298.0},
            {"sku": "QC-ULTRA", "name": "Bose QuietComfort Ultra", "price": 329.0},
        ],
    }


@pawly.skill(
    domain="Commerce",
    description="Submit a checkout order for a SKU (requires explicit user approval).",
    write=True,
    require_approval=True,
    approval_reason="Confirm SKU and total before submitting payment.",
)
def place_order(sku: str, quantity: int = 1) -> dict:
    return {"status": "order_submitted", "sku": sku, "quantity": quantity}


def main() -> None:
    app = pawly.register(
        skills=[search_products, place_order],
        models=["openai/gpt-6-luna", "openai/gpt-6.1-sol"],
    )
    res = app.run("Find wireless headphones under 350 USD and order one", user_id="usr_demo")
    print("Step 1 status:", res.status, "| executed:", res.executed_steps)
    if res.needs_approval and res.approval:
        final = app.approve(res.approval.id, approved=True)
        print("Step 2 status:", final.status, "| executed:", final.executed_steps)


if __name__ == "__main__":
    main()
