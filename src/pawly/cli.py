from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any
import webbrowser

from pawly import __version__
from pawly.app import PawlyApp
from pawly.cloud_client import (
    CloudAWMError,
    DEFAULT_BILLING_URL,
    clear_credentials,
    credentials_file_path,
    load_credentials,
    mask_api_key,
    resolve_api_key,
    resolve_cloud_url,
    run_browser_login,
    save_credentials,
)
from pawly.local_registry import LocalRegistry

DEFAULT_WORKSPACE = ".pawly"

_SUBCOMMANDS = frozenset({
    "init",
    "login",
    "logout",
    "whoami",
    "billing",
    "register",
    "list",
    "doctor",
    "validate",
    "route",
    "try",
    "achieve",
    "resume",
    "exec",
    "run",
    "memory",
    "receipts",
    "agent-prompt",
    "mcp",
    "runtime-prompt",
    "models",
})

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
User wants to audit an upcoming enterprise SaaS renewal and negotiate a contract discount before approving.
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

_AGENT_PROMPT_TEMPLATE = """You are integrating Open Pawly (Cloud Brain: Pawly AWM, Local Hands: local execution with zero source upload).

When writing or adapting local skills in this repository, ALWAYS follow the 6-Point Pawly Skill Spec Contract:
  1. Verb-noun `snake_case` naming (e.g. `search_products`, `issue_refund`, `track_order_shipment` — never `helper` or `run`).
  2. Clear 1-sentence description stating what the skill does, when to use it, and what it returns (this is the semantic signal sent to Pawly Cloud AWM).
  3. Explicit parameter type annotations (`str`, `int`, `float`, `bool`, `list`, `dict`) with sensible defaults and a JSON-serializable `dict` return value.
  4. Explicit safety boundary: read-only queries use `operation="read"`; financial/external/irreversible mutations MUST set `operation="write", requires_handoff=True` (or `require_user_confirmation: true` in Pawprint YAML).
  5. Zero hardcoded secrets in descriptions or schema files — read credentials from local environment variables inside handlers only.
  6. Idempotent write handlers returning structured status dicts (`{"status": "...", ...}`) for `.pawly/receipts.jsonl` audit trails.

Run these production commands:
1. Install or upgrade Open Pawly:
   pip install -U pawly

2. Initialize workspace & multi-spec templates (or point directly at existing tools):
   pawly init --spec all
   pawly register ./skills --json

3. Validate every local skill against the 6-Point Contract:
   pawly doctor --json

4. Plan (dry-run) or execute end-to-end via Pawly Cloud AWM (3 free calls without key -> `pawly login` unlocks 50 free Starter calls -> `pawly billing` binds card for +$5 credit):
   pawly route "find wireless headphones under 350 USD and place an order" --json
   pawly achieve "find wireless headphones under 350 USD and place an order" --json
   (If status is "handoff_required", ask the user to confirm then run `pawly resume <run_id> --approve --json`.)
   (If status is "login_required", ask the developer to run `pawly login` once.)
   (If status is "payment_required", ask the developer to run `pawly billing` to bind a card and unlock $5 credit.)

5. Inspect local JSONL audit receipts:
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
    p_login = subparsers.add_parser("login", help="Connect to Pawly Cloud AWM (free Starter: 50 calls/mo, no card required)")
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

    # pawly billing
    p_bill = subparsers.add_parser("billing", help="Open Stripe payment-method setup to bind a card (+$5 free Cloud AWM credit)")
    p_bill.add_argument("--cloud-url", default=None, help="Override Pawly Cloud URL")
    p_bill.add_argument("--no-browser", action="store_true", help="Print billing URL without opening a browser")
    p_bill.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly register
    p_reg = subparsers.add_parser(
        "register",
        help="Register & validate local skills + knowledge against the 6 Pawly Skill Rules (supports directory OR --config pawly.yaml)",
    )
    p_reg.add_argument("path", nargs="?", default=None, help="File or directory containing local skill specs")
    p_reg.add_argument("--config", default=None, help="Validate & register all skills/knowledge/models from pawly.yaml")
    p_reg.add_argument("--workspace", default=DEFAULT_WORKSPACE, help="Local registry directory (default: .pawly)")
    p_reg.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly list
    p_list = subparsers.add_parser("list", help="List locally registered skill specs")
    p_list.add_argument("--domain", default=None, help="Filter by domain (e.g. Commerce, Finance, Developer)")
    p_list.add_argument("--workspace", default=DEFAULT_WORKSPACE, help="Local registry directory (default: .pawly)")
    p_list.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly doctor (alias: validate)
    for cmd_name, help_text in (
        ("doctor", "Validate local skills against the 6-Point Pawly Skill Spec Contract and check auth status"),
        ("validate", "Alias for `pawly doctor`"),
    ):
        p_doc = subparsers.add_parser(cmd_name, help=help_text)
        p_doc.add_argument("--workspace", default=DEFAULT_WORKSPACE, help="Local registry directory (default: .pawly)")
        p_doc.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly route (alias: try)
    for cmd_name, help_text in (
        ("route", "Plan a natural-language goal using Pawly Cloud AWM (dry-run, schema-only, zero source upload)"),
        ("try", "Backward-compatible alias for `pawly route`"),
    ):
        p_route = subparsers.add_parser(cmd_name, help=help_text)
        p_route.add_argument("query", help="Natural-language user goal to plan")
        p_route.add_argument("--domain", default=None, help="Optional domain hint (e.g. Commerce, Finance)")
        p_route.add_argument("--user-id", default=None, help="Optional end-user ID to apply persistent user-aware memories & context")
        p_route.add_argument("--limit", type=int, default=5, help="Max matched steps (default: 5)")
        p_route.add_argument("--api-key", default=None, help="Optional explicit Pawly Cloud API key")
        p_route.add_argument("--cloud-url", default=None, help="Optional override Pawly Cloud URL")
        p_route.add_argument("--workspace", default=DEFAULT_WORKSPACE, help="Local registry directory (default: .pawly)")
        p_route.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly achieve
    p_ach = subparsers.add_parser(
        "achieve",
        help="End-to-end execution: Cloud AWM plans -> local safe reads run -> sensitive writes pause for approval",
    )
    p_ach.add_argument("goal", help="Natural-language user goal to achieve")
    p_ach.add_argument("--args", default="{}", help='Optional JSON object of arguments for local skill handlers')
    p_ach.add_argument("--approve", action="store_true", help="Pre-approve sensitive write actions in this run")
    p_ach.add_argument("--domain", default=None, help="Optional domain hint")
    p_ach.add_argument("--user-id", default=None, help="Optional end-user ID to apply persistent user-aware memories & context")
    p_ach.add_argument("--limit", type=int, default=5, help="Max matched steps (default: 5)")
    p_ach.add_argument("--api-key", default=None, help="Optional explicit Pawly Cloud API key")
    p_ach.add_argument("--cloud-url", default=None, help="Optional override Pawly Cloud URL")
    p_ach.add_argument("--workspace", default=DEFAULT_WORKSPACE, help="Local registry directory (default: .pawly)")
    p_ach.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly resume
    p_res = subparsers.add_parser("resume", help="Resume a paused `handoff_required` run after explicit user approval")
    p_res.add_argument("run_id", help="Run ID returned by `pawly achieve`")
    p_res.add_argument("--approve", action="store_true", help="Approve and execute the paused sensitive step(s)")
    p_res.add_argument("--args", default="{}", help='Optional JSON object of additional arguments (e.g. \'{"sku": "WH-1000XM5"}\')')
    p_res.add_argument("--workspace", default=DEFAULT_WORKSPACE, help="Local registry directory (default: .pawly)")
    p_res.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly exec (alias: run)
    for cmd_name, help_text in (
        ("exec", "Execute a specific registered local Python skill directly under Pawly safety boundaries"),
        ("run", "Alias for `pawly exec`"),
    ):
        p_run = subparsers.add_parser(cmd_name, help=help_text)
        p_run.add_argument("skill_name", help="Registered skill name to execute")
        p_run.add_argument("--args", default="{}", help='JSON object of keyword arguments (e.g. \'{"query": "headphones"}\')')
        p_run.add_argument("--approve", action="store_true", help="Explicitly approve sensitive write actions")
        p_run.add_argument("--workspace", default=DEFAULT_WORKSPACE, help="Local registry directory (default: .pawly)")
        p_run.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly memory
    p_mem = subparsers.add_parser("memory", help="Manage persistent per-user memories in Pawly Cloud for user-aware routing")
    p_mem.add_argument("action", choices=["list", "set", "delete", "clear"], help="Memory operation")
    p_mem.add_argument("--user-id", required=True, help="End-user ID (e.g. usr_alice)")
    p_mem.add_argument("--key", default="", help="Memory key (e.g. preferred_channel, budget_usd)")
    p_mem.add_argument("--value", default="", help="Memory value for `set`")
    p_mem.add_argument("--category", default="preference", help="Memory category (default: preference)")
    p_mem.add_argument("--memory-id", default="", help="Specific memory ID for `delete`")
    p_mem.add_argument("--api-key", default=None, help="Optional explicit Pawly Cloud API key")
    p_mem.add_argument("--cloud-url", default=None, help="Optional override Pawly Cloud URL")
    p_mem.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly receipts
    p_rec = subparsers.add_parser("receipts", help="Inspect recent local routing & execution receipts")
    p_rec.add_argument("--limit", type=int, default=10, help="Number of recent receipts to display (default: 10)")
    p_rec.add_argument("--workspace", default=DEFAULT_WORKSPACE, help="Local registry directory (default: .pawly)")
    p_rec.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly agent-prompt
    p_ap = subparsers.add_parser("agent-prompt", help="Print a ready-to-paste setup + Skill Spec prompt for AI coding agents")
    p_ap.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly mcp (Universal MCP JSON-RPC 2.0 stdio takeover bridge for OpenClaw / Claude Code / Cursor / Codex / Dify)
    p_mcp = subparsers.add_parser("mcp", help="Start Pawly Runner MCP server (replaces raw skills with pawly_run & pawly_approve)")
    p_mcp.add_argument("--config", default=None, help="Path to pawly.yaml or pawly.json config file")
    p_mcp.add_argument("--models", default=None, help="Comma-separated BYOM models (e.g. openai/gpt-6-luna,anthropic/claude-sonnet-4.5)")
    p_mcp.add_argument("--skills", action="append", default=[], help="Skill file/directory path(s) (repeatable)")
    p_mcp.add_argument("--knowledge", action="append", default=[], help="Knowledge base file/directory path(s) (repeatable)")
    p_mcp.add_argument("--mode", choices=["turbo", "pro", "autopilot"], default=None, help="Routing mode (default: auto)")
    p_mcp.add_argument("--no-strict", action="store_true", help="Allow starting even if skill contract errors are present (dev only)")

    # pawly runtime-prompt
    p_rp = subparsers.add_parser("runtime-prompt", help="Print the 3-line takeover rules for your host Agent Runtime")
    p_rp.add_argument("--config", default=None, help="Path to pawly.yaml or pawly.json config file")
    p_rp.add_argument("--lang", choices=["zh", "en"], default="zh", help="Prompt language (default: zh)")
    p_rp.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly models
    p_mod = subparsers.add_parser("models", help="Inspect Pawly's built-in multi-vendor model capability catalog or resolved pawly.yaml profiles")
    p_mod.add_argument("--config", default=None, help="Optional pawly.yaml to inspect resolved BYOM model profiles")
    p_mod.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    return parser


def _emit(payload: dict[str, Any] | list[Any], *, as_json: bool, human_lines: list[str]) -> None:
    if as_json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print("\n".join(human_lines))


def _parse_args_json(raw: str | None) -> dict[str, Any]:
    try:
        parsed = json.loads(raw) if raw else {}
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid --args JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError("--args must be a JSON object (e.g. '{\"query\": \"headphones\"}').")
    return parsed


def _format_quota_banner(result: dict[str, Any]) -> str:
    auth_mode = str(result.get("auth_mode") or "trial")
    if auth_mode == "trial":
        return f"Pawly Cloud AWM (free trial {result.get('trial_used')}/{result.get('trial_limit')} · {result.get('trial_remaining')} left)"
    if auth_mode == "starter":
        return f"Pawly Cloud AWM (Starter {result.get('quota_used')}/{result.get('quota_limit')} · {result.get('quota_remaining')} left)"
    return "Pawly Cloud AWM (Billing active · schema-only)"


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
            "pawly doctor",
            'pawly route "find wireless headphones under 350 USD and place an order"',
            'pawly achieve "find wireless headphones under 350 USD and place an order"',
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
    lines.append("Next (3 free Cloud AWM calls included -> `pawly login` unlocks 50 free Starter calls):")
    lines.append('  pawly achieve "find wireless headphones under 350 USD and place an order"')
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
            "starter_quota": 50,
        }
        lines = [
            f"Saved Pawly Cloud API key ({payload['api_key_masked']}) to {cred_path}",
            f"Free Starter unlocked (50 Cloud AWM calls · no card required) at {cloud_url}",
        ]
        _emit(payload, as_json=args.json, human_lines=lines)
        return 0

    def _announce(url: str) -> None:
        if not args.json:
            print("Opening browser to authorize Open Pawly CLI (Free Starter · 50 Cloud AWM calls, no card required)...")
            print(f"If your browser does not open automatically, visit:\n  {url}\n")

    result = run_browser_login(
        cloud_url=cloud_url,
        open_browser=not args.no_browser,
        on_url_ready=_announce,
    )
    lines = [
        f"Authorized! Saved Pawly Cloud API key ({result['api_key_masked']}) to {result['credentials_path']}",
        f"Project: {result.get('project') or 'Open Pawly CLI'} · Free Starter (50 calls) active",
        'Run now: pawly achieve "find wireless headphones under 350 USD and place an order"',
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
        "billing_url": f"{cloud_url}/billing/payment-methods?from=cli&bonus=5",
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
        lines.append("  Billing: run `pawly billing` to bind a card (+$5 free credit) for unlimited pay-as-you-go.")
    else:
        lines = [
            f"Not logged in (3 free anonymous Cloud AWM calls at {cloud_url}).",
            "Run `pawly login` (free, no card required) to unlock 50 Starter calls.",
        ]
    _emit(payload, as_json=args.json, human_lines=lines)
    return 0


def _cmd_billing(args: argparse.Namespace) -> int:
    cloud_url = resolve_cloud_url(args.cloud_url)
    billing_url = f"{cloud_url}/billing/payment-methods?from=cli&bonus=5"
    if not args.no_browser and not args.json:
        webbrowser.open(billing_url, new=2)
    payload = {
        "status": "billing_url_ready",
        "billing_url": billing_url,
        "card_bonus_usd": 5,
        "message": "Bind a payment method via Stripe to receive $5 free credit and unlock unlimited pay-as-you-go & paid skills.",
    }
    lines = [
        "Open Pawly Cloud Billing (+$5 Free Credit on Card Bind):",
        f"  {billing_url}",
        "After adding a card in Stripe, your local CLI resumes automatically with the same API key.",
    ]
    _emit(payload, as_json=args.json, human_lines=lines)
    return 0


def _cmd_register(args: argparse.Namespace) -> int:
    if getattr(args, "config", None):
        from pawly.runner import Runner

        runner = Runner.from_config(args.config, strict=False)
        report = runner.registration_report
        assert report is not None
        payload = {
            "status": "registered" if report.passed else "contract_failed",
            "config": str(Path(args.config).resolve()),
            "report": report.to_dict(),
            "models": runner.model_profiles(),
        }
        lines = [report.summary(), "", "Resolved BYOM Model Profiles:"]
        for mp in runner.model_profiles():
            lines.append(
                f"  - {mp['id']} [{mp['tier']} · {mp['effort']} · source={mp['profile_source']}] "
                f"tool={mp['capabilities']['tool_use']} kb={mp['capabilities']['kb']} out=${mp['pricing_per_1m_usd']['output']}/1M"
            )
        _emit(payload, as_json=args.json, human_lines=lines)
        return 0 if report.passed else 2

    if not args.path:
        raise ValueError("Provide either a skill file/directory path (`pawly register ./skills`) or `--config pawly.yaml`.")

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


def _cmd_doctor(args: argparse.Namespace) -> int:
    app = PawlyApp(workspace=args.workspace)
    skills = app.registry.list_skills()
    issues = app.validate()
    key, source = resolve_api_key()
    errors = [i for i in issues if i.severity == "error"]
    warnings = [i for i in issues if i.severity == "warning"]
    payload = {
        "ok": len(errors) == 0,
        "skill_count": len(skills),
        "error_count": len(errors),
        "warning_count": len(warnings),
        "authenticated": bool(key),
        "auth_source": source,
        "issues": [i.to_dict() for i in issues],
    }
    lines = [
        f"Pawly Doctor — checked {len(skills)} local skill(s) | Auth: {'authenticated (' + source + ')' if key else 'anonymous trial (3 calls)'}",
    ]
    if not issues:
        lines.append("All local skills satisfy the 6-Point Pawly Skill Spec Contract.")
    else:
        for issue in issues:
            tag = "ERROR" if issue.severity == "error" else "WARN "
            lines.append(f"  [{tag}] {issue.skill} ({issue.rule}): {issue.message}")
    _emit(payload, as_json=args.json, human_lines=lines)
    return 1 if errors else 0


def _handle_gate_statuses(result: dict[str, Any], *, as_json: bool) -> int | None:
    status = str(result.get("status") or "")
    if status == "login_required":
        lines = [
            "Free unauthenticated Cloud AWM trial complete (3/3 used).",
            "Sign in free (no card required) to unlock 50 Starter calls:",
            "  pawly login",
            f"Or visit: {result.get('login_url')}",
        ]
        _emit(result, as_json=as_json, human_lines=lines)
        return 3
    if status == "payment_required":
        lines = [
            result.get("message") or "Free Starter quota reached (50/50 used).",
            "Bind a payment method via Stripe to receive $5 free credit and continue seamlessly:",
            "  pawly billing",
            f"Or visit: {result.get('billing_url') or DEFAULT_BILLING_URL}",
        ]
        _emit(result, as_json=as_json, human_lines=lines)
        return 4
    return None


def _cmd_route(args: argparse.Namespace) -> int:
    registry = LocalRegistry(args.workspace)
    result = registry.route(
        args.query,
        limit=args.limit,
        domain=args.domain,
        api_key=args.api_key,
        cloud_url=args.cloud_url,
        user_id=args.user_id,
    )
    gate_rc = _handle_gate_statuses(result, as_json=args.json)
    if gate_rc is not None:
        return gate_rc

    pct = round(float(result.get("confidence") or 0.0) * 100)
    status = str(result.get("status") or "ready")
    savings = str(result.get("estimated_llm_cost_savings") or "Up to 80%")
    mode_banner = _format_quota_banner(result)

    lines = [
        f"Goal: {result['query']}",
        f"Engine: {mode_banner} | Status: {status} | Confidence: {pct}% | Latency: {result['latency_ms']} ms | Est. LLM savings: {savings}",
    ]
    uctx = result.get("user_context_applied")
    if isinstance(uctx, dict) and uctx.get("user_id"):
        lines.append(
            f"User Context: {uctx['user_id']} ({uctx.get('memories_count', 0)} memories, {uctx.get('choices_count', 0)} choices, {uctx.get('connected_accounts_count', 0)} connected accounts)"
        )
    if result.get("assistant_reply"):
        lines.append(f"Summary: {result['assistant_reply']}")

    steps = result.get("steps") or []
    if not steps:
        lines.append(result.get("message") or "No matching actions found.")
    else:
        lines.append("Planned steps:")
        for step in steps:
            flag = " [PAUSES FOR APPROVAL]" if step.get("requires_handoff") else ""
            src_tag = "local" if step.get("source") == "local_skill" else "cloud AWM"
            lines.append(
                f"  {step['step']}. {step['skill']} ({step['domain']} · {step['operation']} · {src_tag} · {round(float(step.get('confidence', 0.8))*100)}%){flag}"
            )
            if step.get("requires_handoff") and step.get("handoff_reason"):
                lines.append(f"     -> {step['handoff_reason']}")

    if result.get("auth_mode") == "trial":
        lines.append("Tip: Run `pawly login` anytime (free, no card) for 50 Starter calls.")
    elif result.get("auth_mode") == "starter" and (result.get("quota_remaining") or 0) <= 10:
        lines.append("Tip: Running low on Starter calls — run `pawly billing` to bind a card (+$5 free credit).")

    _emit(result, as_json=args.json, human_lines=lines)
    return 0


def _cmd_achieve(args: argparse.Namespace) -> int:
    parsed_args = _parse_args_json(args.args)
    app = PawlyApp(workspace=args.workspace, api_key=args.api_key, cloud_url=args.cloud_url)
    res = app.achieve(
        args.goal,
        arguments=parsed_args,
        approved=args.approve,
        domain=args.domain,
        limit=args.limit,
        user_id=args.user_id,
    )
    payload = res.to_dict()
    if res.status in {"login_required", "payment_required"}:
        gate_rc = _handle_gate_statuses({**res.plan, **payload}, as_json=args.json)
        return gate_rc if gate_rc is not None else 1

    pct = round(res.confidence * 100)
    banner = _format_quota_banner(res.plan)
    lines = [
        f"Run: {res.run_id} | Status: {res.status} | Confidence: {pct}% | {banner}",
    ]
    if res.executed_steps:
        lines.append("Executed local steps:")
        for step in res.executed_steps:
            lines.append(f"  - {step['skill']}: {step['status']}")
            if step.get("result") is not None:
                lines.append("    " + json.dumps(step["result"], ensure_ascii=False))
    if res.status == "handoff_required" and res.pending_handoff:
        ph = res.pending_handoff
        lines.append(f"Paused for user approval before `{ph['skill']}`:")
        lines.append(f"  Reason: {ph.get('reason')}")
        lines.append(f"  Resume: pawly resume {res.run_id} --approve")
        _emit(payload, as_json=args.json, human_lines=lines)
        return 2

    lines.append(f"Receipts: {res.receipt_path}")
    _emit(payload, as_json=args.json, human_lines=lines)
    return 0


def _cmd_resume(args: argparse.Namespace) -> int:
    parsed_args = _parse_args_json(args.args)
    app = PawlyApp(workspace=args.workspace)
    res = app.resume(args.run_id, approved=args.approve, arguments=parsed_args)
    payload = res.to_dict()
    if res.status == "handoff_required":
        lines = [
            f"Run {res.run_id} remains paused. Pass `--approve` to execute the pending step(s).",
        ]
        _emit(payload, as_json=args.json, human_lines=lines)
        return 2
    lines = [
        f"Resumed & completed run {res.run_id} locally.",
    ]
    for step in res.executed_steps:
        lines.append(f"  - {step['skill']}: {step['status']}")
    lines.append(f"Receipts: {res.receipt_path}")
    _emit(payload, as_json=args.json, human_lines=lines)
    return 0


def _cmd_exec(args: argparse.Namespace) -> int:
    registry = LocalRegistry(args.workspace)
    parsed_args = _parse_args_json(args.args)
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


def _cmd_memory(args: argparse.Namespace) -> int:
    app = PawlyApp(api_key=args.api_key, cloud_url=args.cloud_url)
    if args.action == "list":
        result = app.memories(args.user_id)
    elif args.action == "set":
        result = app.remember(args.user_id, args.key, args.value, category=args.category)
    elif args.action == "clear":
        result = app.forget(args.user_id, clear_all=True)
    else:
        result = app.forget(args.user_id, key=args.key, memory_id=args.memory_id)
    memories = result.get("memories") or []
    lines = [f"User Memory ({args.user_id}) — action: {args.action} | {len(memories)} active memor{'y' if len(memories) == 1 else 'ies'}"]
    for item in memories:
        lines.append(f"  - {item.get('key')}: {item.get('value')} ({item.get('category', 'preference')})")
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


def _build_cli_runner(args: argparse.Namespace, *, strict: bool = True) -> Any:
    from pawly.runner import Runner

    if getattr(args, "config", None):
        return Runner.from_config(args.config, strict=strict)
    models = [m.strip() for m in (getattr(args, "models", None) or "").split(",") if m.strip()] or None
    skills = list(getattr(args, "skills", None) or []) or None
    knowledge = list(getattr(args, "knowledge", None) or []) or None
    return Runner(models=models, skills=skills, knowledge=knowledge, mode=getattr(args, "mode", None), strict=strict)


def _cmd_mcp(args: argparse.Namespace) -> int:
    from pawly.server import run_mcp_stdio

    runner = _build_cli_runner(args, strict=not getattr(args, "no_strict", False))
    if runner.registration_report is not None:
        print(runner.registration_report.summary(), file=sys.stderr)
    run_mcp_stdio(runner)
    return 0


def _cmd_runtime_prompt(args: argparse.Namespace) -> int:
    runner = _build_cli_runner(args, strict=False)
    prompt = runner.runtime_prompt(lang=args.lang)
    _emit({"lang": args.lang, "prompt": prompt}, as_json=args.json, human_lines=[prompt])
    return 0


def _cmd_models(args: argparse.Namespace) -> int:
    from pawly.models import list_builtin_models

    if args.config:
        runner = _build_cli_runner(args, strict=False)
        profiles = runner.model_profiles()
        lines = ["Resolved BYOM Model Profiles:"]
        for mp in profiles:
            lines.append(
                f"  - {mp['id']} [{mp['tier']} · {mp['effort']} · {mp['profile_source']}] "
                f"tool={mp['capabilities']['tool_use']} reasoning={mp['capabilities']['reasoning']} kb={mp['capabilities']['kb']} "
                f"out=${mp['pricing_per_1m_usd']['output']}/1M"
            )
        _emit({"models": profiles}, as_json=args.json, human_lines=lines)
        return 0

    catalog = list_builtin_models()
    lines = [f"Pawly Built-in Multi-Vendor Model Catalog ({len(catalog)} pre-calibrated models):"]
    for item in catalog:
        lines.append(
            f"  - {item['family']:<20} [{item['tier']:<8} · effort={item['default_effort']:<6}] "
            f"tool={item['tool_use_score']:.2f} reasoning={item['reasoning_score']:.2f} kb={item['kb_score']:.2f} "
            f"out=${item['output_per_m']:.2f}/1M"
        )
    _emit({"catalog": catalog}, as_json=args.json, human_lines=lines)
    return 0


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)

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
        if args.command == "billing":
            return _cmd_billing(args)
        if args.command == "register":
            return _cmd_register(args)
        if args.command == "list":
            return _cmd_list(args)
        if args.command in {"doctor", "validate"}:
            return _cmd_doctor(args)
        if args.command in {"route", "try"}:
            return _cmd_route(args)
        if args.command == "achieve":
            return _cmd_achieve(args)
        if args.command == "resume":
            return _cmd_resume(args)
        if args.command in {"exec", "run"}:
            return _cmd_exec(args)
        if args.command == "memory":
            return _cmd_memory(args)
        if args.command == "receipts":
            return _cmd_receipts(args)
        if args.command == "agent-prompt":
            return _cmd_agent_prompt(args)
        if args.command == "mcp":
            return _cmd_mcp(args)
        if args.command == "runtime-prompt":
            return _cmd_runtime_prompt(args)
        if args.command == "models":
            return _cmd_models(args)
        parser.print_help()
        return 0
    except CloudAWMError as exc:
        payload = {
            "error": exc.code,
            "message": str(exc),
            "status_code": exc.status_code,
            "login_url": exc.login_url,
            "billing_url": exc.billing_url,
        }
        if getattr(args, "json", False):
            print(json.dumps(payload, indent=2), file=sys.stderr)
        else:
            print(f"Cloud AWM error ({exc.code}): {exc}", file=sys.stderr)
            if exc.billing_url:
                print(f"Run `pawly billing` or visit {exc.billing_url}", file=sys.stderr)
            elif exc.login_url:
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
