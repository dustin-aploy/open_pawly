from __future__ import annotations

import json
from pathlib import Path
import pytest

import pawly
from pawly.cli import main as cli_main


def test_sdk_decorator_and_local_registry_roundtrip(tmp_path: Path) -> None:
    @pawly.skill(domain="Commerce", description="Search local store products under a budget.")
    def search_catalog(query: str, max_price: float = 200.0) -> dict:
        return {"query": query, "max_price": max_price, "hits": 2}

    @pawly.skill(
        domain="Commerce",
        description="Submit a refund for an order (sensitive write action).",
        operation="write",
        requires_handoff=True,
    )
    def issue_store_refund(order_id: str, amount: float) -> dict:
        return {"refunded": True, "order_id": order_id, "amount": amount}

    ws = tmp_path / ".pawly"
    reg = pawly.LocalRegistry(ws)
    r1 = reg.register_function(search_catalog)
    r2 = reg.register_function(issue_store_refund)

    assert r1.domain == "Commerce"
    assert r1.requires_handoff is False
    assert r2.requires_handoff is True
    assert len(reg.list_skills()) == 2

    plan = reg.try_query("search store products and issue a refund for my order")
    assert plan["status"] == "handoff_required"
    assert 0.45 <= plan["confidence"] <= 0.99
    matched_names = [step["skill"] for step in plan["steps"]]
    assert "search_catalog" in matched_names
    assert "issue_store_refund" in matched_names
    # Safe read runs before handoff write
    assert matched_names.index("search_catalog") < matched_names.index("issue_store_refund")

    # Safe read executes directly
    read_out = reg.run("search_catalog", {"query": "keyboard", "max_price": 150.0})
    assert read_out["status"] == "completed"
    assert read_out["result"]["hits"] == 2

    # Sensitive write pauses without approved=True
    blocked = reg.run("issue_store_refund", {"order_id": "ORD-1", "amount": 49.0}, approved=False)
    assert blocked["status"] == "handoff_required"
    assert blocked["result"] is None

    # Sensitive write runs with approved=True
    allowed = reg.run("issue_store_refund", {"order_id": "ORD-1", "amount": 49.0}, approved=True)
    assert allowed["status"] == "completed"
    assert allowed["result"]["refunded"] is True

    receipts = reg.read_receipts(limit=10)
    assert len(receipts) == 4


