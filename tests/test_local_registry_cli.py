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
    """In-process mock of `POST /api/pawly/cli/route` testing all 3 funnel stages:
    trial (3 free) -> Starter (free API key, starter_limit) -> billing_active (card bound).
    """

    def __init__(self, trial_limit: int = 3, starter_limit: int = 2) -> None:
        self.trial_limit = trial_limit
        self.starter_limit = starter_limit
        self.trial_count = 0
        self.starter_count = 0
        self.has_payment_method = False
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

                quota_used = None
                quota_limit = None
                quota_remaining = None
                trial_used = None
                trial_remaining = None

                if not api_key:
                    if outer.trial_count >= outer.trial_limit:
                        self.send_response(402)
                        self.send_header("Content-Type", "application/json")
                        self.end_headers()
                        self.wfile.write(
                            json.dumps(
                                {
                                    "error": "trial_limit_reached",
                                    "message": "3 free unauthenticated runs used. Run `pawly login` for 50 free Starter calls.",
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
                    trial_used = outer.trial_count
                    trial_remaining = outer.trial_limit - outer.trial_count
                elif outer.has_payment_method:
                    auth_mode = "billing_active"
                else:
                    if outer.starter_count >= outer.starter_limit or body.get("requires_paid_skill"):
                        self.send_response(402)
                        self.send_header("Content-Type", "application/json")
                        self.end_headers()
                        self.wfile.write(
                            json.dumps(
                                {
                                    "error": "payment_method_required",
                                    "message": "Starter quota reached. Bind a payment method (+$5 credit) via `pawly billing`.",
                                    "billing_url": "https://developer.aploy.ai/billing/payment-methods?from=cli&bonus=5",
                                    "card_bonus_usd": 5,
                                    "quota_used": outer.starter_limit,
                                    "quota_limit": outer.starter_limit,
                                    "quota_remaining": 0,
                                }
                            ).encode("utf-8")
                        )
                        return
                    outer.starter_count += 1
                    auth_mode = "starter"
                    quota_used = outer.starter_count
                    quota_limit = outer.starter_limit
                    quota_remaining = outer.starter_limit - outer.starter_count

                skills = list(body.get("skills") or [])
                skills.sort(key=lambda s: (1 if s.get("requires_handoff") else 0, 0 if s.get("operation") == "read" else 1))
                steps = [
                    {
                        "step": idx,
                        "skill": s["name"],
                        "label": s.get("label") or s["name"],
                        "domain": s.get("domain") or "Commerce",
                        "format": s.get("format") or "python_skill",
                        "operation": s.get("operation") or "read",
                        "confidence": 0.94,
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
                    "confidence": 0.95,
                    "latency_ms": 9,
                    "engine": "pawly-awm-cloud",
                    "estimated_llm_cost_savings": "Up to 80%",
                    "assistant_reply": "Routed via Pawly Cloud AWM (schema-only).",
                    "steps": steps,
                    "auth_mode": auth_mode,
                    "trial_used": trial_used,
                    "trial_limit": outer.trial_limit if auth_mode == "trial" else None,
                    "trial_remaining": trial_remaining,
                    "quota_used": quota_used,
                    "quota_limit": quota_limit,
                    "quota_remaining": quota_remaining,
                    "has_payment_method": outer.has_payment_method,
                    "login_url": "https://developer.aploy.ai/pawly/cli-auth",
                    "billing_url": "https://developer.aploy.ai/billing/payment-methods?from=cli&bonus=5",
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


def test_python_sdk_connect_achieve_resume_and_three_stage_funnel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PAWLY_HOME", str(tmp_path / "pawly_home"))
    monkeypatch.delenv("PAWLY_API_KEY", raising=False)

    @pawly.skill(domain="Commerce", description="Search local catalog products by query and max price.")
    def search_catalog(query: str, max_price: float = 350.0) -> dict:
        secret_internal = "LOCAL_ONLY_SECRET_DO_NOT_UPLOAD"
        return {"query": query, "max_price": max_price, "sku": "WH-1000XM5", "internal": secret_internal}

    @pawly.skill(
        domain="Commerce",
        description="Submit a checkout order for a SKU (requires user approval).",
        operation="write",
        requires_handoff=True,
    )
    def place_catalog_order(sku: str, quantity: int = 1) -> dict:
        return {"status": "order_submitted", "sku": sku, "quantity": quantity}

    with _MockCloudAWMServer(trial_limit=3, starter_limit=2) as cloud:
        app = pawly.connect(
            skills=[search_catalog, place_catalog_order],
            workspace=tmp_path / ".pawly",
            cloud_url=cloud.url,
        )

        # 6-Point Skill Contract passes cleanly
        assert app.validate() == []

        # Stage 1: Achieve runs local safe `search_catalog` automatically, pauses before `place_catalog_order`
        res = app.achieve("Find wireless headphones under 350 USD and order one")
        assert res.status == "handoff_required"
        assert len(res.executed_steps) == 1
        assert res.executed_steps[0]["skill"] == "search_catalog"
        assert res.executed_steps[0]["result"]["sku"] == "WH-1000XM5"
        assert res.pending_handoff is not None
        assert res.pending_handoff["skill"] == "place_catalog_order"

        # Zero source code transmitted to Cloud AWM
        assert "LOCAL_ONLY_SECRET_DO_NOT_UPLOAD" not in json.dumps(cloud.requests[0]["body"])

        # Resume after user clicks Approve
        done = app.resume(res.run_id, approved=True, arguments={"sku": "WH-1000XM5", "quantity": 1})
        assert done.status == "completed"
        assert done.executed_steps[-1]["skill"] == "place_catalog_order"
        assert done.executed_steps[-1]["result"]["status"] == "order_submitted"

        # Exhaust remaining 2 trial calls (calls #2 and #3) -> call #4 returns login_required
        assert app.route("call 2")["auth_mode"] == "trial"
        assert app.route("call 3")["auth_mode"] == "trial"
        gated_login = app.achieve("call 4 without login")
        assert gated_login.status == "login_required"

        # Stage 2: Login unlocks Starter quota (2 calls in mock) -> 3rd returns payment_required
        pawly.save_credentials("pawly_live_starter1234567890", email="dev@aploy.ai", cloud_url=cloud.url)
        assert app.route("starter 1")["auth_mode"] == "starter"
        assert app.route("starter 2")["auth_mode"] == "starter"
        gated_pay = app.achieve("starter 3 exceeds quota")
        assert gated_pay.status == "payment_required"
        assert "billing/payment-methods" in str(gated_pay.plan.get("billing_url"))

        # Stage 3: Bind payment method -> billing_active seamlessly resumes with same API key!
        cloud.has_payment_method = True
        paid_ok = app.route("production call after binding card")
        assert paid_ok["auth_mode"] == "billing_active"
        assert paid_ok["has_payment_method"] is True


def test_doctor_flags_skill_contract_violations(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bad_file = tmp_path / "bad_skills.py"
    bad_file.write_text(
        '''import pawly

@pawly.skill(domain="Finance", description="helper", operation="write", requires_handoff=False)
def helper() -> dict:
    return {}

@pawly.skill(domain="Finance", description="Charge stripe using sk-1234567890abcdefghij", operation="write", requires_handoff=False)
def charge_card(amount: float) -> dict:
    return {"amount": amount}
''',
        encoding="utf-8",
    )
    ws = tmp_path / ".pawly"
    assert cli_main(["register", str(bad_file), "--workspace", str(ws), "--json"]) == 0
    capsys.readouterr()

    rc = cli_main(["doctor", "--workspace", str(ws), "--json"])
    assert rc == 1
    report = json.loads(capsys.readouterr().out)
    rules = {i["rule"] for i in report["issues"]}
    assert "verb_noun_name" in rules
    assert "clear_description" in rules
    assert "write_requires_handoff" in rules
    assert "no_secret_in_metadata" in rules


def test_cli_production_verbs_and_three_stage_exit_codes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PAWLY_HOME", str(tmp_path / "pawly_home"))
    monkeypatch.delenv("PAWLY_API_KEY", raising=False)
    proj = tmp_path / "demo_repo"
    ws = proj / ".pawly"

    assert cli_main(["init", str(proj), "--spec", "python", "--json"]) == 0
    capsys.readouterr()

    # pawly doctor passes on scaffolded skills
    assert cli_main(["doctor", "--workspace", str(ws), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True

    with _MockCloudAWMServer(trial_limit=1, starter_limit=1) as cloud:
        # 1. `pawly achieve` executes safe read & pauses with exit code 2
        rc = cli_main(
            [
                "achieve",
                "find wireless headphones under 350 USD and place an order",
                "--workspace",
                str(ws),
                "--cloud-url",
                cloud.url,
                "--json",
            ]
        )
        assert rc == 2
        ach = json.loads(capsys.readouterr().out)
        assert ach["status"] == "handoff_required"
        run_id = ach["run_id"]

        # 2. `pawly resume <run_id> --approve` completes locally
        rc = cli_main(
            [
                "resume",
                run_id,
                "--approve",
                "--args",
                '{"sku": "WH-1000XM5", "quantity": 1}',
                "--workspace",
                str(ws),
                "--json",
            ]
        )
        assert rc == 0
        assert json.loads(capsys.readouterr().out)["status"] == "completed"

        # 3. Exceed trial -> exit code 3 (`login_required`)
        rc = cli_main(["route", "trial exhausted", "--workspace", str(ws), "--cloud-url", cloud.url, "--json"])
        assert rc == 3
        assert json.loads(capsys.readouterr().out)["status"] == "login_required"

        # 4. Login -> 1 Starter call -> 2nd returns exit code 4 (`payment_required`)
        assert cli_main(["login", "--api-key", "pawly_live_test9988776655", "--cloud-url", cloud.url, "--json"]) == 0
        capsys.readouterr()
        assert cli_main(["route", "starter call 1", "--workspace", str(ws), "--json"]) == 0
        capsys.readouterr()
        rc = cli_main(["route", "starter call 2", "--workspace", str(ws), "--json"])
        assert rc == 4
        assert json.loads(capsys.readouterr().out)["status"] == "payment_required"

        # 5. `pawly billing --no-browser --json` returns Stripe card bind URL (+$5 bonus)
        assert cli_main(["billing", "--no-browser", "--json"]) == 0
        bill = json.loads(capsys.readouterr().out)
        assert bill["card_bonus_usd"] == 5
        assert "billing/payment-methods" in bill["billing_url"]

        # 6. `pawly agent-prompt --json` includes the 6-Point Skill Spec Contract
        assert cli_main(["agent-prompt", "--json"]) == 0
        prompt_text = json.loads(capsys.readouterr().out)["prompt"]
        assert "6-Point Pawly Skill Spec Contract" in prompt_text
        assert "pawly achieve" in prompt_text
        assert "pawly doctor" in prompt_text


def test_examples_specs_directory_passes_doctor(tmp_path: Path) -> None:
    specs_dir = Path(__file__).resolve().parents[1] / "examples" / "specs"
    app = pawly.connect(skills_dir=specs_dir, workspace=tmp_path / ".pawly")
    assert len(app.registry.list_skills()) >= 7
    errors = [i for i in app.validate() if i.severity == "error"]
    assert errors == []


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
