from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import threading
from typing import Any
import pytest

import pawly
from pawly.cli import main as cli_main


class _MockCloudAWMServer:
    """In-process mock of `POST /api/pawly/cli/route` verifying schema-only payloads & 3-run trial gate."""

    def __init__(self, trial_limit: int = 3) -> None:
        self.trial_limit = trial_limit
        self.trial_count = 0
        self.requests: list[dict[str, Any]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf-8")
                body = json.loads(raw)
                auth_header = self.headers.get("Authorization") or ""
                api_key = self.headers.get("X-Pawly-Key") or (
                    auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else ""
                )
                outer.requests.append({"path": self.path, "api_key": api_key, "body": body})

                if not api_key:
                    if outer.trial_count >= outer.trial_limit:
                        self.send_response(402)
                        self.send_header("Content-Type", "application/json")
                        self.end_headers()
                        self.wfile.write(
                            json.dumps(
                                {
                                    "error": "trial_limit_reached",
                                    "message": "You've used all 3 free Pawly Cloud AWM trial runs. Run `pawly login`.",
                                    "login_url": "https://developer.aploy.ai/pawly/cli-auth",
                                    "trial_used": outer.trial_limit,
                                    "trial_limit": outer.trial_limit,
                                    "trial_remaining": 0,
                                }
                            ).encode("utf-8")
                        )
                        return
                    outer.trial_count += 1
                    auth_mode = "trial"
                    trial_used: int | None = outer.trial_count
                    trial_remaining: int | None = outer.trial_limit - outer.trial_count
                else:
                    auth_mode = "api_key"
                    trial_used = None
                    trial_remaining = None

                skills = list(body.get("skills") or [])
                # Sort reads before handoff writes just like production AWM
                skills.sort(key=lambda s: (1 if s.get("requires_handoff") else 0, 0 if s.get("operation") == "read" else 1))
                steps = [
                    {
                        "step": idx,
                        "skill": s["name"],
                        "label": s.get("label") or s["name"],
                        "domain": s.get("domain") or "Commerce",
                        "format": s.get("format") or "python_skill",
                        "operation": s.get("operation") or "read",
                        "confidence": 0.91,
                        "requires_handoff": bool(s.get("requires_handoff")),
                        "handoff_reason": s.get("handoff_reason"),
                        "source": "local_skill",
                    }
                    for idx, s in enumerate(skills[: body.get("limit", 5)], start=1)
                ]
                has_handoff = any(st["requires_handoff"] for st in steps)
                resp = {
                    "query": body.get("query", ""),
                    "status": "handoff_required" if has_handoff else "ready",
                    "confidence": 0.94,
                    "latency_ms": 8,
                    "engine": "pawly-awm-cloud",
                    "estimated_llm_cost_savings": "Up to 80%",
                    "assistant_reply": "Routed via Pawly Cloud AWM (schema-only).",
                    "steps": steps,
                    "auth_mode": auth_mode,
                    "trial_used": trial_used,
                    "trial_limit": outer.trial_limit if auth_mode == "trial" else None,
                    "trial_remaining": trial_remaining,
                    "login_url": "https://developer.aploy.ai/pawly/cli-auth",
                    "schema_only_privacy": True,
                }
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(resp).encode("utf-8"))

        self._server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> "_MockCloudAWMServer":
        self._thread.start()
        return self

    def __exit__(self, *_: Any) -> None:
        self._server.shutdown()
        self._server.server_close()


def test_sdk_cloud_brain_local_hands_and_trial_to_login_funnel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PAWLY_HOME", str(tmp_path / "pawly_home"))
    monkeypatch.delenv("PAWLY_API_KEY", raising=False)

    @pawly.skill(domain="Commerce", description="Search local store products under a budget.")
    def search_catalog(query: str, max_price: float = 200.0) -> dict:
        secret_internal_marker = "NEVER_LEAVE_LOCAL_MACHINE"
        return {"query": query, "max_price": max_price, "hits": 2, "tag": secret_internal_marker}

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
    assert r2.requires_handoff is True

    with _MockCloudAWMServer(trial_limit=3) as cloud:
        # 3 free trial calls succeed with zero API key
        for expected_rem in (2, 1, 0):
            plan = reg.try_query("search store products and refund my order", cloud_url=cloud.url)
            assert plan["status"] == "handoff_required"
            assert plan["auth_mode"] == "trial"
            assert plan["trial_remaining"] == expected_rem
            assert plan["steps"][0]["skill"] == "search_catalog"
            assert plan["steps"][1]["skill"] == "issue_store_refund"

        # Verify ZERO source code was ever transmitted to Cloud AWM
        sent_raw = json.dumps(cloud.requests[0]["body"])
        assert "NEVER_LEAVE_LOCAL_MACHINE" not in sent_raw
        assert "def search_catalog" not in sent_raw

        # 4th unauthenticated call returns login_required cleanly
        gated = reg.try_query("search store products again", cloud_url=cloud.url)
        assert gated["status"] == "login_required"
        assert gated["error"] == "trial_limit_reached"
        assert "cli-auth" in gated["login_url"]

        # Saving an API key unlocks authenticated Cloud AWM calls immediately
        pawly.save_credentials("pawly_live_testkey1234567890", email="dev@aploy.ai", cloud_url=cloud.url)
        authed = reg.try_query("search store products after login", cloud_url=cloud.url)
        assert authed["status"] == "handoff_required"
        assert authed["auth_mode"] == "api_key"

    # Local execution stays 100% local under handoff boundaries
    read_out = reg.run("search_catalog", {"query": "keyboard", "max_price": 150.0})
    assert read_out["status"] == "completed"
    assert read_out["result"]["hits"] == 2

    blocked = reg.run("issue_store_refund", {"order_id": "ORD-1", "amount": 49.0}, approved=False)
    assert blocked["status"] == "handoff_required"

    allowed = reg.run("issue_store_refund", {"order_id": "ORD-1", "amount": 49.0}, approved=True)
    assert allowed["status"] == "completed"
    assert allowed["result"]["refunded"] is True


