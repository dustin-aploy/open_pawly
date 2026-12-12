"""Pawly Skill Contract Validator & Registration Diagnostic Report (zero dependencies).

Every skill registered into a `pawly.Runner` is validated against the 6 Pawly Skill Rules
so that Zero-Token Instant Chaining, Cache-Locked Autopilot, and Write Approval Gates work
reliably in production:

  1. `verb_noun_name`           (warning) — descriptive snake_case `verb_noun` name
  2. `clear_description`        (error)   — clear 1-sentence description of what/when/returns
  3. `typed_parameters`         (error/warning) — explicit typed schema (no bare *args/**kwargs)
  4. `explicit_write_approval`  (error)   — sensitive writes must declare `write=True, require_approval=True`
  5. `no_hardcoded_secrets`     (error)   — zero API keys/tokens/passwords in metadata
  6. `structured_output_contract` (warning) — prefer JSON-serializable dict outputs for 0-LLM chaining
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import inspect
import re
from typing import Any, Sequence

from .engine import _RegisteredTool

_GENERIC_NAMES = frozenset({
    "run", "exec", "execute", "helper", "handle", "handler", "process",
    "do_it", "do_stuff", "test", "main", "fn", "func", "tool", "skill", "action",
})
_SENSITIVE_WRITE_RE = re.compile(
    r"(?:^|[\s_-])(pay|payment|checkout|refund|cancel|delete|remove|charge|transfer|payout|wire|send|book|reserve|submit|revoke|terminate|退款|转账|扣款|删除|取消|下单|支付)",
    re.IGNORECASE,
)
_SECRET_LEAK_RE = re.compile(
    r"(sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{16,}|AKIA[0-9A-Z]{16}|pawly_live_[A-Za-z0-9_-]{10,}|Bearer\s+[A-Za-z0-9._-]{16,}|password\s*=\s*['\"][^'\"]+['\"])",
    re.IGNORECASE,
)
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


@dataclass(slots=True)
class SkillContractIssue:
    """One contract validation finding emitted during `runner.register(...)`."""

    skill: str
    severity: str  # "error" | "warning"
    rule: str
    message: str
    suggestion: str = ""

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass(slots=True)
class RegistrationReport:
    """Structured result returned by `runner.register(...)` and `pawly register`."""

    passed: bool
    skills_registered: list[str] = field(default_factory=list)
    knowledge_docs: int = 0
    issues: list[SkillContractIssue] = field(default_factory=list)
    instant_chains: list[str] = field(default_factory=list)
    approval_protected: list[str] = field(default_factory=list)
    nested_write_detected: bool = False

    @property
    def errors(self) -> list[SkillContractIssue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> list[SkillContractIssue]:
        return [i for i in self.issues if i.severity == "warning"]

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "skills_registered": list(self.skills_registered),
            "knowledge_docs": self.knowledge_docs,
            "error_count": len(self.errors),
            "warning_count": len(self.warnings),
            "issues": [i.to_dict() for i in self.issues],
            "instant_chains": list(self.instant_chains),
            "approval_protected": list(self.approval_protected),
            "nested_write_detected": self.nested_write_detected,
        }

    def summary(self) -> str:
        status = "PASSED" if self.passed else "FAILED"
        lines = [
            f"Pawly Registration [{status}]: {len(self.skills_registered)} skill(s), {self.knowledge_docs} knowledge doc(s), "
            f"{len(self.errors)} error(s), {len(self.warnings)} warning(s).",
        ]
        if self.approval_protected:
            lines.append("  Approval-protected writes: " + ", ".join(self.approval_protected))
        if self.instant_chains:
            lines.append("  Discovered Zero-Token Instant Chains (0ms / $0 LLM):")
            for ch in self.instant_chains:
                lines.append(f"    - {ch}")
        for iss in self.issues:
            tag = "ERROR" if iss.severity == "error" else "WARN "
            lines.append(f"  [{tag}] {iss.skill} ({iss.rule}): {iss.message}")
            if iss.suggestion:
                lines.append(f"          Fix: {iss.suggestion}")
        return "\n".join(lines)


class SkillContractError(ValueError):
    """Raised by `runner.register(..., strict=True)` when one or more skills violate Pawly's contract."""

    def __init__(self, report: RegistrationReport) -> None:
        self.report = report
        super().__init__(report.summary())


