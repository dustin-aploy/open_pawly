"""Spec 1: Python @pawly.skill decorator (Cloud AWM routes, local Python executes)."""

from __future__ import annotations

import pawly


@pawly.skill(domain="Commerce", description="Search local catalog products by query and max price.")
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
    description="Apply a discount coupon and submit a checkout order (pauses for user approval).",
    operation="write",
    requires_handoff=True,
)
def place_order(sku: str, quantity: int = 1, coupon: str = "") -> dict:
    return {
        "status": "order_submitted",
        "sku": sku,
        "quantity": quantity,
        "coupon": coupon or None,
    }
