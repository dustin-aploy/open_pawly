from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

from pawly import __version__
from pawly.cloud_client import (
    CloudAWMError,
    clear_credentials,
    credentials_file_path,
    load_credentials,
    mask_api_key,
    resolve_api_key,
    resolve_cloud_url,
    run_browser_login,
    save_credentials,
)
from pawly.decision_engine import DecisionEngine
from pawly.local_registry import LocalRegistry
from pawly.validator.validator import SchemaValidationError

DEFAULT_AUDIT_LOG = "pawly.audit.jsonl"
DEFAULT_WORKSPACE = ".pawly"

_SUBCOMMANDS = frozenset({"init", "login", "logout", "whoami", "register", "list", "try", "run", "receipts", "agent-prompt"})

_SPEC_TEMPLATES: dict[str, tuple[str, str]] = {
    "python": (
        "example_shop_skill.py",
        '''"""Sample local Pawly skills (Cloud Brain, Local Hands — zero source upload)."""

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
    description="Apply a discount coupon or place a checkout order (pauses for user approval).",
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
''',
    ),
    "mcp": (
        "stripe_mcp_tools.json",
        json.dumps(
            {
                "tools": [
                    {
                        "name": "stripe_list_invoices",
                        "description": "Read recent customer billing invoices and payment status from Stripe",
                        "inputSchema": {
                            "type": "object",
                            "properties": {"customer_id": {"type": "string"}},
                            "required": ["customer_id"],
                        },
                    },
                    {
                        "name": "stripe_issue_refund",
                        "description": "Issue a refund for a Stripe charge (irreversible financial write action)",
                        "inputSchema": {
                            "type": "object",
                            "properties": {"charge_id": {"type": "string"}, "amount_cents": {"type": "integer"}},
                            "required": ["charge_id"],
                        },
                    },
                ]
            },
            indent=2,
        )
        + "\n",
    ),
    "openapi": (
        "orders_openapi.json",
        json.dumps(
            {
                "openapi": "3.1.0",
                "info": {"title": "Store Orders API", "version": "1.0.0"},
                "paths": {
                    "/v1/orders/{order_id}/tracking": {
                        "get": {
                            "operationId": "track_order_shipment",
                            "summary": "Check live carrier tracking and delivery ETA for an order",
                            "parameters": [{"name": "order_id", "in": "path", "required": True, "schema": {"type": "string"}}],
                        }
                    }
                },
            },
            indent=2,
        )
        + "\n",
    ),
    "skill_md": (
        "SKILL.md",
        """---
name: saas_renewal_negotiator
category: Finance
---

# SaaS Renewal Negotiator

## Load When
User wants to audit an enterprise SaaS renewal and negotiate a contract discount before approving.
""",
    ),
    "pawprint": (
        "payout_guardrail.pawprint.yaml",
        """name: approve_wire_payout
description: Initiate a bank wire payout to an external vendor account
category: Finance
operation: write
require_user_confirmation: true
inputs:
  - name: vendor_id
  - name: amount_usd
""",
    ),
}

_AGENT_PROMPT_TEMPLATE = """You are working inside a developer repository using Open Pawly (Cloud Brain, Local Hands — zero source upload).
Follow these exact commands to connect the developer's local specs to Pawly Cloud AWM without uploading any source code or secrets:

1. Ensure the latest CLI & SDK are installed:
   pip install -U pawly

2. Initialize a local .pawly workspace (use --spec all for Python, MCP, OpenAPI, SKILL.md, and Pawprint YAML examples):
   pawly init --spec all

3. Register the developer's own local skills/specs folder (zero source upload):
   pawly register ./skills --json

4. Route a natural-language goal using Pawly Cloud AWM (3 free trial calls included; sends ONLY lightweight tool schemas):
   pawly try "find wireless headphones under 350 USD and place an order" --json
   (If status is "login_required", ask the developer to run `pawly login` once to claim a free API key in 3 seconds.)

5. Execute a local Python skill handler under Pawly's local safety boundary (sensitive writes require --approve):
   pawly run search_products --args '{"query": "headphones", "max_price": 350}' --json
   pawly run place_order --args '{"sku": "WH-1000XM5", "quantity": 1}' --approve --json

6. Inspect local audit receipts:
   pawly receipts --limit 10 --json

All handler source code, production credentials, and receipts stay 100% local on disk."""