def test_examples_specs_directory_registers_all_five_formats(tmp_path: Path) -> None:
    specs_dir = Path(__file__).resolve().parents[1] / "examples" / "specs"
    assert specs_dir.exists()
    reg = pawly.LocalRegistry(tmp_path / ".pawly")
    registered = reg.register_path(specs_dir)
    formats = {r.format for r in registered}
    assert {"python_skill", "mcp_tool", "openapi_http", "skill_md", "pawprint_yaml"}.issubset(formats)
    assert len(registered) >= 7


def test_cli_full_cloud_brain_local_hands_workflow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PAWLY_HOME", str(tmp_path / "pawly_home"))
    monkeypatch.delenv("PAWLY_API_KEY", raising=False)
    proj = tmp_path / "demo_repo"
    ws = proj / ".pawly"

    # 1. pawly init --spec all --json scaffolds all 5 multi-spec files
    rc = cli_main(["init", str(proj), "--spec", "all", "--json"])
    assert rc == 0
    init_data = json.loads(capsys.readouterr().out)
    assert init_data["status"] == "initialized"
    assert init_data["registered_skills"] >= 6

    # 2. pawly whoami before login
    rc = cli_main(["whoami", "--json"])
    assert rc == 0
    who_before = json.loads(capsys.readouterr().out)
    assert who_before["authenticated"] is False

    with _MockCloudAWMServer(trial_limit=3) as cloud:
        # 3. 3 free trial calls via Cloud AWM
        for _ in range(3):
            rc = cli_main(
                [
                    "try",
                    "find wireless headphones under 350 USD and place an order",
                    "--workspace",
                    str(ws),
                    "--cloud-url",
                    cloud.url,
                    "--json",
                ]
            )
            assert rc == 0
            try_data = json.loads(capsys.readouterr().out)
            assert try_data["auth_mode"] == "trial"

        # 4. 4th call returns exit code 3 (login_required)
        rc = cli_main(
            [
                "try",
                "find headphones again",
                "--workspace",
                str(ws),
                "--cloud-url",
                cloud.url,
                "--json",
            ]
        )
        assert rc == 3
        gated_data = json.loads(capsys.readouterr().out)
        assert gated_data["status"] == "login_required"

        # 5. pawly login --api-key unlocks cloud routing
        rc = cli_main(["login", "--api-key", "pawly_live_cli9876543210", "--cloud-url", cloud.url, "--json"])
        assert rc == 0
        login_data = json.loads(capsys.readouterr().out)
        assert login_data["status"] == "authenticated"

        rc = cli_main(["whoami", "--json"])
        assert rc == 0
        assert json.loads(capsys.readouterr().out)["authenticated"] is True

        rc = cli_main(
            [
                "try",
                "find headphones after login",
                "--workspace",
                str(ws),
                "--json",
            ]
        )
        assert rc == 0
        authed_data = json.loads(capsys.readouterr().out)
        assert authed_data["auth_mode"] == "api_key"

    # 6. Local execution + safety gate + receipts + logout
    rc = cli_main(
        ["run", "search_products", "--args", '{"query": "headphones", "max_price": 350}', "--workspace", str(ws), "--json"]
    )
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["status"] == "completed"

    rc = cli_main(["run", "place_order", "--args", '{"sku": "WH-1000XM5", "quantity": 1}', "--workspace", str(ws), "--json"])
    assert rc == 2
    assert json.loads(capsys.readouterr().out)["status"] == "handoff_required"

    rc = cli_main(
        ["run", "place_order", "--args", '{"sku": "WH-1000XM5", "quantity": 1}', "--approve", "--workspace", str(ws), "--json"]
    )
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["status"] == "completed"

    rc = cli_main(["receipts", "--workspace", str(ws), "--json"])
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["count"] >= 5

    rc = cli_main(["logout", "--json"])
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["removed"] is True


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
