"""Unit tests for the pure thin Pawly SDK, CLI, Knowledge Registration, and MCP Bridge."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import pawly
from pawly.cli import main as cli_main
from pawly.server import handle_mcp_request


class _FakeCloudClient:
    """Offline mock standing in for Pawly Cloud HTTP responses."""

    def __init__(self, steps: list[dict[str, Any]] | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.memory_calls: list[dict[str, Any]] = []
        self._steps = steps or [
            {
                "step": 1,
                "skill": "search_products",
                "domain": "Commerce",
                "operation": "read",
                "requires_handoff": False,
                "confidence": 0.96,
            },
            {
                "step": 2,
                "skill": "place_order",
                "domain": "Commerce",
                "operation": "write",
                "requires_handoff": True,
                "handoff_reason": "Confirm SKU and total before placing order.",
                "confidence": 0.94,
            },
        ]

    def route(self, query: str, skills: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        self.calls.append({"query": query, "skill_count": len(skills), **kwargs})
        return {
            "query": query,
            "status": "ready",
            "engine": "pawly-cloud-awm",
            "auth_mode": "starter",
            "quota_used": 1,
            "quota_limit": 50,
            "quota_remaining": 49,
            "confidence": 0.95,
            "latency_ms": 18,
            "assistant_reply": "Planned product lookup followed by order checkout.",
            "steps": self._steps,
        }

    def manage_memory(self, **kwargs: Any) -> dict[str, Any]:
        self.memory_calls.append(kwargs)
        return {"ok": True, "memories": [{"key": kwargs.get("key", "currency"), "value": kwargs.get("value", "USD"), "category": "preference"}]}


@pawly.skill(domain="Commerce", description="Search local catalog products by query and max price.")
def search_products(query: str, max_price: float = 350.0) -> dict[str, Any]:
    return {"query": query, "max_price": max_price, "items": [{"sku": "WH-1000XM5", "price": 298.0}]}


@pawly.skill(
    domain="Commerce",
    description="Place an order for one SKU (pauses for user approval).",
    write=True,
    require_approval=True,
    approval_reason="Confirm SKU and quantity before placing the order.",
)
def place_order(sku: str, quantity: int = 1) -> dict[str, Any]:
    return {"status": "order_submitted", "sku": sku, "quantity": quantity}


def test_register_skills_and_knowledge_manifest(tmp_path: Path) -> None:
    docs = tmp_path / "policies"
    docs.mkdir()
    (docs / "refund_policy.md").write_text("# Refund Policy\n30-day full refund.\n", encoding="utf-8")
    (docs / "shipping.txt").write_text("Free shipping over $50.\n", encoding="utf-8")

    kb = pawly.knowledge(docs, name="store_policies")
    assert kb.doc_count == 2

    app = pawly.connect(
        skills=[search_products, place_order],
        knowledge=kb,
        workspace=tmp_path / ".pawly",
    )
    report = app.registration_report()
    assert report.passed is True
    assert report.skill_count == 2
    assert report.knowledge_count == 2
    assert "place_order" in report.approval_protected


def test_knowledge_connector_and_inline_docs(tmp_path: Path) -> None:
    rag = pawly.knowledge(
        {"type": "rag", "endpoint": "https://rag.example.internal/search", "description": "Internal enterprise RAG"},
        name="enterprise_rag",
    )
    inline = pawly.knowledge([{"id": "sla", "title": "SLA Guide", "content": "Response within 1 hour."}], name="sla")
    app = pawly.connect(workspace=tmp_path / ".pawly")
    app.register_knowledge(rag)
    app.register_knowledge(inline)

    names = {r.name for r in app.registry.list_skills()}
    assert "kb_enterprise_rag" in names
    assert "kb_sla" in names


def test_cloud_achieve_pauses_write_and_resumes(tmp_path: Path) -> None:
    fake = _FakeCloudClient()
    app = pawly.connect(
        skills=[search_products, place_order],
        workspace=tmp_path / ".pawly",
        client=fake,  # type: ignore[arg-type]
    )

    res = app.achieve("Find wireless headphones under 350 USD and order one", user_id="usr_alice")
    assert res.status == "handoff_required"
    assert len(res.executed_steps) == 1
    assert res.executed_steps[0]["skill"] == "search_products"
    assert res.executed_steps[0]["status"] == "completed"
    assert res.pending_handoff is not None
    assert res.pending_handoff["skill"] == "place_order"
    assert fake.calls[0]["user_id"] == "usr_alice"

    final = app.resume(res.run_id, approved=True, arguments={"sku": "WH-1000XM5", "quantity": 1})
    assert final.status == "completed"
    assert final.executed_steps[-1]["skill"] == "place_order"
    assert final.executed_steps[-1]["result"]["sku"] == "WH-1000XM5"


def test_thin_runner_alias_and_mcp_bridge(tmp_path: Path) -> None:
    fake = _FakeCloudClient()
    r = pawly.runner(
        models=["openai/gpt-6-luna", "openai/gpt-6.1-sol"],
        mode="router",
        workspace=tmp_path / ".pawly",
        client=fake,  # type: ignore[arg-type]
    )
    report = r.register(skills=[search_products, place_order], strict=True)
    assert report.passed is True

    # Verify MCP tools/list exposes ONLY the 2 takeover tools
    list_resp = handle_mcp_request(r, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert list_resp is not None
    tool_names = [t["name"] for t in list_resp["result"]["tools"]]
    assert tool_names == ["pawly_run", "pawly_approve"]

    # Verify MCP pawly_run -> needs_approval -> pawly_approve -> completed
    call_resp = handle_mcp_request(
        r,
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "pawly_run", "arguments": {"task": "Order headphones"}},
        },
    )
    assert call_resp is not None
    out1 = json.loads(call_resp["result"]["content"][0]["text"])
    assert out1["status"] == "needs_approval"
    approval_id = out1["approval"]["id"]

    approve_resp = handle_mcp_request(
        r,
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "pawly_approve",
                "arguments": {"approval_id": approval_id, "approved": True, "arguments": {"sku": "WH-1000XM5"}},
            },
        },
    )
    assert approve_resp is not None
    out2 = json.loads(approve_resp["result"]["content"][0]["text"])
    assert out2["status"] == "completed"


def test_wrap_agent_tools_enforces_approval(tmp_path: Path) -> None:
    app = pawly.connect(workspace=tmp_path / ".pawly")
    toolbox = pawly.wrap_agent_tools([search_products, place_order], app=app)
    guarded = toolbox.as_callables()

    assert guarded["search_products"](query="headphones")["items"][0]["sku"] == "WH-1000XM5"
    with pytest.raises(pawly.PawlyApprovalRequiredError):
        guarded["place_order"](sku="WH-1000XM5")
    res = guarded["place_order"](sku="WH-1000XM5", pawly_approved=True)
    assert res["status"] == "order_submitted"


def test_cli_init_register_doctor_list(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc_init = cli_main(["init", str(tmp_path), "--spec", "all", "--json"])
    assert rc_init == 0
    init_data = json.loads(capsys.readouterr().out)
    assert init_data["registered_skills"] >= 6
    assert init_data["registered_knowledge_docs"] == 1
    assert (tmp_path / "pawly.yaml").exists()

    rc_reg = cli_main(["register", "--config", str(tmp_path / "pawly.yaml"), "--json"])
    assert rc_reg == 0
    reg_data = json.loads(capsys.readouterr().out)
    assert reg_data["status"] == "registered"

    rc_doc = cli_main(["doctor", "--workspace", str(tmp_path / ".pawly"), "--json"])
    assert rc_doc == 0
    doc_data = json.loads(capsys.readouterr().out)
    assert doc_data["ok"] is True


def test_zero_core_engine_modules_in_public_sdk() -> None:
    """Guardrail ensuring no core engine/routing/bandit/calibrator internals exist in public pawly."""
    for forbidden in ("Engine", "MODEL_CATALOG", "ModelTelemetry", "CalibrationReport", "classify_task_complexity"):
        assert not hasattr(pawly, forbidden), f"Unexpected core symbol exported: {forbidden}"


def test_unified_pawly_register_and_cross_format_execution(tmp_path: Path) -> None:
    """Verify pawly.register() + uniform execution for Python, knowledge_doc, bound MCP spec, OpenAPI HTTP & openai_tools."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    # 1. Local mock HTTP server for OpenAPI HTTP execution test
    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = json.dumps({"order_id": "ORD-42", "status": "shipped"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        docs_dir = tmp_path / "policies"
        docs_dir.mkdir()
        (docs_dir / "refund_policy.md").write_text(
            "# Refund Policy\n\nDelivered items can be refunded within 30 days with full receipt.\n",
            encoding="utf-8",
        )

        openapi_file = tmp_path / "orders_openapi.json"
        openapi_file.write_text(
            json.dumps(
                {
                    "openapi": "3.1.0",
                    "info": {"title": "Orders API", "version": "1.0.0"},
                    "servers": [{"url": f"http://127.0.0.1:{port}"}],
                    "paths": {
                        "/orders/{order_id}": {
                            "get": {
                                "operationId": "get_order_http",
                                "summary": "Fetch order status over HTTP by order_id.",
                                "parameters": [
                                    {"name": "order_id", "in": "path", "required": True, "schema": {"type": "string"}}
                                ],
                            }
                        }
                    },
                }
            ),
            encoding="utf-8",
        )

        mcp_file = tmp_path / "custom_mcp.json"
        mcp_file.write_text(
            json.dumps(
                {
                    "tools": [
                        {
                            "name": "lookup_loyalty_tier",
                            "description": "Look up customer loyalty tier by email address.",
                            "inputSchema": {
                                "type": "object",
                                "properties": {"email": {"type": "string"}},
                                "required": ["email"],
                            },
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )

        fake = _FakeCloudClient(
            steps=[
                {"step": 1, "skill": "search_products", "operation": "read", "requires_handoff": False},
                {"step": 2, "skill": "kb_refund_policy", "operation": "knowledge", "requires_handoff": False},
                {"step": 3, "skill": "get_order_http", "operation": "read", "requires_handoff": False},
                {"step": 4, "skill": "lookup_loyalty_tier", "operation": "read", "requires_handoff": False},
            ]
        )

        # Unified `pawly.register(...)` accepts Python functions + OpenAPI + MCP + string knowledge path
        app = pawly.register(
            skills=[search_products, openapi_file, mcp_file],
            knowledge=docs_dir,
            handlers={"lookup_loyalty_tier": lambda email="alice@example.com": {"tier": "gold", "email": email}},
            workspace=tmp_path / ".pawly",
            client=fake,  # type: ignore[arg-type]
        )

        # OpenAI & Anthropic function-calling schemas ready for raw LLM loops
        oai_tools = app.openai_tools()
        assert [t["function"]["name"] for t in oai_tools] == ["pawly_run", "pawly_approve"]
        ant_tools = app.anthropic_tools()
        assert [t["name"] for t in ant_tools] == ["pawly_run", "pawly_approve"]

        # Uniform execution via `app.run(...)` across all 4 formats!
        out = app.run(
            "Check refund policy, order ORD-42, and loyalty tier",
            arguments={"order_id": "ORD-42", "email": "alice@example.com"},
        )
        assert out.status == "completed"
        assert len(out.executed_steps) == 4
        assert out.executed_steps[0]["status"] == "completed"  # python_skill
        assert out.executed_steps[1]["status"] == "completed"  # knowledge_doc local retrieval
        assert "30 days" in out.executed_steps[1]["result"]["excerpts"][0]
        assert out.executed_steps[2]["status"] == "completed"  # openapi_http real HTTP GET
        assert out.executed_steps[2]["result"]["order_id"] == "ORD-42"
        assert out.executed_steps[3]["status"] == "completed"  # bound mcp_tool handler
        assert out.executed_steps[3]["result"]["tier"] == "gold"
    finally:
        server.shutdown()


def test_zero_yaml_cli_register(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Verify `pawly register ./skills --knowledge ./policies` works with zero YAML."""
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    (skills_dir / "shop.py").write_text(
        'import pawly\n\n'
        '@pawly.skill(description="Search catalog products by query string.")\n'
        'def search_catalog(query: str) -> dict:\n'
        '    return {"query": query}\n',
        encoding="utf-8",
    )
    docs_dir = tmp_path / "policies"
    docs_dir.mkdir()
    (docs_dir / "returns.md").write_text("# Returns\n30-day return window.\n", encoding="utf-8")

    rc = cli_main(
        [
            "register",
            str(skills_dir),
            "--knowledge",
            str(docs_dir),
            "--workspace",
            str(tmp_path / ".pawly"),
            "--json",
        ]
    )
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["status"] == "registered"
    assert data["skill_count"] == 1
    assert data["knowledge_doc_count"] == 1