def _build_legacy_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pawly", description="Aploy Pawly execution-boundary controller CLI")
    parser.add_argument("--agent", required=True, help="Path to a Pawprint worker card")
    parser.add_argument("--task", required=True, help="Task description to evaluate")
    parser.add_argument("--action", required=True, help="Action name to evaluate")
    parser.add_argument("--confidence", required=True, type=float, help="Model confidence in the proposed action")
    parser.add_argument("--audit-log", default=DEFAULT_AUDIT_LOG, help="JSONL audit log path (defaults to ./pawly.audit.jsonl)")
    parser.add_argument("--report", action="store_true", help="Print a report after evaluation")
    return parser


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pawly",
        description="Open Pawly CLI — Cloud Brain (Pawly AWM), Local Hands (multi-spec local execution, zero source upload).",
    )
    parser.add_argument("-V", "--version", action="version", version=f"pawly {__version__}")

    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")

    # pawly init
    p_init = subparsers.add_parser("init", help="Initialize .pawly/ and scaffold local skill spec template(s)")
    p_init.add_argument("directory", nargs="?", default=".", help="Project root directory (default: current directory)")
    p_init.add_argument(
        "--spec",
        choices=["python", "mcp", "openapi", "skill_md", "pawprint", "all"],
        default="python",
        help="Spec template(s) to scaffold into skills/ (default: python)",
    )
    p_init.add_argument("--workspace", default=None, help="Override local registry directory (default: <dir>/.pawly)")
    p_init.add_argument("--no-example", action="store_true", help="Skip creating starter skill spec files")
    p_init.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly login
    p_login = subparsers.add_parser("login", help="Connect to Pawly Cloud AWM with a free API key (1-click browser auth or --api-key)")
    p_login.add_argument("--api-key", default=None, help="Save an existing Pawly Cloud API key directly without opening a browser")
    p_login.add_argument("--cloud-url", default=None, help="Override Pawly Cloud URL (default: https://developer.aploy.ai)")
    p_login.add_argument("--no-browser", action="store_true", help="Print authorization URL instead of launching a browser automatically")
    p_login.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly logout
    p_logout = subparsers.add_parser("logout", help="Remove saved Pawly Cloud API key from ~/.pawly/credentials.json")
    p_logout.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly whoami
    p_who = subparsers.add_parser("whoami", help="Show current Pawly Cloud authentication status and endpoint")
    p_who.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly register
    p_reg = subparsers.add_parser(
        "register",
        help="Parse & register local Python (@pawly.skill), MCP, OpenAPI, SKILL.md, or Pawprint YAML specs locally",
    )
    p_reg.add_argument("path", help="File or directory containing local skill specs")
    p_reg.add_argument("--workspace", default=DEFAULT_WORKSPACE, help="Local registry directory (default: .pawly)")
    p_reg.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly list
    p_list = subparsers.add_parser("list", help="List locally registered skill specs")
    p_list.add_argument("--domain", default=None, help="Filter by domain (e.g. Commerce, Finance, Developer)")
    p_list.add_argument("--workspace", default=DEFAULT_WORKSPACE, help="Local registry directory (default: .pawly)")
    p_list.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly try
    p_try = subparsers.add_parser(
        "try",
        help="Route a natural-language goal using Pawly Cloud AWM (schema-only, 3 free trial calls -> pawly login)",
    )
    p_try.add_argument("query", help="Natural-language user goal to route")
    p_try.add_argument("--domain", default=None, help="Optional domain hint (e.g. Commerce, Finance)")
    p_try.add_argument("--limit", type=int, default=5, help="Max matched steps (default: 5)")
    p_try.add_argument("--api-key", default=None, help="Optional explicit Pawly Cloud API key")
    p_try.add_argument("--cloud-url", default=None, help="Optional override Pawly Cloud URL")
    p_try.add_argument("--workspace", default=DEFAULT_WORKSPACE, help="Local registry directory (default: .pawly)")
    p_try.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly run
    p_run = subparsers.add_parser("run", help="Execute a registered local Python skill under Pawly safety boundaries")
    p_run.add_argument("skill_name", help="Registered skill name to execute")
    p_run.add_argument("--args", default="{}", help='JSON object of keyword arguments (e.g. \'{"query": "headphones"}\')')
    p_run.add_argument("--approve", action="store_true", help="Explicitly approve sensitive write actions")
    p_run.add_argument("--workspace", default=DEFAULT_WORKSPACE, help="Local registry directory (default: .pawly)")
    p_run.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly receipts
    p_rec = subparsers.add_parser("receipts", help="Inspect recent local routing & execution receipts")
    p_rec.add_argument("--limit", type=int, default=10, help="Number of recent receipts to display (default: 10)")
    p_rec.add_argument("--workspace", default=DEFAULT_WORKSPACE, help="Local registry directory (default: .pawly)")
    p_rec.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly agent-prompt
    p_ap = subparsers.add_parser("agent-prompt", help="Print a ready-to-paste setup prompt for AI coding agents")
    p_ap.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    return parser


