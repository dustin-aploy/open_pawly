from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

from pawly import __version__
from pawly.decision_engine import DecisionEngine
from pawly.local_registry import LocalRegistry
from pawly.validator.validator import SchemaValidationError

DEFAULT_AUDIT_LOG = "pawly.audit.jsonl"
DEFAULT_WORKSPACE = ".pawly"

_SUBCOMMANDS = frozenset({"init", "register", "list", "try", "run", "receipts", "agent-prompt"})

_EXAMPLE_SKILL_TEMPLATE = '''"""Sample local Pawly skills (zero-upload, runs 100% locally)."""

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
'''

_AGENT_PROMPT_TEMPLATE = """You are working inside a developer repository using Open Pawly (local mode, zero upload).
Follow these exact commands to register and test the developer's local skills without uploading any code or secrets:

1. Ensure the CLI & SDK are installed:
   pip install pawly

2. Initialize a local .pawly workspace (if not present):
   pawly init

3. Register local skills from Python (@pawly.skill), MCP JSON, OpenAPI JSON, SKILL.md, or Pawprint YAML:
   pawly register ./skills --json

4. Test natural-language routing and calibrated safety handoff gates locally:
   pawly try "find wireless headphones under 350 USD and place an order" --json

5. Execute a registered Python skill locally (sensitive writes require --approve):
   pawly run search_products --args '{"query": "headphones", "max_price": 350}' --json
   pawly run place_order --args '{"sku": "WH-1000XM5", "quantity": 1}' --approve --json

6. Inspect local audit receipts:
   pawly receipts --limit 10 --json

Keep all credentials, source code, and receipts local inside .pawly/."""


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
        description="Open Pawly CLI — zero-upload local Skill Registry, AWM routing, and execution boundaries.",
    )
    parser.add_argument("-V", "--version", action="version", version=f"pawly {__version__}")

    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")

    # pawly init
    p_init = subparsers.add_parser("init", help="Initialize a local .pawly workspace and starter @pawly.skill file")
    p_init.add_argument("directory", nargs="?", default=".", help="Project root directory (default: current directory)")
    p_init.add_argument("--workspace", default=None, help="Override local registry directory (default: <dir>/.pawly)")
    p_init.add_argument("--no-example", action="store_true", help="Skip creating skills/example_shop_skill.py")
    p_init.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly register
    p_reg = subparsers.add_parser(
        "register",
        help="Auto-discover and register local Python (@pawly.skill), MCP, OpenAPI, SKILL.md, or Pawprint YAML skills",
    )
    p_reg.add_argument("path", help="File or directory containing local skills")
    p_reg.add_argument("--workspace", default=DEFAULT_WORKSPACE, help="Local registry directory (default: .pawly)")
    p_reg.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly list
    p_list = subparsers.add_parser("list", help="List locally registered skills")
    p_list.add_argument("--domain", default=None, help="Filter by domain (e.g. Commerce, Finance, Developer)")
    p_list.add_argument("--workspace", default=DEFAULT_WORKSPACE, help="Local registry directory (default: .pawly)")
    p_list.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly try
    p_try = subparsers.add_parser("try", help="Try routing a natural-language goal against local skills")
    p_try.add_argument("query", help="Natural-language user goal to route")
    p_try.add_argument("--limit", type=int, default=5, help="Max matched steps (default: 5)")
    p_try.add_argument("--workspace", default=DEFAULT_WORKSPACE, help="Local registry directory (default: .pawly)")
    p_try.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # pawly run
    p_run = subparsers.add_parser("run", help="Run a registered local Python skill under Pawly safety boundaries")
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
        example_file = skills_dir / "example_shop_skill.py"
        if not example_file.exists():
            example_file.write_text(_EXAMPLE_SKILL_TEMPLATE, encoding="utf-8")
            created.append(str(example_file))
        recs = registry.register_path(example_file)
        registered_count = len(recs)

    payload = {
        "status": "initialized",
        "workspace": str(ws_dir),
        "created": created,
        "registered_skills": registered_count,
        "next_steps": [
            "pawly list",
            'pawly try "find wireless headphones under 350 USD and place an order"',
            "pawly register ./skills",
        ],
    }
    lines = [
        f"Initialized local Pawly workspace at {ws_dir}",
        f"Registered {registered_count} starter local skill(s) (zero upload).",
    ]
    if created:
        lines.append("Created:")
        lines.extend(f"  - {p}" for p in created)
    lines.append("Next:")
    lines.append('  pawly try "find wireless headphones under 350 USD and place an order"')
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
        lines = [f"No supported skills discovered under {args.path}."]
    else:
        lines = [f"Registered {len(records)} local skill(s) into {registry.registry_path}:"]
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
        lines = ["No local skills registered. Run `pawly init` or `pawly register <path>`."]
    else:
        lines = [f"Local skills ({len(records)}):"]
        for rec in records:
            gate = "pauses for approval" if rec.requires_handoff else rec.operation
            lines.append(f"  - {rec.name} ({rec.domain} · {rec.format} · {gate})")
            if rec.description:
                lines.append(f"      {rec.description}")
    _emit(payload, as_json=args.json, human_lines=lines)
    return 0


def _cmd_try(args: argparse.Namespace) -> int:
    registry = LocalRegistry(args.workspace)
    result = registry.try_query(args.query, limit=args.limit)
    pct = round(float(result["confidence"]) * 100)
    status = result["status"]
    lines = [
        f"Goal: {result['query']}",
        f"Status: {status} | Confidence: {pct}% | Latency: {result['latency_ms']} ms",
    ]
    if not result["steps"]:
        lines.append(result.get("message") or "No matching local skills found.")
    else:
        lines.append("Matched plan:")
        for step in result["steps"]:
            flag = " [PAUSES FOR APPROVAL]" if step["requires_handoff"] else ""
            lines.append(
                f"  {step['step']}. {step['skill']} ({step['domain']} · {step['operation']} · {round(step['confidence']*100)}%){flag}"
            )
            if step["requires_handoff"] and step.get("handoff_reason"):
                lines.append(f"     -> {step['handoff_reason']}")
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
            f"Re-run with `--approve` to execute locally.",
        ]
        _emit(result, as_json=args.json, human_lines=lines)
        return 2

    lines = [
        f"Executed `{result['skill']}` in {result['latency_ms']} ms (status: {result['status']}).",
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

    # 100% backward compatibility with legacy flag-based invocation:
    # `pawly --agent card.yaml --task ... --action ... --confidence 0.9`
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
    except Exception as exc:
        if getattr(args, "json", False):
            print(json.dumps({"error": str(exc)}), file=sys.stderr)
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
