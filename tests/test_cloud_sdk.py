"""Unit tests for the Cloud-only Pawly SDK (`open_pawly` v0.5.0)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import pawly
from pawly.cli import main as cli_main
from pawly.cloud_client import PaymentMethodRequiredError, TrialLimitReachedError


class _FakeCloudClient:
    """Deterministic stub for Pawly Cloud AWM API."""

    def __init__(self, *, steps: list[dict[str, Any]] | None = None, error: Exception | None = None):
        self.steps = steps or []
        self.error = error
        self.route_calls: list[dict[str, Any]] = []
        self.memory_calls: list[dict[str, Any]] = []
        self._mem: dict[str, dict[str, Any]] = {}

    def route(
        self,
        query: str,
        skill_schemas: list[dict[str, Any]],
        *,
        domain: str | None = None,
        limit: int = 5,
        requires_paid_skill: bool = False,
        user_id: str | None = None,
    ) -> dict[str, Any]:
        self.route_calls.append(
            {
                "query": query,
                "schema_count": len(skill_schemas),
                "domain": domain,
                "limit": limit,
                "requires_paid_skill": requires_paid_skill,
                "user_id": user_id,
            }
        )
        if self.error is not None:
            raise self.error
        return {
            "status": "ready",
            "confidence": 0.94,
            "steps": list(self.steps),
            "assistant_reply": "Routed via Pawly Cloud.",
        }

    def manage_memory(
        self,
        *,
        action: str,
        user_id: str,
        key: str = "",
        value: Any = None,
        category: str = "preference",
        memory_id: str = "",
    ) -> dict[str, Any]:
        self.memory_calls.append({"action": action, "user_id": user_id, "key": key, "value": value})
        bucket = self._mem.setdefault(user_id, {})
        if action == "set":
            bucket[key] = value
            return {"status": "ok", "user_id": user_id, "key": key, "value": value}
        if action == "list":
            return {"status": "ok", "user_id": user_id, "memories": dict(bucket)}
        if action == "clear":
            bucket.clear()
            return {"status": "ok", "user_id": user_id, "cleared": True}
        bucket.pop(key, None)
        return {"status": "ok", "user_id": user_id, "deleted": key}


@pawly.skill(domain="Commerce", description="Search local catalog products by query and max price.")
def search_products(query: str, max_price: float = 350.0) -> dict:
    return {"query": query, "max_price": max_price, "results": [{"sku": "WH-1000XM5", "price": 298.0}]}


@pawly.skill(
    domain="Commerce",
    description="Place an order for a SKU (requires explicit user approval).",
    operation="write",
    requires_handoff=True,
    handoff_reason="Confirm SKU and total before charging.",
)
def place_order(sku: str, quantity: int = 1) -> dict:
    return {"status": "order_submitted", "sku": sku, "quantity": quantity}


def test_cloud_achieve_read_and_write_handoff_resume(tmp_path: Path) -> None:
    fake = _FakeCloudClient(
        steps=[
            {"step": 1, "skill": "search_products", "operation": "read", "requires_handoff": False},
            {"step": 2, "skill": "place_order", "operation": "write", "requires_handoff": True},
        ]
    )
    app = pawly.connect(skills=[search_products, place_order], workspace=tmp_path / ".pawly", client=fake)

    res = app.achieve("Find headphones under 350 and place an order", user_id="usr_alice")
    assert res.status == "handoff_required"
    assert len(res.executed_steps) == 1
    assert res.executed_steps[0]["skill"] == "search_products"
    assert res.pending_handoff is not None
    assert res.pending_handoff["skill"] == "place_order"
    assert fake.route_calls[0]["user_id"] == "usr_alice"

    final = app.resume(res.run_id, approved=True, arguments={"sku": "WH-1000XM5", "quantity": 2})
    assert final.status == "completed"
    assert final.executed_steps[-1]["result"] == {"status": "order_submitted", "sku": "WH-1000XM5", "quantity": 2}


def test_cloud_funnel_login_and_billing_errors(tmp_path: Path) -> None:
    login_client = _FakeCloudClient(
        error=TrialLimitReachedError("Sign in to continue", login_url="https://developer.aploy.ai/login", trial_used=3, trial_limit=3)
    )
    app1 = pawly.connect(skills=[search_products], workspace=tmp_path / ".p1", client=login_client)
    res1 = app1.achieve("find headphones")
    assert res1.status == "login_required"

    pay_client = _FakeCloudClient(
        error=PaymentMethodRequiredError("Bind a card to continue", billing_url="https://developer.aploy.ai/pricing/agent")
    )
    app2 = pawly.connect(skills=[search_products], workspace=tmp_path / ".p2", client=pay_client)
    res2 = app2.achieve("find headphones")
    assert res2.status == "payment_required"


def test_cloud_user_aware_memory(tmp_path: Path) -> None:
    fake = _FakeCloudClient()
    app = pawly.connect(skills=[search_products], workspace=tmp_path / ".pawly", client=fake)
    app.remember("usr_alice", "preferred_brand", "Sony")
    listed = app.memories("usr_alice")
    assert listed["memories"]["preferred_brand"] == "Sony"
    app.forget("usr_alice", key="preferred_brand")
    assert app.memories("usr_alice")["memories"] == {}


def test_wrap_agent_tools_cloud_routing_and_approval_gate(tmp_path: Path) -> None:
    fake = _FakeCloudClient(
        steps=[{"step": 1, "skill": "search_products", "operation": "read", "requires_handoff": False}]
    )
    app = pawly.connect(workspace=tmp_path / ".pawly", client=fake)
    toolbox = pawly.wrap_openai_tools([search_products, place_order], app=app, user_id="usr_bob")

    routed = toolbox.route_tools("search wireless headphones")
    assert routed["selected_names"] == ["search_products"]
    assert "search_products" in routed["selected_handlers"]

    read_out = toolbox.execute("search_products", {"query": "headphones", "max_price": 300})
    assert read_out["status"] == "completed"

    with pytest.raises(pawly.PawlyApprovalRequiredError):
        toolbox.execute("place_order", {"sku": "WH-1000XM5"})

    write_out = toolbox.execute("place_order", {"sku": "WH-1000XM5", "quantity": 1}, approved=True)
    assert write_out["result"]["status"] == "order_submitted"

    callables = toolbox.as_callables()
    with pytest.raises(pawly.PawlyApprovalRequiredError):
        callables["place_order"](sku="WH-1000XM5")
    assert callables["place_order"](sku="WH-1000XM5", pawly_approved=True)["status"] == "order_submitted"


def test_validate_skill_rules_and_cli_init_doctor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    @pawly.skill(domain="Ops", description="bad")
    def run() -> dict:
        return {}

    app = pawly.connect(skills=[run], workspace=tmp_path / ".p_bad")
    rules = {issue.rule for issue in app.validate()}
    assert "verb_noun_name" in rules
    assert "clear_description" in rules

    monkeypatch.chdir(tmp_path)
    assert cli_main(["init", str(tmp_path), "--spec", "python", "--workspace", str(tmp_path / ".pw")]) == 0
    assert cli_main(["doctor", "--workspace", str(tmp_path / ".pw")]) == 0