def _emit(payload: dict[str, Any] | list[Any], *, as_json: bool, human_lines: list[str]) -> None:
    if as_json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print("\n".join(human_lines))


def _cmd_init(args: argparse.Namespace) -> int:
    root = Path(args.directory).resolve()
    root.mkdir(parents=True, exist_ok=True)
    ws_dir = Path(args.workspace).resolve() if args.workspace else (root / DEFAULT_WORKSPACE)
    registry = LocalRegistry(ws_dir)
    created: list[str] = []

    if not ws_dir.exists():
        ws_dir.mkdir(parents=True, exist_ok=True)
    if not registry.registry_path.exists():
        registry._save()
        created.append(str(registry.registry_path))

    registered_count = 0
    if not args.no_example:
        skills_dir = root / "skills"
        skills_dir.mkdir(parents=True, exist_ok=True)
        selected_specs = list(_SPEC_TEMPLATES.keys()) if args.spec == "all" else [args.spec]
        for spec_key in selected_specs:
            filename, body = _SPEC_TEMPLATES[spec_key]
            target_file = skills_dir / filename
            if not target_file.exists():
                target_file.write_text(body, encoding="utf-8")
                created.append(str(target_file))
            recs = registry.register_path(target_file)
            registered_count += len(recs)

    payload = {
        "status": "initialized",
        "workspace": str(ws_dir),
        "spec": args.spec,
        "created": created,
        "registered_skills": registered_count,
        "next_steps": [
            "pawly list",
            'pawly try "find wireless headphones under 350 USD and place an order"',
            "pawly login",
        ],
    }
    lines = [
        f"Initialized Open Pawly workspace at {ws_dir} (spec: {args.spec})",
        f"Registered {registered_count} local skill spec(s) (zero source upload).",
    ]
    if created:
        lines.append("Created:")
        lines.extend(f"  - {p}" for p in created)
    lines.append("Next (3 free Pawly Cloud AWM trial runs included, no API key needed):")
    lines.append('  pawly try "find wireless headphones under 350 USD and place an order"')
    _emit(payload, as_json=args.json, human_lines=lines)
    return 0


def _cmd_login(args: argparse.Namespace) -> int:
    cloud_url = resolve_cloud_url(args.cloud_url)
    if args.api_key:
        clean_key = args.api_key.strip()
        cred_path = save_credentials(clean_key, cloud_url=cloud_url)
        payload = {
            "status": "authenticated",
            "api_key_masked": mask_api_key(clean_key),
            "cloud_url": cloud_url,
            "credentials_path": str(cred_path),
        }
        lines = [
            f"Saved Pawly Cloud API key ({payload['api_key_masked']}) to {cred_path}",
            f"Connected endpoint: {cloud_url}",
        ]
        _emit(payload, as_json=args.json, human_lines=lines)
        return 0

    def _announce(url: str) -> None:
        if not args.json:
            print("Opening browser to authorize Open Pawly CLI (free Pawly Cloud API key)...")
            print(f"If your browser does not open automatically, visit:\n  {url}\n")

    result = run_browser_login(
        cloud_url=cloud_url,
        open_browser=not args.no_browser,
        on_url_ready=_announce,
    )
    lines = [
        f"Authorized! Saved Pawly Cloud API key ({result['api_key_masked']}) to {result['credentials_path']}",
        f"Project: {result.get('project') or 'Open Pawly CLI'} · Cloud: {result['cloud_url']}",
        'Try now: pawly try "find wireless headphones under 350 USD and place an order"',
    ]
    _emit(result, as_json=args.json, human_lines=lines)
    return 0


def _cmd_logout(args: argparse.Namespace) -> int:
    removed = clear_credentials()
    payload = {
        "status": "logged_out",
        "removed": removed,
        "credentials_path": str(credentials_file_path()),
    }
    lines = [
        "Removed saved Pawly Cloud credentials." if removed else "No saved Pawly Cloud credentials found.",
    ]
    _emit(payload, as_json=args.json, human_lines=lines)
    return 0