def test_register_path_discovers_multi_format_skills(tmp_path: Path) -> None:
    skills_dir = tmp_path / "my_skills"
    skills_dir.mkdir()

    # 1. Python @pawly.skill file
    (skills_dir / "billing.py").write_text(
        '''import pawly

@pawly.skill(domain="Finance")
def fetch_invoice(invoice_id: str) -> dict:
    """Fetch a customer invoice by ID."""
    return {"invoice_id": invoice_id, "paid": True}
''',
        encoding="utf-8",
    )

    # 2. MCP tool JSON
    (skills_dir / "mcp_tools.json").write_text(
        json.dumps(
            {
                "tools": [
                    {
                        "name": "stripe_create_payout",
                        "description": "Transfer payout balance to connected bank account",
                        "inputSchema": {
                            "type": "object",
                            "properties": {"amount": {"type": "number"}},
                            "required": ["amount"],
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    # 3. OpenAPI JSON
    (skills_dir / "orders_openapi.json").write_text(
        json.dumps(
            {
                "openapi": "3.1.0",
                "info": {"title": "Orders API", "version": "1.0.0"},
                "paths": {
                    "/orders/{id}": {
                        "get": {
                            "operationId": "getOrderStatus",
                            "summary": "Check shipment tracking for an order",
                            "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "string"}}],
                        }
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    # 4. SKILL.md
    (skills_dir / "SKILL.md").write_text(
        """# SaaS Renewal Negotiation

## Load When
User asks to negotiate an enterprise SaaS renewal discount before approving the contract.
""",
        encoding="utf-8",
    )

    # 5. Pawprint YAML
    (skills_dir / "policy.pawprint.yaml").write_text(
        """name: cancel_subscription
description: Cancel an active billing subscription permanently
category: Finance
operation: write
require_user_confirmation: true
""",
        encoding="utf-8",
    )

    reg = pawly.LocalRegistry(tmp_path / ".pawly")
    registered = reg.register_path(skills_dir)
    formats = {r.format for r in registered}
    names = {r.name for r in registered}

    assert {"python_skill", "mcp_tool", "openapi_http", "skill_md", "pawprint_yaml"}.issubset(formats)
    assert "fetch_invoice" in names
    assert "stripe_create_payout" in names
    assert "getorderstatus" in names
    assert "cancel_subscription" in names

    # Verify reload from disk persists registry
    reg2 = pawly.LocalRegistry(tmp_path / ".pawly")
    assert len(reg2.list_skills()) == len(registered)
    assert reg2.get("cancel_subscription").requires_handoff is True
    assert reg2.get("stripe_create_payout").requires_handoff is True

    # Verify AST-discovered Python function can be dynamically loaded & executed
    exec_out = reg2.run("fetch_invoice", {"invoice_id": "INV-99"})
    assert exec_out["status"] == "completed"
    assert exec_out["result"] == {"invoice_id": "INV-99", "paid": True}


def test_cli_full_local_workflow(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    proj = tmp_path / "demo_repo"
    ws = proj / ".pawly"

    # 1. pawly init --json
    rc = cli_main(["init", str(proj), "--json"])
    assert rc == 0
    init_data = json.loads(capsys.readouterr().out)
    assert init_data["status"] == "initialized"
    assert init_data["registered_skills"] == 2

    # 2. pawly list --json
    rc = cli_main(["list", "--workspace", str(ws), "--json"])
    assert rc == 0
    list_data = json.loads(capsys.readouterr().out)
    assert list_data["count"] == 2

    # 3. pawly try --json
    rc = cli_main(["try", "find wireless headphones under $350 and place an order", "--workspace", str(ws), "--json"])
    assert rc == 0
    try_data = json.loads(capsys.readouterr().out)
    assert try_data["status"] == "handoff_required"
    assert len(try_data["steps"]) == 2

    # 4. pawly run read skill
    rc = cli_main(
        [
            "run",
            "search_products",
            "--args",
            '{"query": "headphones", "max_price": 350}',
            "--workspace",
            str(ws),
            "--json",
        ]
    )
    assert rc == 0
    run_read = json.loads(capsys.readouterr().out)
    assert run_read["status"] == "completed"
    assert len(run_read["result"]["results"]) == 2

    # 5. pawly run sensitive write without --approve -> exit code 2
    rc = cli_main(
        [
            "run",
            "place_order",
            "--args",
            '{"sku": "WH-1000XM5", "quantity": 1}',
            "--workspace",
            str(ws),
            "--json",
        ]
    )
    assert rc == 2
    run_blocked = json.loads(capsys.readouterr().out)
    assert run_blocked["status"] == "handoff_required"

    # 6. pawly run sensitive write with --approve -> exit code 0
    rc = cli_main(
        [
            "run",
            "place_order",
            "--args",
            '{"sku": "WH-1000XM5", "quantity": 1}',
            "--approve",
            "--workspace",
            str(ws),
            "--json",
        ]
    )
    assert rc == 0
    run_ok = json.loads(capsys.readouterr().out)
    assert run_ok["status"] == "completed"
    assert run_ok["result"]["sku"] == "WH-1000XM5"

    # 7. pawly receipts --json
    rc = cli_main(["receipts", "--workspace", str(ws), "--json"])
    assert rc == 0
    rec_data = json.loads(capsys.readouterr().out)
    assert rec_data["count"] >= 4

    # 8. pawly agent-prompt --json
    rc = cli_main(["agent-prompt", "--json"])
    assert rc == 0
    ap_data = json.loads(capsys.readouterr().out)
    assert "pip install pawly" in ap_data["prompt"]
    assert "pawly register" in ap_data["prompt"]


def test_cli_legacy_agent_mode_remains_compatible(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    card_path = Path(__file__).resolve().parents[1] / "examples" / "agents" / "goal_first_support_agent.yaml"
    if not card_path.exists():
        pytest.skip("example agent card not found")
    audit_log = tmp_path / "legacy.audit.jsonl"
    rc = cli_main(
        [
            "--agent",
            str(card_path),
            "--task",
            "Check customer order status",
            "--action",
            "lookup_order",
            "--confidence",
            "0.92",
            "--audit-log",
            str(audit_log),
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert "agent_id" in out
    assert "audit_log" in out
    assert audit_log.exists()