def _is_meaningful_description(name: str, desc: str) -> bool:
    clean = (desc or "").strip()
    if not clean:
        return False
    norm_name = re.sub(r"[_-]+", " ", name).strip().lower()
    if clean.lower() == name.lower() or clean.lower() == norm_name:
        return False
    cjk_count = len(_CJK_RE.findall(clean))
    if cjk_count >= 6:
        return True
    return len(clean) >= 12


def _discover_instant_chains(tools: Sequence[_RegisteredTool]) -> list[str]:
    """Preview Producer -> Consumer Zero-Token Instant Chains discoverable from registered schemas."""
    single_id_consumers: dict[str, list[str]] = {}
    for t in tools:
        if t.operation != "read":
            continue
        req = list((t.parameters or {}).get("required") or [])
        props = (t.parameters or {}).get("properties") or {}
        if len(req) == 1:
            p = req[0]
            if (props.get(p) or {}).get("type", "string") == "string" and (p == "id" or p.endswith("_id")):
                single_id_consumers.setdefault(p, []).append(t.name)

    chains: list[str] = []
    seen: set[str] = set()
    for prod in tools:
        if prod.operation != "read":
            continue
        haystack = f"{prod.name} {prod.description}".lower()
        for id_key, targets in single_id_consumers.items():
            plural = f"{id_key}s"
            stem = id_key[:-3] if id_key.endswith("_id") else id_key
            matched = (
                id_key in haystack
                or plural in haystack
                or (prod.name.endswith("_search") and id_key == "doc_id")
                or (stem and len(stem) >= 3 and stem in haystack and any(k in prod.name.lower() for k in ("find", "list", "search", "lookup", "get_user")))
            )
            if not matched:
                continue
            for tgt in targets:
                if tgt == prod.name:
                    continue
                edge = f"{prod.name} --({id_key})--> {tgt}"
                if edge not in seen:
                    seen.add(edge)
                    chains.append(edge)
    return chains