def _cmd_whoami(args: argparse.Namespace) -> int:
    key, source = resolve_api_key()
    creds = load_credentials()
    cloud_url = resolve_cloud_url()
    payload = {
        "authenticated": bool(key),
        "source": source,
        "api_key_masked": mask_api_key(key) if key else None,
        "email": creds.get("email"),
        "project": creds.get("project"),
        "cloud_url": cloud_url,
        "credentials_path": str(credentials_file_path()),
    }
    if key:
        lines = [
            f"Authenticated to Pawly Cloud AWM ({cloud_url})",
            f"  API key: {payload['api_key_masked']} (source: {source})",
        ]
        if creds.get("email"):
            lines.append(f"  Account: {creds['email']}")
        if creds.get("project"):
            lines.append(f"  Project: {creds['project']}")
    else:
        lines = [
            f"Not logged in (using 3 free anonymous Pawly Cloud AWM trial runs at {cloud_url}).",
            "Run `pawly login` (free, 3 seconds) to save your API key locally.",
        ]
    _emit(payload, as_json=args.json, human_lines=lines)
    return 0


def _cmd_register(args: argparse.Namespace) -> int:
    registry = LocalRegistry(args.workspace)
    records = registry.register_path(args.path)
    payload = {
        "status": "registered",
        "workspace": str(registry.workspace_dir.resolve()),
        "count": len(records),
        "skills": [r.to_dict() for r in records],
    }
    if not records:
        lines = [f"No supported skill specs discovered under {args.path}."]
    else:
        lines = [f"Registered {len(records)} local skill spec(s) into {registry.registry_path} (zero source upload):"]
        for rec in records:
            gate = "handoff" if rec.requires_handoff else rec.operation
            lines.append(f"  - {rec.name} [{rec.domain} · {rec.format} · {gate}] — {rec.description}")
    _emit(payload, as_json=args.json, human_lines=lines)
    return 0


def _cmd_list(args: argparse.Namespace) -> int:
    registry = LocalRegistry(args.workspace)
    records = registry.list_skills(domain=args.domain)
    payload = {
        "workspace": str(registry.workspace_dir.resolve()),
        "count": len(records),
        "skills": [r.to_dict() for r in records],
    }
    if not records:
        lines = ["No local skill specs registered. Run `pawly init --spec all` or `pawly register <path>`."]
    else:
        lines = [f"Local skill specs ({len(records)}):"]
        for rec in records:
            gate = "pauses for approval" if rec.requires_handoff else rec.operation
            lines.append(f"  - {rec.name} ({rec.domain} · {rec.format} · {gate})")
            if rec.description:
                lines.append(f"      {rec.description}")
    _emit(payload, as_json=args.json, human_lines=lines)
    return 0


def _cmd_try(args: argparse.Namespace) -> int:
    registry = LocalRegistry(args.workspace)
    result = registry.try_query(
        args.query,
        limit=args.limit,
        domain=args.domain,
        api_key=args.api_key,
        cloud_url=args.cloud_url,
    )
    if result.get("status") == "login_required":
        lines = [
            "Free Pawly Cloud AWM trial complete (3/3 used).",
            "Claim your free Pawly Cloud API key in 3 seconds:",
            "  pawly login",
            f"Or visit: {result.get('login_url')}",
        ]
        _emit(result, as_json=args.json, human_lines=lines)
        return 3

    pct = round(float(result.get("confidence") or 0.0) * 100)
    status = str(result.get("status") or "ready")
    auth_mode = str(result.get("auth_mode") or "trial")
    savings = str(result.get("estimated_llm_cost_savings") or "Up to 80%")
    mode_banner = (
        f"Pawly Cloud AWM (free trial {result.get('trial_used')}/{result.get('trial_limit')} · {result.get('trial_remaining')} left)"
        if auth_mode == "trial"
        else "Pawly Cloud AWM (authenticated · schema-only)"
    )

    lines = [
        f"Goal: {result['query']}",
        f"Engine: {mode_banner} | Status: {status} | Confidence: {pct}% | Latency: {result['latency_ms']} ms | Est. LLM savings: {savings}",
    ]
    if result.get("assistant_reply"):
        lines.append(f"Summary: {result['assistant_reply']}")

    steps = result.get("steps") or []
    if not steps:
        lines.append(result.get("message") or "No matching actions found.")
    else:
        lines.append("Matched plan:")
        for step in steps:
            flag = " [PAUSES FOR APPROVAL]" if step.get("requires_handoff") else ""
            src_tag = "local" if step.get("source") == "local_skill" else "cloud AWM"
            lines.append(
                f"  {step['step']}. {step['skill']} ({step['domain']} · {step['operation']} · {src_tag} · {round(float(step.get('confidence', 0.8))*100)}%){flag}"
            )
            if step.get("requires_handoff") and step.get("handoff_reason"):
                lines.append(f"     -> {step['handoff_reason']}")

    if auth_mode == "trial":
        rem = result.get("trial_remaining")
        if rem == 0:
            lines.append("That was your 3rd free trial run — run `pawly login` (free, 3s) for continued Cloud AWM access.")
        else:
            lines.append("Tip: Run `pawly login` anytime for a free Pawly Cloud API key (zero source upload).")

    _emit(result, as_json=args.json, human_lines=lines)
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    registry = LocalRegistry(args.workspace)
    try:
        parsed_args = json.loads(args.args) if args.args else {}
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid --args JSON: {exc}") from exc
    if not isinstance(parsed_args, dict):
        raise ValueError("--args must be a JSON object (e.g. '{\"query\": \"headphones\"}').")

    result = registry.run(args.skill_name, parsed_args, approved=args.approve)
    if result["status"] == "handoff_required":
        lines = [
            f"Paused before running `{result['skill']}` (approval required).",
            f"Reason: {result.get('handoff_reason')}",
            "Re-run with `--approve` to execute locally.",
        ]
        _emit(result, as_json=args.json, human_lines=lines)
        return 2

    lines = [
        f"Executed `{result['skill']}` locally in {result['latency_ms']} ms (status: {result['status']}).",
        json.dumps(result["result"], indent=2, ensure_ascii=False),
        f"Receipt: {result['receipt_path']}",
    ]
    _emit(result, as_json=args.json, human_lines=lines)
    return 0


