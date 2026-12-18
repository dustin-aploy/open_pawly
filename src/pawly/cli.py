"""Pawly CLI — Pure thin client for registering skills & knowledge, connecting to Pawly Cloud, and running agents."""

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
    write=True,
    require_approval=True,
    approval_reason="Confirm SKU, quantity, and total amount before submitting the order.",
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
                        "require_approval": True,
                        "approval_reason": "Confirm charge ID and refund amount before issuing a Stripe refund.",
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

_AGENT_PROMPT_TEMPLATE = """You are integrating Pawly (Agent System 1 — powered by core ~20ms AWM, zero source upload).

When registering local skills in this repository, follow these schema conventions:
  1. Verb-noun `snake_case` naming (e.g. `search_products`, `issue_refund`, `track_order_shipment`).
  2. Clear 1-sentence description stating what the skill does, when to use it, and what it returns.
  3. Typed parameters (`str`, `int`, `float`, `bool`, `list`, `dict`) and a JSON-serializable `dict` return value.
  4. Safety boundary: mark financial/external/irreversible writes with `write=True, require_approval=True`.
  5. Keep all credentials in local environment variables — never embed secrets in descriptions or schema files.

Quick integration flow (zero YAML required):
1. Install Pawly & sign in:
   pip install -U pawly && pawly login

2. Register your local skills & policy docs (Python, OpenAPI, MCP JSON, SKILL.md, Pawprint):
   pawly register ./skills --knowledge ./policies --json
   (Or run `pawly init` if you want starter sample skills first.)

3. Verify local schema health:
   pawly doctor --json

4. Plug into your existing Agent:
   - Python Agent (LangGraph / OpenAI Agents / CrewAI): pass `tools=app.takeover_callables()`
   - Raw OpenAI / Anthropic loop: pass `tools=app.openai_tools()` / `app.anthropic_tools()`
   - Cursor / Claude Code (MCP): configure `"command": "pawly", "args": ["mcp"]`

5. Standalone CLI dry-run / test:
   pawly route "find wireless headphones under 350 USD and place an order" --json
   pawly achieve "find wireless headphones under 350 USD and place an order" --json
   (If status is "handoff_required", confirm with the user and run `pawly resume <run_id> --approve --json`.)

6. Inspect local audit receipts:
   pawly receipts --limit 10 --json"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pawly",
        description="Pawly CLI — Agent System 1 SDK & MCP Client powered by core AWM (zero source upload).",
    )
    parser.add_argument("-V", "--version", action="version", version=f"pawly {__version__}")

    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")

    # pawly init
    p_init = subparsers.add_parser("init", help="Initialize .pawly/, pawly.yaml, starter skills & sample policy docs")
    p_init.add_argument("directory", nargs="?", default=".", help="Project root directory (default: current directory)")
    p_init.add_argument(
        "--spec",
        choices=["python", "mcp", "openapi", "skill_md", "pawprint", "all"],
        default="python",
        help="Spec template(s) to scaffold into skills/ (default: python)",
    )
    p_init.add_argument("--workspace", default=None, help="Override local registry directory (default: <dir>/.pawly)")
    p_init.add_argument("--no-example", action="store_true", help="Skip creating starter skill/doc files")
    p_init.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly login
    p_login = subparsers.add_parser("login", help="Connect this workspace to Pawly Cloud via browser OAuth or API key")
    p_login.add_argument("--api-key", default=None, help="Save an existing Pawly Cloud API key directly without opening a browser")
    p_login.add_argument("--cloud-url", default=None, help="Override Pawly Cloud URL (default: https://developer.aploy.ai)")
    p_login.add_argument("--no-browser", action="store_true", help="Print authorization URL instead of launching a browser automatically")
    p_login.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly logout
    p_logout = subparsers.add_parser("logout", help="Remove saved Pawly Cloud credentials from ~/.pawly/credentials.json")
    p_logout.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly whoami
    p_who = subparsers.add_parser("whoami", help="Show current Pawly Cloud authentication status and endpoint")
    p_who.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly billing
    p_bill = subparsers.add_parser("billing", help="Open Pawly Cloud account & quota settings in the browser")
    p_bill.add_argument("--cloud-url", default=None, help="Override Pawly Cloud URL")
    p_bill.add_argument("--no-browser", action="store_true", help="Print console URL without opening a browser")
    p_bill.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly register
    p_reg = subparsers.add_parser(
        "register",
        help="Register & validate local skills and knowledge bases (supports path, --knowledge, or --config pawly.yaml)",
    )
    p_reg.add_argument("path", nargs="?", default=None, help="File or directory containing local skill specs")
    p_reg.add_argument("--knowledge", action="append", default=[], help="Knowledge folder or document path(s) to register (repeatable)")
    p_reg.add_argument("--config", default=None, help="Register skills & knowledge from pawly.yaml")
    p_reg.add_argument("--workspace", default=DEFAULT_WORKSPACE, help="Local registry directory (default: .pawly)")
    p_reg.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly list
    p_list = subparsers.add_parser("list", help="List locally registered skills and knowledge sources")
    p_list.add_argument("--domain", default=None, help="Filter by domain (e.g. Commerce, Finance, Documents)")
    p_list.add_argument("--workspace", default=DEFAULT_WORKSPACE, help="Local registry directory (default: .pawly)")
    p_list.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly doctor (alias: validate)
    for cmd_name, help_text in (
        ("doctor", "Validate local skill schemas and check Pawly Cloud connection status"),
        ("validate", "Alias for `pawly doctor`"),
    ):
        p_doc = subparsers.add_parser(cmd_name, help=help_text)
        p_doc.add_argument("--workspace", default=DEFAULT_WORKSPACE, help="Local registry directory (default: .pawly)")
        p_doc.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly route (alias: try)
    for cmd_name, help_text in (
        ("route", "Plan a natural-language goal using Pawly Cloud (dry-run, schema-only, zero source upload)"),
        ("try", "Alias for `pawly route`"),
    ):
        p_route = subparsers.add_parser(cmd_name, help=help_text)
        p_route.add_argument("query", help="Natural-language user goal to plan")
        p_route.add_argument("--domain", default=None, help="Optional domain hint (e.g. Commerce, Finance)")
        p_route.add_argument("--user-id", default=None, help="Optional end-user ID for persistent preferences")
        p_route.add_argument("--limit", type=int, default=5, help="Max matched steps (default: 5)")
        p_route.add_argument("--api-key", default=None, help="Optional explicit Pawly Cloud API key")
        p_route.add_argument("--cloud-url", default=None, help="Optional override Pawly Cloud URL")
        p_route.add_argument("--workspace", default=DEFAULT_WORKSPACE, help="Local registry directory (default: .pawly)")
        p_route.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly achieve
    p_ach = subparsers.add_parser(
        "achieve",
        help="End-to-end execution: Pawly Cloud plans -> safe local reads run -> sensitive writes pause for approval",
    )
    p_ach.add_argument("goal", help="Natural-language user goal to achieve")
    p_ach.add_argument("--args", default="{}", help="Optional JSON object of arguments for local skill handlers")
    p_ach.add_argument("--approve", action="store_true", help="Pre-approve sensitive write actions in this run")
    p_ach.add_argument("--domain", default=None, help="Optional domain hint")
    p_ach.add_argument("--user-id", default=None, help="Optional end-user ID for persistent preferences")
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
        ("exec", "Execute a registered local Python skill directly under local approval boundaries"),
        ("run", "Alias for `pawly exec`"),
    ):
        p_run = subparsers.add_parser(cmd_name, help=help_text)
        p_run.add_argument("skill_name", help="Registered skill name to execute")
        p_run.add_argument("--args", default="{}", help='JSON object of keyword arguments (e.g. \'{"query": "headphones"}\')')
        p_run.add_argument("--approve", action="store_true", help="Explicitly approve sensitive write actions")
        p_run.add_argument("--workspace", default=DEFAULT_WORKSPACE, help="Local registry directory (default: .pawly)")
        p_run.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly memory
    p_mem = subparsers.add_parser("memory", help="Manage persistent per-user memories in Pawly Cloud")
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

    # pawly mcp (Thin Cloud-backed MCP JSON-RPC 2.0 stdio bridge)
    p_mcp = subparsers.add_parser("mcp", help="Launch Pawly MCP stdio server (`pawly_run` & `pawly_approve` backed by Pawly Cloud)")
    p_mcp.add_argument("--config", default=None, help="Path to pawly.yaml or pawly.json config file")
    p_mcp.add_argument("--skills", action="append", default=[], help="Skill file/directory path(s) (repeatable)")
    p_mcp.add_argument("--knowledge", action="append", default=[], help="Knowledge file/directory path(s) (repeatable)")
    p_mcp.add_argument("--workspace", default=DEFAULT_WORKSPACE, help="Local registry directory (default: .pawly)")
    p_mcp.add_argument("--api-key", default=None, help="Optional explicit Pawly Cloud API key")
    p_mcp.add_argument("--cloud-url", default=None, help="Optional override Pawly Cloud URL")
    p_mcp.add_argument("--no-strict", action="store_true", help="Start even if local schema validation reports errors")

    # pawly runtime-prompt
    p_rp = subparsers.add_parser("runtime-prompt", help="Print the 3-line takeover rules for your host Agent Runtime")
    p_rp.add_argument("--config", default=None, help="Path to pawly.yaml or pawly.json config file")
    p_rp.add_argument("--workspace", default=DEFAULT_WORKSPACE, help="Local registry directory (default: .pawly)")
    p_rp.add_argument("--lang", choices=["en", "zh"], default="en", help="Prompt language (default: en)")
    p_rp.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly agent-prompt
    p_ap = subparsers.add_parser("agent-prompt", help="Print a ready-to-paste Pawly setup guide for AI coding agents")
    p_ap.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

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
        return f"Pawly Cloud (trial {result.get('trial_used')}/{result.get('trial_limit')} · {result.get('trial_remaining')} left)"
    if auth_mode == "starter":
        return f"Pawly Cloud (Starter {result.get('quota_used')}/{result.get('quota_limit')} · {result.get('quota_remaining')} left)"
    return "Pawly Cloud (Connected · schema-only)"


def _build_app_from_args(args: argparse.Namespace, *, strict: bool = False) -> PawlyApp:
    explicit_config = getattr(args, "config", None)
    skills_arg = getattr(args, "skills", None) or []
    knowledge_arg = getattr(args, "knowledge", None) or []
    ws_name = getattr(args, "workspace", DEFAULT_WORKSPACE)

    if explicit_config:
        return PawlyApp.from_config(
            explicit_config,
            workspace=ws_name if ws_name != DEFAULT_WORKSPACE else None,
            api_key=getattr(args, "api_key", None),
            cloud_url=getattr(args, "cloud_url", None),
            strict=strict,
        )

    # Zero-YAML default: load `.pawly/` directly; only auto-load `./pawly.yaml` if present
    # and no explicit paths or existing `.pawly/registry.json` are already configured.
    default_cfg = Path("pawly.yaml")
    ws_registry = Path(ws_name) / "registry.json"
    if not skills_arg and not knowledge_arg and not ws_registry.exists() and default_cfg.exists():
        return PawlyApp.from_config(
            default_cfg,
            workspace=ws_name if ws_name != DEFAULT_WORKSPACE else None,
            api_key=getattr(args, "api_key", None),
            cloud_url=getattr(args, "cloud_url", None),
            strict=strict,
        )

    app = PawlyApp(
        workspace=ws_name,
        api_key=getattr(args, "api_key", None),
        cloud_url=getattr(args, "cloud_url", None),
    )
    for sp in skills_arg:
        app.registry.register_path(sp)
    for kp in knowledge_arg:
        app.register_knowledge(kp, name=Path(kp).stem or "default")
    if strict:
        report = app.registration_report()
        if not report.passed:
            raise ValueError(report.summary())
    return app


def _cmd_init(args: argparse.Namespace) -> int:
    root = Path(args.directory).resolve()
    root.mkdir(parents=True, exist_ok=True)
    ws_dir = Path(args.workspace).resolve() if args.workspace else (root / DEFAULT_WORKSPACE)
    app = PawlyApp(workspace=ws_dir)
    created: list[str] = []

    if not ws_dir.exists():
        ws_dir.mkdir(parents=True, exist_ok=True)
    if not app.registry.registry_path.exists():
        app.registry._save()
        created.append(str(app.registry.registry_path))

    registered_skills = 0
    registered_docs = 0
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
            recs = app.registry.register_path(target_file)
            registered_skills += len(recs)

        docs_dir = root / "docs"
        docs_dir.mkdir(parents=True, exist_ok=True)
        sample_doc = docs_dir / "refund_policy.md"
        if not sample_doc.exists():
            sample_doc.write_text(
                "# Refund & Return Policy\n\n"
                "- Delivered orders may be returned within 30 days for a full refund.\n"
                "- Sensitive writes (refunds, cancellations, payouts) require explicit user approval.\n",
                encoding="utf-8",
            )
            created.append(str(sample_doc))
        ks = app.register_knowledge(docs_dir, name="policies")
        registered_docs = ks.doc_count

        config_file = root / "pawly.yaml"
        if not config_file.exists():
            config_file.write_text(
                "# Pawly declarative configuration (`pawly register --config pawly.yaml` & `pawly mcp --config pawly.yaml`)\n"
                "mode: router\n\n"
                "models:\n"
                "  - openai/gpt-6-luna\n"
                "  - anthropic/claude-sonnet-4.5\n"
                "  - openai/gpt-6.1-sol\n\n"
                "skills:\n"
                "  - ./skills\n\n"
                "knowledge:\n"
                "  - ./docs\n",
                encoding="utf-8",
            )
            created.append(str(config_file))

    payload = {
        "status": "initialized",
        "workspace": str(ws_dir),
        "spec": args.spec,
        "created": created,
        "registered_skills": registered_skills,
        "registered_knowledge_docs": registered_docs,
        "next_steps": [
            "pawly login",
            'pawly achieve "find wireless headphones under 350 USD and place an order"',
            "pawly mcp",
        ],
    }
    lines = [
        f"Initialized Pawly workspace at {ws_dir} (spec: {args.spec})",
        f"Registered {registered_skills} starter skill(s) and {registered_docs} policy doc(s) locally (zero source upload).",
    ]
    if created:
        lines.append("Created:")
        lines.extend(f"  - {p}" for p in created)
    lines.append("Next:")
    lines.append("  pawly login")
    lines.append('  pawly achieve "find wireless headphones under 350 USD and place an order"')
    lines.append("  pawly mcp   # attach to Cursor / Claude Code (no config flag needed)")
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
            f"Connected to Pawly Cloud at {cloud_url}",
        ]
        _emit(payload, as_json=args.json, human_lines=lines)
        return 0

    def _announce(url: str) -> None:
        if not args.json:
            print("Opening browser to connect Pawly CLI to Pawly Cloud...")
            print(f"If your browser does not open automatically, visit:\n  {url}\n")

    result = run_browser_login(
        cloud_url=cloud_url,
        open_browser=not args.no_browser,
        on_url_ready=_announce,
    )
    lines = [
        f"Authorized! Saved Pawly Cloud API key ({result['api_key_masked']}) to {result['credentials_path']}",
        f"Project: {result.get('project') or 'Pawly CLI'}",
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
        "credentials_path": str(credentials_file_path()),
    }
    if key:
        lines = [
            f"Authenticated to Pawly Cloud ({cloud_url})",
            f"  API key: {payload['api_key_masked']} (source: {source})",
        ]
        if creds.get("email"):
            lines.append(f"  Account: {creds['email']}")
        if creds.get("project"):
            lines.append(f"  Project: {creds['project']}")
    else:
        lines = [
            f"Not logged in ({cloud_url}).",
            "Run `pawly login` to connect this workspace to Pawly Cloud.",
        ]
    _emit(payload, as_json=args.json, human_lines=lines)
    return 0


def _cmd_billing(args: argparse.Namespace) -> int:
    cloud_url = resolve_cloud_url(args.cloud_url)
    billing_url = f"{cloud_url}/billing/payment-methods?from=cli"
    if not args.no_browser and not args.json:
        webbrowser.open(billing_url, new=2)
    payload = {
        "status": "billing_url_ready",
        "billing_url": billing_url,
    }
    lines = [
        "Open Pawly Cloud Console:",
        f"  {billing_url}",
    ]
    _emit(payload, as_json=args.json, human_lines=lines)
    return 0


def _cmd_register(args: argparse.Namespace) -> int:
    config_path = getattr(args, "config", None)
    if not config_path and not args.path and not args.knowledge and Path("pawly.yaml").exists():
        config_path = "pawly.yaml"

    if config_path:
        app = PawlyApp.from_config(
            config_path,
            workspace=args.workspace if args.workspace != DEFAULT_WORKSPACE else None,
            strict=False,
        )
        report = app.registration_report()
        payload = {
            "status": "registered" if report.passed else "contract_failed",
            "config": str(Path(config_path).resolve()),
            "workspace": str(app.registry.workspace_dir.resolve()),
            "models": app.models,
            "mode": app.mode,
            "report": report.to_dict(),
        }
        lines = [report.summary()]
        if app.models:
            lines.append(f"  BYOM models: {', '.join(app.models)} (mode: {app.mode})")
        _emit(payload, as_json=args.json, human_lines=lines)
        return 0 if report.passed else 2

    if not args.path and not args.knowledge:
        raise ValueError("Provide a skill path (`pawly register ./skills`) or `--knowledge ./policies`.")

    app = PawlyApp(workspace=args.workspace)
    skill_records = app.registry.register_path(args.path) if args.path else []
    kb_docs = 0
    for kp in (args.knowledge or []):
        ks = app.register_knowledge(kp, name=Path(kp).stem or "default")
        kb_docs += ks.doc_count

    report = app.registration_report()
    payload = {
        "status": "registered" if report.passed else "contract_failed",
        "workspace": str(app.registry.workspace_dir.resolve()),
        "skill_count": len(skill_records),
        "knowledge_doc_count": kb_docs,
        "skills": [r.to_dict() for r in skill_records],
        "report": report.to_dict(),
    }
    lines = [report.summary()]
    for rec in skill_records:
        gate = "approval" if rec.requires_handoff else rec.operation
        lines.append(f"  - {rec.name} [{rec.domain} · {rec.format} · {gate}] — {rec.description}")
    _emit(payload, as_json=args.json, human_lines=lines)
    return 0 if report.passed else 2


def _cmd_list(args: argparse.Namespace) -> int:
    registry = LocalRegistry(args.workspace)
    records = registry.list_skills(domain=args.domain)
    payload = {
        "workspace": str(registry.workspace_dir.resolve()),
        "count": len(records),
        "skills": [r.to_dict() for r in records],
    }
    if not records:
        lines = ["No local skills or knowledge docs registered. Run `pawly init --spec all` or `pawly register <path>`."]
    else:
        lines = [f"Registered local items ({len(records)}):"]
        for rec in records:
            gate = "pauses for approval" if rec.requires_handoff else rec.operation
            lines.append(f"  - {rec.name} ({rec.domain} · {rec.format} · {gate})")
            if rec.description:
                lines.append(f"      {rec.description}")
    _emit(payload, as_json=args.json, human_lines=lines)
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    app = PawlyApp(workspace=args.workspace)
    report = app.registration_report()
    key, source = resolve_api_key()
    payload = {
        "ok": report.passed,
        "skill_count": report.skill_count,
        "knowledge_count": report.knowledge_count,
        "error_count": report.error_count,
        "warning_count": report.warning_count,
        "authenticated": bool(key),
        "auth_source": source,
        "issues": [i.to_dict() for i in report.issues],
    }
    lines = [
        f"Pawly Doctor — {report.skill_count} skill(s), {report.knowledge_count} knowledge doc(s) | "
        f"Auth: {'authenticated (' + source + ')' if key else 'not logged in (run pawly login)'}",
    ]
    if not report.issues:
        lines.append("All local skill schemas passed validation.")
    else:
        for issue in report.issues:
            tag = "ERROR" if issue.severity == "error" else "WARN "
            lines.append(f"  [{tag}] {issue.skill} ({issue.rule}): {issue.message}")
    _emit(payload, as_json=args.json, human_lines=lines)
    return 0 if report.passed else 1


def _handle_gate_statuses(result: dict[str, Any], *, as_json: bool) -> int | None:
    status = str(result.get("status") or "")
    if status == "login_required":
        lines = [
            "Connect to Pawly Cloud to continue:",
            "  pawly login",
            f"Or visit: {result.get('login_url')}",
        ]
        _emit(result, as_json=as_json, human_lines=lines)
        return 3
    if status == "payment_required":
        lines = [
            result.get("message") or "Workspace quota reached on Pawly Cloud.",
            "Open Pawly Cloud console to manage workspace limits:",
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
    mode_banner = _format_quota_banner(result)

    lines = [
        f"Goal: {result['query']}",
        f"Engine: {mode_banner} | Status: {status} | Confidence: {pct}% | Latency: {result['latency_ms']} ms",
    ]
    if result.get("assistant_reply"):
        lines.append(f"Summary: {result['assistant_reply']}")

    steps = result.get("steps") or []
    if not steps:
        lines.append(result.get("message") or "No matching actions found.")
    else:
        lines.append("Planned steps:")
        for step in steps:
            flag = " [PAUSES FOR APPROVAL]" if step.get("requires_handoff") else ""
            src_tag = "local" if step.get("source") == "local_skill" else "cloud"
            lines.append(
                f"  {step['step']}. {step['skill']} ({step['domain']} · {step['operation']} · {src_tag} · {round(float(step.get('confidence', 0.8))*100)}%){flag}"
            )
            if step.get("requires_handoff") and step.get("handoff_reason"):
                lines.append(f"     -> {step['handoff_reason']}")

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
    lines = [f"Run: {res.run_id} | Status: {res.status} | Confidence: {pct}% | {banner}"]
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
        lines = [f"Run {res.run_id} remains paused. Pass `--approve` to execute the pending step(s)."]
        _emit(payload, as_json=args.json, human_lines=lines)
        return 2
    lines = [f"Resumed & completed run {res.run_id} locally."]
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


def _cmd_mcp(args: argparse.Namespace) -> int:
    from pawly.server import run_mcp_stdio

    app = _build_app_from_args(args, strict=not getattr(args, "no_strict", False))
    print(app.registration_report().summary(), file=sys.stderr)
    run_mcp_stdio(app)
    return 0


def _cmd_runtime_prompt(args: argparse.Namespace) -> int:
    app = _build_app_from_args(args, strict=False)
    prompt = app.runtime_prompt(lang=args.lang)
    _emit({"lang": args.lang, "prompt": prompt}, as_json=args.json, human_lines=[prompt])
    return 0


def _cmd_agent_prompt(args: argparse.Namespace) -> int:
    payload = {"prompt": _AGENT_PROMPT_TEMPLATE}
    _emit(payload, as_json=args.json, human_lines=[_AGENT_PROMPT_TEMPLATE])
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
        if args.command == "mcp":
            return _cmd_mcp(args)
        if args.command == "runtime-prompt":
            return _cmd_runtime_prompt(args)
        if args.command == "agent-prompt":
            return _cmd_agent_prompt(args)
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
            print(f"Pawly Cloud error ({exc.code}): {exc}", file=sys.stderr)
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
