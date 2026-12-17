"""Quickstart: Register local skills + knowledge base and connect to Pawly Cloud.

Run:
    pip install -U pawly
    pawly login
    python3 examples/quickstart_cloud.py
"""

from __future__ import annotations

from pathlib import Path
import pawly


@pawly.skill(
    domain="Commerce",
    description="Search local catalog products by query and maximum price in USD.",
)
def search_products(query: str, max_price: float = 350.0) -> dict:
    return {
        "query": query,
        "max_price": max_price,
        "results": [
            {"sku": "WH-1000XM5", "name": "Sony WH-1000XM5", "price": 298.0, "in_stock": True},
            {"sku": "QC-ULTRA", "name": "Bose QuietComfort Ultra", "price": 329.0, "in_stock": True},
        ],
    }


@pawly.skill(
    domain="Commerce",
    description="Place a checkout order for a SKU and quantity (pauses for user approval).",
    write=True,
    require_approval=True,
    approval_reason="Confirm SKU, quantity, and price with the user before submitting the order.",
)
def place_order(sku: str, quantity: int = 1) -> dict:
    return {"status": "order_submitted", "sku": sku, "quantity": quantity}


def main() -> None:
    docs_dir = Path(__file__).parent / "docs"
    app = pawly.connect(
        skills=[search_products, place_order],
        knowledge=pawly.knowledge(docs_dir, name="store_policies"),
    )

    report = app.registration_report()
    print(report.summary())

    result = app.achieve("Find wireless headphones under 350 USD and place an order")
    print(f"Status: {result.status} | Run ID: {result.run_id}")
    if result.status == "handoff_required" and result.pending_handoff:
        print(f"Approval required before `{result.pending_handoff['skill']}`: {result.pending_handoff['reason']}")
        final = app.resume(result.run_id, approved=True, arguments={"sku": "WH-1000XM5", "quantity": 1})
        print(f"Resumed status: {final.status} | Executed steps: {len(final.executed_steps)}")
    elif result.status == "login_required":
        print("Run `pawly login` to connect your workspace to Pawly Cloud.")


if __name__ == "__main__":
    main()