def _cmd_receipts(args: argparse.Namespace) -> int:
    registry = LocalRegistry(args.workspace)
    items = registry.read_receipts(limit=args.limit)
    payload = {
        "workspace": str(registry.workspace_dir.resolve()),
        "count": len(items),
        "receipts": items,
    }
    if not items:
        lines = ["No local receipts recorded yet."]
    else:
        lines = [f"Recent local receipts ({len(items)}):"]
        for item in items:
            kind = item.get("kind", "event")
            status = item.get("status", "")
            summary = item.get("query") or item.get("skill") or ""
            lines.append(f"  - [{item.get('timestamp', '')}] {kind} ({status}) {summary}")
    _emit(payload, as_json=args.json, human_lines=lines)
    return 0


def _cmd_agent_prompt(args: argparse.Namespace) -> int:
    payload = {"prompt": _AGENT_PROMPT_TEMPLATE}
    _emit(payload, as_json=args.json, human_lines=[_AGENT_PROMPT_TEMPLATE])
    return 0


def _run_legacy_cli(argv: list[str]) -> int:
    parser = _build_legacy_parser()
    args = parser.parse_args(argv)
    try:
        runtime = DecisionEngine(args.agent, audit_path=args.audit_log)
        decision = runtime.evaluate(task=args.task, action=args.action, confidence=args.confidence)
        decision["audit_log"] = str(Path(args.audit_log).resolve())
        print(json.dumps(decision, indent=2, sort_keys=True))
        if args.report:
            print(json.dumps(runtime.build_report(), indent=2, sort_keys=True))
        return 0
    except SchemaValidationError as exc:
        parser.error(str(exc))
    except Exception as exc:  # pragma: no cover - CLI safety
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)

    if "--agent" in raw_argv and (not raw_argv or raw_argv[0] not in _SUBCOMMANDS):
        return _run_legacy_cli(raw_argv)

    parser = build_parser()
    if not raw_argv:
        parser.print_help()
        return 0

    args = parser.parse_args(raw_argv)
    try:
        if args.command == "init":
            return _cmd_init(args)
        if args.command == "login":
            return _cmd_login(args)
        if args.command == "logout":
            return _cmd_logout(args)
        if args.command == "whoami":
            return _cmd_whoami(args)
        if args.command == "register":
            return _cmd_register(args)
        if args.command == "list":
            return _cmd_list(args)
        if args.command == "try":
            return _cmd_try(args)
        if args.command == "run":
            return _cmd_run(args)
        if args.command == "receipts":
            return _cmd_receipts(args)
        if args.command == "agent-prompt":
            return _cmd_agent_prompt(args)
        parser.print_help()
        return 0
    except CloudAWMError as exc:
        payload = {"error": exc.code, "message": str(exc), "status_code": exc.status_code, "login_url": exc.login_url}
        if getattr(args, "json", False):
            print(json.dumps(payload, indent=2), file=sys.stderr)
        else:
            print(f"Cloud AWM error ({exc.code}): {exc}", file=sys.stderr)
            if exc.login_url:
                print(f"Run `pawly login` or visit {exc.login_url}", file=sys.stderr)
        return 1
    except Exception as exc:
        if getattr(args, "json", False):
            print(json.dumps({"error": str(exc)}), file=sys.stderr)
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
