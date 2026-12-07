"""High-level production Python SDK for Open Pawly (Cloud Brain, Local Hands).

5-line production integration:

    import pawly

    @pawly.skill(domain="Commerce", description="Search local catalog products by query and max price.")
    def search_products(query: str, max_price: float = 350.0) -> dict:
        return {"results": [...]}

    @pawly.skill(domain="Commerce", description="Place an order (requires user approval).", operation="write", requires_handoff=True)
    def place_order(sku: str, quantity: int = 1) -> dict:
        return {"status": "order_submitted", "sku": sku, "quantity": quantity}

    app = pawly.connect(skills=[search_products, place_order])
    res = app.achieve("Find wireless headphones under 350 USD and place an order")
    if res.status == "handoff_required":
        final = app.resume(res.run_id, approved=True, arguments={"sku": "WH-1000XM5"})
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import inspect
import json
from pathlib import Path
import re
from typing import Any, Callable, Iterable
import uuid

from .cloud_client import CloudAWMClient
from .local_registry import LocalRegistry, LocalSkillRecord

_GENERIC_NAMES = frozenset({"run", "helper", "handle", "execute", "process", "do_it", "do_stuff", "test", "main", "fn", "func"})
_SECRET_LEAK_RE = re.compile(
    r"(sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{16,}|pawly_live_[A-Za-z0-9_-]{10,}|pypi-[A-Za-z0-9_-]{20,}|password\s*=\s*['\"][^'\"]+['\"])",
    re.IGNORECASE,
)
_SENSITIVE_WRITE_RE = re.compile(
    r"\b(pay|payment|checkout|refund|cancel|delete|charge|transfer|payout|wire|send|order|submit)\b",
    re.IGNORECASE,
)


@dataclass(slots=True)
class SkillValidationIssue:
    skill: str
    severity: str  # error | warning
    rule: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass(slots=True)
class AchieveResult:
    run_id: str
    goal: str
    status: str  # completed | handoff_required | login_required | payment_required | planned | no_match
    confidence: float
    plan: dict[str, Any]
    executed_steps: list[dict[str, Any]] = field(default_factory=list)
    pending_handoff: dict[str, Any] | None = None
    receipt_path: str = ""
    message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def validate_local_skills(records: Iterable[LocalSkillRecord]) -> list[SkillValidationIssue]:
    """Check registered local skills against the 6-Point Pawly Skill Spec Contract."""
    issues: list[SkillValidationIssue] = []
    for rec in records:
        # Rule 1: Verb-noun snake_case name
        if rec.name in _GENERIC_NAMES or "_" not in rec.name:
            issues.append(
                SkillValidationIssue(
                    skill=rec.name,
                    severity="warning",
                    rule="verb_noun_name",
                    message=f'Use a descriptive verb_noun snake_case name (e.g. "search_products", "issue_refund") instead of "{rec.name}".',
                )
            )
        # Rule 2: Clear 1-sentence description
        if len((rec.description or "").strip()) < 16 or rec.description.strip().lower() == rec.label.strip().lower():
            issues.append(
                SkillValidationIssue(
                    skill=rec.name,
                    severity="error",
                    rule="clear_description",
                    message="Add a clear 1-sentence description stating what the skill does, when to use it, and what it returns.",
                )
            )
        # Rule 3: Explicit parameter schema for Python/MCP tools
        if rec.format in {"python_skill", "mcp_tool"} and not rec.parameters:
            issues.append(
                SkillValidationIssue(
                    skill=rec.name,
                    severity="warning",
                    rule="typed_parameters",
                    message="Declare typed parameters so Pawly AWM and calling agents can bind inputs cleanly.",
                )
            )
        # Rule 4: Sensitive writes must declare requires_handoff=True
        if rec.operation == "write" and _SENSITIVE_WRITE_RE.search(f"{rec.name} {rec.description}") and not rec.requires_handoff:
            issues.append(
                SkillValidationIssue(
                    skill=rec.name,
                    severity="error",
                    rule="write_requires_handoff",
                    message="Sensitive write/financial skills must declare `requires_handoff=True` (or `require_user_confirmation: true`).",
                )
            )
        # Rule 5: Never leak hardcoded secrets into metadata/descriptions
        if _SECRET_LEAK_RE.search(f"{rec.description} {rec.handoff_reason or ''}"):
            issues.append(
                SkillValidationIssue(
                    skill=rec.name,
                    severity="error",
                    rule="no_secret_in_metadata",
                    message="Potential secret/token detected in skill metadata! Keep credentials in local environment variables only.",
                )
            )
    return issues


def _filter_callable_kwargs(fn: Callable[..., Any], provided: dict[str, Any], goal: str) -> tuple[dict[str, Any], list[str]]:
    """Bind arguments safely to a local Python skill function; returns `(kwargs, missing_required)`."""
    sig = inspect.signature(fn)
    accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
    bound: dict[str, Any] = {}
    missing: list[str] = []

    for pname, param in sig.parameters.items():
        if param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
            continue
        if pname in {"self", "cls", "context", "ctx"}:
            continue
        if pname in provided:
            bound[pname] = provided[pname]
        elif pname in {"query", "goal", "prompt", "objective", "text"}:
            bound[pname] = goal
        elif param.default is inspect.Parameter.empty:
            missing.append(pname)

    if accepts_var_kw:
        for k, v in provided.items():
            if k not in bound:
                bound[k] = v
    return bound, missing


class PawlyApp:
    """Production Pawly runtime combining Pawly Cloud AWM planning with local skill execution."""

    def __init__(
        self,
        *,
        skills: Iterable[Callable[..., Any]] | None = None,
        skills_dir: str | Path | None = None,
        workspace: str | Path = ".pawly",
        api_key: str | None = None,
        cloud_url: str | None = None,
        client: CloudAWMClient | None = None,
    ) -> None:
        self.registry = LocalRegistry(workspace)
        self.api_key = api_key
        self.cloud_url = cloud_url
        self._client = client
        self._runs_dir = self.registry.workspace_dir / "runs"

        if skills_dir is not None:
            self.registry.register_path(skills_dir)
        if skills is not None:
            for fn in skills:
                self.registry.register_function(fn)

    def register(self, func_or_path: Callable[..., Any] | str | Path) -> Any:
        if callable(func_or_path):
            return self.registry.register_function(func_or_path)
        return self.registry.register_path(func_or_path)

    def validate(self) -> list[SkillValidationIssue]:
        return validate_local_skills(self.registry.list_skills())

    def route(
        self,
        goal: str,
        *,
        domain: str | None = None,
        limit: int = 5,
        requires_paid_skill: bool = False,
        user_id: str | None = None,
    ) -> dict[str, Any]:
        """Plan a goal using Pawly Cloud AWM (schema-only, dry-run without side effects)."""
        return self.registry.route(
            goal,
            domain=domain,
            limit=limit,
            api_key=self.api_key,
            cloud_url=self.cloud_url,
            requires_paid_skill=requires_paid_skill,
            user_id=user_id,
            client=self._client,
        )

    def _cloud_client(self) -> CloudAWMClient:
        return self._client or CloudAWMClient(api_key=self.api_key, cloud_url=self.cloud_url)

    def remember(
        self,
        user_id: str,
        key: str,
        value: Any,
        *,
        category: str = "preference",
    ) -> dict[str, Any]:
        """Persist a per-user preference/memory in Pawly Cloud for user-aware AWM routing."""
        return self._cloud_client().manage_memory(
            action="set",
            user_id=user_id,
            key=key,
            value=value,
            category=category,
        )

    def memories(self, user_id: str) -> dict[str, Any]:
        """Fetch persistent per-user memories, choices, and connected account summaries from Pawly Cloud."""
        return self._cloud_client().manage_memory(action="list", user_id=user_id)

    def forget(
        self,
        user_id: str,
        *,
        key: str = "",
        memory_id: str = "",
        clear_all: bool = False,
    ) -> dict[str, Any]:
        """Delete one or all persistent memories for a user in Pawly Cloud."""
        return self._cloud_client().manage_memory(
            action="clear" if clear_all else "delete",
            user_id=user_id,
            key=key,
            memory_id=memory_id,
        )

    def _save_run_state(self, run_id: str, state: dict[str, Any]) -> None:
        self._runs_dir.mkdir(parents=True, exist_ok=True)
        (self._runs_dir / f"{run_id}.json").write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    def _load_run_state(self, run_id: str) -> dict[str, Any]:
        path = self._runs_dir / f"{run_id}.json"
        if not path.exists():
            raise FileNotFoundError(f'Run "{run_id}" not found under {self._runs_dir}.')
        return json.loads(path.read_text(encoding="utf-8"))

    def achieve(
        self,
        goal: str,
        *,
        arguments: dict[str, Any] | None = None,
        approved: bool = False,
        domain: str | None = None,
        limit: int = 5,
        requires_paid_skill: bool = False,
        user_id: str | None = None,
    ) -> AchieveResult:
        """End-to-end production execution: Cloud AWM plans -> local safe reads run -> writes pause for approval."""
        run_id = f"run_{uuid.uuid4().hex[:12]}"
        plan = self.route(
            goal,
            domain=domain,
            limit=limit,
            requires_paid_skill=requires_paid_skill,
            user_id=user_id,
        )
        plan_status = str(plan.get("status") or "ready")
        receipt_path = str(plan.get("receipt_path") or self.registry.receipts_path.resolve())

        if plan_status in {"login_required", "payment_required", "no_match"}:
            return AchieveResult(
                run_id=run_id,
                goal=goal,
                status=plan_status,
                confidence=float(plan.get("confidence") or 0.0),
                plan=plan,
                receipt_path=receipt_path,
                message=str(plan.get("message") or ""),
            )

        steps = list(plan.get("steps") or [])
        provided_args = dict(arguments or {})
        executed: list[dict[str, Any]] = []

        for idx, step in enumerate(steps):
            skill_name = str(step.get("skill") or "")
            rec = self.registry.get(skill_name)
            requires_handoff = bool(step.get("requires_handoff") or (rec.requires_handoff if rec else False))

            if requires_handoff and not approved:
                pending = {
                    "step": step.get("step", idx + 1),
                    "skill": skill_name,
                    "label": step.get("label") or skill_name,
                    "domain": step.get("domain") or (rec.domain if rec else "Developer"),
                    "operation": step.get("operation") or "write",
                    "reason": step.get("handoff_reason") or (rec.handoff_reason if rec else "Requires explicit user approval."),
                    "parameters": [asdict(p) for p in rec.parameters] if rec else [],
                }
                self._save_run_state(
                    run_id,
                    {
                        "run_id": run_id,
                        "goal": goal,
                        "created_at": datetime.now(timezone.utc).isoformat(),
                        "plan": plan,
                        "executed_steps": executed,
                        "remaining_steps": steps[idx:],
                        "arguments": provided_args,
                    },
                )
                return AchieveResult(
                    run_id=run_id,
                    goal=goal,
                    status="handoff_required",
                    confidence=float(plan.get("confidence") or 0.0),
                    plan=plan,
                    executed_steps=executed,
                    pending_handoff=pending,
                    receipt_path=receipt_path,
                    message=str(pending["reason"]),
                )

            if rec is None or rec.format != "python_skill":
                executed.append(
                    {
                        "skill": skill_name,
                        "status": "planned_only",
                        "format": rec.format if rec else str(step.get("format") or "pawly_awm"),
                        "note": "Schema-only spec (MCP/OpenAPI/SKILL.md/YAML); dispatch via your runtime adapter.",
                    }
                )
                continue

            # Resolve arguments cleanly for executable local Python skills
            handler = self.registry._load_handler(rec)
            per_skill_args = provided_args.get(skill_name) if isinstance(provided_args.get(skill_name), dict) else provided_args
            bound_kwargs, missing = _filter_callable_kwargs(handler, per_skill_args, goal)
            if missing:
                executed.append(
                    {
                        "skill": skill_name,
                        "status": "awaiting_arguments",
                        "missing_parameters": missing,
                        "note": f"Pass required parameter(s) {missing} via arguments={{...}} to execute `{skill_name}`.",
                    }
                )
                continue

            run_out = self.registry.run(skill_name, bound_kwargs, approved=approved)
            executed.append(
                {
                    "skill": skill_name,
                    "status": run_out["status"],
                    "latency_ms": run_out["latency_ms"],
                    "result": run_out["result"],
                }
            )

        final_status = "completed" if any(e.get("status") == "completed" for e in executed) else "planned"
        return AchieveResult(
            run_id=run_id,
            goal=goal,
            status=final_status,
            confidence=float(plan.get("confidence") or 0.0),
            plan=plan,
            executed_steps=executed,
            receipt_path=receipt_path,
            message=str(plan.get("assistant_reply") or "Goal completed."),
        )

    def resume(
        self,
        run_id: str,
        *,
        approved: bool = True,
        arguments: dict[str, Any] | None = None,
    ) -> AchieveResult:
        """Resume a paused `handoff_required` run after explicit user approval."""
        state = self._load_run_state(run_id)
        goal = str(state["goal"])
        plan = dict(state["plan"])
        executed = list(state.get("executed_steps") or [])
        remaining = list(state.get("remaining_steps") or [])
        merged_args = {**(state.get("arguments") or {}), **(arguments or {})}
        receipt_path = str(plan.get("receipt_path") or self.registry.receipts_path.resolve())

        if not approved:
            return AchieveResult(
                run_id=run_id,
                goal=goal,
                status="handoff_required",
                confidence=float(plan.get("confidence") or 0.0),
                plan=plan,
                executed_steps=executed,
                pending_handoff=remaining[0] if remaining else None,
                receipt_path=receipt_path,
                message="Approval was not granted; sensitive step remains paused.",
            )

        for step in remaining:
            skill_name = str(step.get("skill") or "")
            rec = self.registry.get(skill_name)
            if rec is None or rec.format != "python_skill":
                executed.append(
                    {
                        "skill": skill_name,
                        "status": "approved_planned_only",
                        "format": rec.format if rec else str(step.get("format") or "pawly_awm"),
                    }
                )
                continue
            handler = self.registry._load_handler(rec)
            per_skill_args = merged_args.get(skill_name) if isinstance(merged_args.get(skill_name), dict) else merged_args
            bound_kwargs, missing = _filter_callable_kwargs(handler, per_skill_args, goal)
            if missing:
                executed.append(
                    {
                        "skill": skill_name,
                        "status": "awaiting_arguments",
                        "missing_parameters": missing,
                    }
                )
                continue
            run_out = self.registry.run(skill_name, bound_kwargs, approved=True)
            executed.append(
                {
                    "skill": skill_name,
                    "status": run_out["status"],
                    "latency_ms": run_out["latency_ms"],
                    "result": run_out["result"],
                }
            )

        return AchieveResult(
            run_id=run_id,
            goal=goal,
            status="completed",
            confidence=float(plan.get("confidence") or 0.0),
            plan=plan,
            executed_steps=executed,
            receipt_path=receipt_path,
            message="Approved steps completed locally.",
        )


def connect(
    *,
    skills: Iterable[Callable[..., Any]] | None = None,
    skills_dir: str | Path | None = None,
    workspace: str | Path = ".pawly",
    api_key: str | None = None,
    cloud_url: str | None = None,
    client: CloudAWMClient | None = None,
) -> PawlyApp:
    """Create a production PawlyApp connecting local skills/specs to Pawly Cloud AWM."""
    return PawlyApp(
        skills=skills,
        skills_dir=skills_dir,
        workspace=workspace,
        api_key=api_key,
        cloud_url=cloud_url,
        client=client,
    )