def validate_registered_tools(
    tools: Sequence[_RegisteredTool],
    *,
    knowledge_docs: int = 0,
    nested_write_detected: bool = False,
    internal_tool_names: frozenset[str] = frozenset(),
) -> RegistrationReport:
    """Validate all registered skills against the 6 Pawly Skill Rules and build a RegistrationReport."""
    issues: list[SkillContractIssue] = []
    registered_names: list[str] = []
    approval_protected: list[str] = []

    for tool in tools:
        if tool.name in internal_tool_names:
            continue
        registered_names.append(tool.name)
        if tool.requires_approval:
            approval_protected.append(tool.name)

        fn = tool.handler
        meta = getattr(fn, "__pawly_skill__", {}) if fn is not None else {}
        explicit_approval_declared = bool(meta.get("explicit_approval_declared", False)) if isinstance(meta, dict) else False

        # Rule 1: verb_noun_name (warning)
        if tool.name.lower() in _GENERIC_NAMES or "_" not in tool.name:
            issues.append(
                SkillContractIssue(
                    skill=tool.name,
                    severity="warning",
                    rule="verb_noun_name",
                    message=f'Skill name "{tool.name}" is too generic or missing a verb_noun structure.',
                    suggestion='Use descriptive snake_case verb_noun names (e.g. "get_order_details", "issue_refund").',
                )
            )

        # Rule 2: clear_description (error)
        if not _is_meaningful_description(tool.name, tool.description):
            issues.append(
                SkillContractIssue(
                    skill=tool.name,
                    severity="error",
                    rule="clear_description",
                    message="Skill description is missing or too short for reliable routing and grounding.",
                    suggestion='Add a clear 1-sentence description via `@pawly.skill(description="...")` or docstring.',
                )
            )

        # Rule 3: typed_parameters (error for *args/**kwargs or malformed schema; warning for untyped params)
        params = tool.parameters or {}
        if not isinstance(params, dict) or not isinstance(params.get("properties"), dict):
            issues.append(
                SkillContractIssue(
                    skill=tool.name,
                    severity="error",
                    rule="typed_parameters",
                    message="Skill parameter schema must be a JSON Schema object with a `properties` dict.",
                    suggestion="Declare explicit typed parameters or valid JSON Schema `inputSchema`.",
                )
            )
        elif fn is not None and not tool.name.startswith("kb_"):
            try:
                sig = inspect.signature(fn)
                is_generated_openapi = getattr(fn, "__qualname__", "").startswith("_make_openapi_handler.")
                for pname, p in sig.parameters.items():
                    if p.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
                        if not is_generated_openapi:
                            issues.append(
                                SkillContractIssue(
                                    skill=tool.name,
                                    severity="error",
                                    rule="typed_parameters",
                                    message=f'Parameter "*{pname}" uses opaque variadic arguments (*args/**kwargs).',
                                    suggestion="Replace *args/**kwargs with explicit typed arguments (e.g. `order_id: str, amount: float`).",
                                )
                            )
                    elif pname not in {"self", "cls", "context", "ctx"} and p.annotation is inspect.Parameter.empty:
                        issues.append(
                            SkillContractIssue(
                                skill=tool.name,
                                severity="warning",
                                rule="typed_parameters",
                                message=f'Parameter "{pname}" has no Python type annotation (defaulting to string).',
                                suggestion=f'Annotate `{pname}: str` (or `int`/`float`/`bool`/`dict`/`list`) for strict validation.',
                            )
                        )
            except (TypeError, ValueError):
                pass

        # Rule 4: explicit_write_approval (error for sensitive writes without explicit approval declaration)
        text = f"{tool.name} {tool.description}"
        is_sensitive_write = bool(_SENSITIVE_WRITE_RE.search(text)) and (tool.operation == "write" or bool(_SENSITIVE_WRITE_RE.search(tool.name)))
        has_decorator_meta = isinstance(meta, dict) and bool(meta)
        missing_explicit_declaration = (
            (has_decorator_meta and not explicit_approval_declared)
            or (not has_decorator_meta and not tool.requires_approval)
        )
        if is_sensitive_write and missing_explicit_declaration:
            issues.append(
                SkillContractIssue(
                    skill=tool.name,
                    severity="error",
                    rule="explicit_write_approval",
                    message=f'Sensitive write skill "{tool.name}" must explicitly declare its approval policy.',
                    suggestion='Add `@pawly.skill(write=True, require_approval=True)` (or explicitly set `require_approval=False` if safe).',
                )
            )

        # Rule 5: no_hardcoded_secrets (error)
        meta_blob = f"{tool.description} {tool.approval_reason or ''} {params}"
        if _SECRET_LEAK_RE.search(meta_blob):
            issues.append(
                SkillContractIssue(
                    skill=tool.name,
                    severity="error",
                    rule="no_hardcoded_secrets",
                    message="Detected potential hardcoded API key, token, or password in skill metadata/description.",
                    suggestion="Remove credentials from descriptions/defaults; read secrets from environment variables inside the handler.",
                )
            )

        # Rule 6: structured_output_contract (warning)
        if fn is not None and not tool.name.startswith("kb_"):
            try:
                ret = inspect.signature(fn).return_annotation
                if ret is None or ret is type(None):
                    issues.append(
                        SkillContractIssue(
                            skill=tool.name,
                            severity="warning",
                            rule="structured_output_contract",
                            message="Skill return annotation is `None`; structured `dict` outputs enable Zero-Token Instant Chaining and audit receipts.",
                            suggestion='Return a JSON-serializable `dict` (e.g. `{"status": "ok", "order_id": "..."}`).',
                        )
                    )
            except (TypeError, ValueError):
                pass

    instant_chains = _discover_instant_chains([t for t in tools if t.name not in internal_tool_names])
    has_errors = any(i.severity == "error" for i in issues)
    return RegistrationReport(
        passed=not has_errors,
        skills_registered=registered_names,
        knowledge_docs=knowledge_docs,
        issues=issues,
        instant_chains=instant_chains,
        approval_protected=approval_protected,
        nested_write_detected=nested_write_detected,
    )


__all__ = [
    "RegistrationReport",
    "SkillContractError",
    "SkillContractIssue",
    "validate_registered_tools",
]
