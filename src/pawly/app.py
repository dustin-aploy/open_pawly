"""High-level Python SDK for Pawly — Agent System 1 powered by core ~20ms AWM.

Register local skills & knowledge bases once (`pawly.register`), then plug Pawly's
2 takeover tools (`app.takeover_callables()` / `app.openai_tools()`) directly into
your existing Agent (LangGraph, OpenAI Agents SDK, CrewAI, or custom LLM loops):

    import pawly
    from langgraph.prebuilt import create_react_agent

    @pawly.skill(description="Search catalog products by query and max price.")
    def search_products(query: str, max_price: float = 350.0) -> dict:
        return {"results": [...]}

    @pawly.skill(
        description="Place a checkout order (pauses for user approval).",
        write=True,
        require_approval=True,
    )
    def place_order(sku: str, quantity: int = 1) -> dict:
        return {"status": "order_submitted", "sku": sku, "quantity": quantity}

    # 1. Unified registration (Python functions, folders, OpenAPI, MCP, SKILL.md, policies)
    app = pawly.register(
        skills=[search_products, place_order],
        knowledge="./policies",
    )

    # 2. Plug into your existing Agent (only 2 tools exposed, 0-byte prompt invasion)
    agent = create_react_agent(
        model="openai:gpt-6-luna",
        tools=app.takeover_callables(),
        prompt=YOUR_SYSTEM_PROMPT,
    )
    res = agent.invoke({"messages": [("user", "Find headphones under $350 and place an order")]})
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import inspect
import json
from pathlib import Path
import re
from time import perf_counter
from typing import Any, Callable, Iterable, Mapping
from urllib import error as urllib_error, parse as urllib_parse, request as urllib_request
import uuid

from .cloud_client import CloudAWMClient
from .knowledge import KnowledgeSource, knowledge as build_knowledge
from .local_registry import LocalRegistry, LocalSkillRecord, _slug_name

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
class RegistrationReport:
    """Summary emitted by `register()` / `pawly register --config pawly.yaml`."""

    passed: bool
    skill_count: int
    knowledge_count: int
    approval_protected: list[str] = field(default_factory=list)
    issues: list[SkillValidationIssue] = field(default_factory=list)

    @property
    def error_count(self) -> int:
        return sum(1 for i in self.issues if i.severity == "error")

    @property
    def warning_count(self) -> int:
        return sum(1 for i in self.issues if i.severity == "warning")

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "skill_count": self.skill_count,
            "knowledge_count": self.knowledge_count,
            "error_count": self.error_count,
            "warning_count": self.warning_count,
            "approval_protected": list(self.approval_protected),
            "issues": [i.to_dict() for i in self.issues],
        }

    def summary(self) -> str:
        status = "PASSED" if self.passed else "FAILED"
        lines = [
            f"Pawly Registration [{status}]: {self.skill_count} skill(s), {self.knowledge_count} knowledge doc(s), "
            f"{self.error_count} error(s), {self.warning_count} warning(s)."
        ]
        if self.approval_protected:
            lines.append(f"  Approval-protected writes: {', '.join(self.approval_protected)}")
        for issue in self.issues:
            tag = "ERROR" if issue.severity == "error" else "WARN "
            lines.append(f"  [{tag}] {issue.skill} ({issue.rule}): {issue.message}")
        return "\n".join(lines)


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


@dataclass(slots=True)
class PendingApproval:
    id: str
    tool: str
    arguments: dict[str, Any] = field(default_factory=dict)
    reason: str = ""
    session_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class RunOutcome:
    """Clean 3-state wrapper returned by the thin cloud-backed `pawly.runner(...)` facade."""

    status: str  # completed | needs_approval | login_required | payment_required | planned | no_match
    reply: str = ""
    run_id: str = ""
    approval: PendingApproval | None = None
    executed_steps: list[dict[str, Any]] = field(default_factory=list)
    plan: dict[str, Any] = field(default_factory=dict)
    receipt_path: str = ""

    @property
    def needs_approval(self) -> bool:
        return self.status == "needs_approval"

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reply": self.reply,
            "run_id": self.run_id,
            "approval": self.approval.to_dict() if self.approval else None,
            "executed_steps": list(self.executed_steps),
            "plan": dict(self.plan),
            "receipt_path": self.receipt_path,
        }


def validate_local_skills(records: Iterable[LocalSkillRecord]) -> list[SkillValidationIssue]:
    """Validate locally registered skill schemas before connecting to Pawly Cloud."""
    issues: list[SkillValidationIssue] = []
    for rec in records:
        if rec.operation == "knowledge":
            continue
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
                    message="Declare typed parameters so Pawly Cloud and calling agents can bind inputs cleanly.",
                )
            )
        # Rule 4: Sensitive writes must declare requires_handoff=True
        if rec.operation == "write" and _SENSITIVE_WRITE_RE.search(f"{rec.name} {rec.description}") and not rec.requires_handoff:
            issues.append(
                SkillValidationIssue(
                    skill=rec.name,
                    severity="error",
                    rule="write_requires_handoff",
                    message="Sensitive write/financial skills must declare `require_approval=True` (or `requires_handoff=True`).",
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


def _search_local_knowledge(
    rec: LocalSkillRecord,
    query: str,
    knowledge_sources: list[KnowledgeSource],
) -> dict[str, Any]:
    """Execute zero-dependency local retrieval for a registered knowledge document or retriever."""
    for ks in knowledge_sources:
        if ks.retriever is not None and _slug_name(f"kb_{ks.name}") == rec.name:
            out = ks.retriever(query)
            return {"skill": rec.name, "title": rec.label, "query": query, "result": out}

    source_path = Path(rec.source_path) if rec.source_path else None
    if source_path is None or not source_path.exists() or not source_path.is_file():
        return {
            "skill": rec.name,
            "title": rec.label,
            "query": query,
            "excerpts": [rec.description],
        }

    text = source_path.read_text(encoding="utf-8", errors="ignore").strip()
    tokens = [t for t in re.findall(r"[a-z0-9\u4e00-\u9fff]{2,}", query.lower()) if len(t) >= 2]
    raw_blocks = [c.strip() for c in re.split(r"\n\s*\n+", text) if c.strip()] or [text]
    chunks: list[str] = []
    pending_heading = ""
    for block in raw_blocks:
        if block.startswith("#") and "\n" not in block and len(block) < 120:
            pending_heading = f"{pending_heading}\n{block}".strip() if pending_heading else block
        else:
            chunks.append(f"{pending_heading}\n{block}".strip() if pending_heading else block)
            pending_heading = ""
    if pending_heading:
        chunks.append(pending_heading)
    scored: list[tuple[int, int, str]] = []
    for idx, chunk in enumerate(chunks):
        low = chunk.lower()
        hits = sum(1 for tok in tokens if tok in low)
        scored.append((hits, -idx, chunk))
    scored.sort(reverse=True)
    top_chunks = [c[:500] for _, _, c in scored[:3]]
    return {
        "skill": rec.name,
        "title": rec.label,
        "source": str(source_path),
        "query": query,
        "excerpts": top_chunks,
    }


def _execute_openapi_http(
    rec: LocalSkillRecord,
    provided_args: dict[str, Any],
    *,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """Execute a registered OpenAPI HTTP operation locally using Python stdlib urllib."""
    spec_path = Path(rec.source_path) if rec.source_path else None
    if spec_path is None or not spec_path.exists():
        return {
            "skill": rec.name,
            "status": "planned_only",
            "format": "openapi_http",
            "note": "OpenAPI spec file not found on disk; bind a local handler via app.bind(name, fn).",
        }
    try:
        spec = json.loads(spec_path.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return {
            "skill": rec.name,
            "status": "planned_only",
            "format": "openapi_http",
            "note": "Could not parse OpenAPI JSON; bind a local handler via app.bind(name, fn).",
        }

    servers = spec.get("servers") if isinstance(spec, dict) else None
    base_url = ""
    if isinstance(servers, list) and servers and isinstance(servers[0], dict):
        base_url = str(servers[0].get("url") or "").strip().rstrip("/")
    if not base_url or not base_url.startswith(("http://", "https://")):
        return {
            "skill": rec.name,
            "status": "planned_only",
            "format": "openapi_http",
            "note": "OpenAPI spec has no http(s) servers[0].url; add a server URL or bind a handler via app.bind(name, fn).",
        }

    matched_method = ""
    matched_path = ""
    matched_op: dict[str, Any] = {}
    for rpath, methods in (spec.get("paths") or {}).items():
        if not isinstance(methods, dict):
            continue
        for method, op_obj in methods.items():
            if not isinstance(op_obj, dict):
                continue
            op_id = str(op_obj.get("operationId") or f"{method}_{rpath}").strip()
            if _slug_name(op_id) == rec.name:
                matched_method = method.upper()
                matched_path = str(rpath)
                matched_op = op_obj
                break
        if matched_method:
            break

    if not matched_method:
        return {
            "skill": rec.name,
            "status": "planned_only",
            "format": "openapi_http",
            "note": f'Operation "{rec.name}" not found in {spec_path.name}.',
        }

    args = dict(provided_args or {})
    missing_path: list[str] = []
    final_path = matched_path
    for pname in re.findall(r"\{([^}]+)\}", matched_path):
        if pname in args and args[pname] not in (None, ""):
            final_path = final_path.replace("{" + pname + "}", urllib_parse.quote(str(args.pop(pname)), safe=""))
        else:
            missing_path.append(pname)
    if missing_path:
        return {
            "skill": rec.name,
            "status": "awaiting_arguments",
            "format": "openapi_http",
            "missing_parameters": missing_path,
            "note": f"Pass required path parameter(s) {missing_path} to call {matched_method} {matched_path}.",
        }

    url = f"{base_url}{final_path}"
    body_bytes: bytes | None = None
    headers = {"Accept": "application/json", "User-Agent": "pawly-sdk/0.7"}
    if matched_method in {"GET", "DELETE", "HEAD"}:
        if args:
            url = f"{url}?{urllib_parse.urlencode({k: str(v) for k, v in args.items()})}"
    else:
        body_bytes = json.dumps(args, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"

    t0 = perf_counter()
    req = urllib_request.Request(url, data=body_bytes, headers=headers, method=matched_method)
    try:
        with urllib_request.urlopen(req, timeout=timeout) as resp:
            raw_resp = resp.read().decode("utf-8", errors="ignore")
            try:
                parsed_resp: Any = json.loads(raw_resp) if raw_resp.strip() else {}
            except json.JSONDecodeError:
                parsed_resp = {"text": raw_resp[:2000]}
            return {
                "skill": rec.name,
                "status": "completed",
                "format": "openapi_http",
                "http_status": int(getattr(resp, "status", 200)),
                "latency_ms": max(1, round((perf_counter() - t0) * 1000)),
                "result": parsed_resp,
            }
    except urllib_error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="ignore")[:500]
        return {
            "skill": rec.name,
            "status": "error",
            "format": "openapi_http",
            "http_status": int(exc.code),
            "latency_ms": max(1, round((perf_counter() - t0) * 1000)),
            "error": err_body or str(exc),
        }
    except Exception as exc:
        return {
            "skill": rec.name,
            "status": "error",
            "format": "openapi_http",
            "latency_ms": max(1, round((perf_counter() - t0) * 1000)),
            "error": str(exc),
        }


def _parse_simple_config(path: Path) -> dict[str, Any]:
    """Parse JSON or flat/list YAML config (`pawly.yaml`) with zero third-party dependencies."""
    raw = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError(f"Config file must contain a top-level object: {path}")
        return data

    result: dict[str, Any] = {}
    current_key: str | None = None
    for raw_line in raw.splitlines():
        line = raw_line.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        stripped = line.strip()
        if stripped.startswith("- ") and current_key is not None:
            val = stripped[2:].strip().strip('"').strip("'")
            existing = result.get(current_key)
            if not isinstance(existing, list):
                existing = []
                result[current_key] = existing
            existing.append(val)
            continue
        if ":" in stripped and not line.startswith((" ", "\t")):
            key, _, rest = stripped.partition(":")
            key = key.strip()
            val = rest.strip().strip('"').strip("'")
            current_key = key
            if val == "":
                result[key] = []
            elif val.lower() in {"true", "false"}:
                result[key] = val.lower() == "true"
            elif val.startswith("[") and val.endswith("]"):
                items = [x.strip().strip('"').strip("'") for x in val[1:-1].split(",") if x.strip()]
                result[key] = items
            else:
                result[key] = val
    return result


class PawlyApp:
    """Thin Pawly SDK client connecting locally registered skills & knowledge bases to Pawly Cloud."""

    def __init__(
        self,
        *,
        skills: Iterable[Any] | None = None,
        skills_dir: str | Path | None = None,
        knowledge: Any = None,
        handlers: Mapping[str, Callable[..., Any]] | None = None,
        models: Iterable[str] | None = None,
        mode: str | None = None,
        workspace: str | Path = ".pawly",
        api_key: str | None = None,
        cloud_url: str | None = None,
        client: CloudAWMClient | None = None,
    ) -> None:
        self.registry = LocalRegistry(workspace)
        self.api_key = api_key
        self.cloud_url = cloud_url
        self._client = client
        self.models: list[str] = [str(m).strip() for m in (models or []) if str(m).strip()]
        self.mode: str = (mode or "router").strip()
        self.knowledge_sources: list[KnowledgeSource] = []
        self._runs_dir = self.registry.workspace_dir / "runs"

        if skills_dir is not None:
            self.registry.register_path(skills_dir)
        if skills is not None:
            for item in skills:
                self._register_one_skill(item)
        if knowledge is not None:
            self.register_knowledge(knowledge)
        if handlers:
            for name, fn in handlers.items():
                self.bind(name, fn)

    def bind(self, skill_name: str, handler: Callable[..., Any]) -> "PawlyApp":
        """Bind a local Python callable to any registered skill spec (MCP/OpenAPI/SKILL.md/YAML)."""
        if not callable(handler):
            raise TypeError(f"Handler for '{skill_name}' must be callable.")
        key = _slug_name(skill_name)
        self.registry._live_handlers[key] = handler
        self.registry._live_handlers[skill_name] = handler
        return self

    def _register_one_skill(self, item: Any) -> Any:
        if callable(item):
            return self.registry.register_function(item)
        if isinstance(item, (str, Path)):
            return self.registry.register_path(item)
        raise TypeError(f"Unsupported skill item type: {type(item).__name__}")

    def register(
        self,
        func_or_path: Callable[..., Any] | str | Path | None = None,
        *,
        skills: Iterable[Any] | None = None,
        knowledge: Any = None,
        strict: bool = False,
    ) -> RegistrationReport:
        """Register local skill(s) and/or knowledge source(s) and return a validation report."""
        if func_or_path is not None:
            self._register_one_skill(func_or_path)
        if skills is not None:
            for item in skills:
                self._register_one_skill(item)
        if knowledge is not None:
            self.register_knowledge(knowledge)
        report = self.registration_report()
        if strict and not report.passed:
            raise ValueError(report.summary())
        return report

    def register_knowledge(
        self,
        source: Any,
        *,
        name: str = "default",
        description: str = "",
    ) -> KnowledgeSource:
        """Register a local knowledge folder, doc list, or external RAG connector (manifest-only)."""
        ks = build_knowledge(source, name=name, description=description)
        self.knowledge_sources.append(ks)
        self.registry.register_records(ks.to_registry_records())
        return ks

    @classmethod
    def from_config(
        cls,
        config_path: str | Path,
        *,
        workspace: str | Path | None = None,
        api_key: str | None = None,
        cloud_url: str | None = None,
        client: CloudAWMClient | None = None,
        strict: bool = False,
    ) -> "PawlyApp":
        """Load declarative `pawly.yaml` / `pawly.json` registering skills, knowledge & BYOM model hints."""
        cfg_file = Path(config_path).resolve()
        cfg = _parse_simple_config(cfg_file)
        base_dir = cfg_file.parent

        ws_val = workspace or cfg.get("workspace") or (base_dir / ".pawly")
        ws_path = Path(ws_val)
        if not ws_path.is_absolute():
            ws_path = (base_dir / ws_path).resolve()

        raw_models = cfg.get("models")
        models = [raw_models] if isinstance(raw_models, str) else list(raw_models or [])
        mode = str(cfg.get("mode") or "router")

        app = cls(
            models=models,
            mode=mode,
            workspace=ws_path,
            api_key=api_key,
            cloud_url=cloud_url,
            client=client,
        )

        raw_skills = cfg.get("skills")
        skill_paths = [raw_skills] if isinstance(raw_skills, str) else list(raw_skills or [])
        for sp in skill_paths:
            resolved = Path(sp) if Path(sp).is_absolute() else (base_dir / sp)
            if resolved.exists():
                app.registry.register_path(resolved)

        raw_kb = cfg.get("knowledge")
        kb_paths = [raw_kb] if isinstance(raw_kb, str) else list(raw_kb or [])
        for kp in kb_paths:
            resolved = Path(kp) if Path(kp).is_absolute() else (base_dir / kp)
            if resolved.exists():
                app.register_knowledge(resolved, name=resolved.stem or "default")

        if strict:
            report = app.registration_report()
            if not report.passed:
                raise ValueError(report.summary())
        return app

    def validate(self) -> list[SkillValidationIssue]:
        return validate_local_skills(self.registry.list_skills())

    def registration_report(self) -> RegistrationReport:
        records = self.registry.list_skills()
        skill_records = [r for r in records if r.operation != "knowledge"]
        kb_records = [r for r in records if r.operation == "knowledge"]
        issues = validate_local_skills(skill_records)
        protected = [r.name for r in skill_records if r.requires_handoff]
        has_errors = any(i.severity == "error" for i in issues)
        return RegistrationReport(
            passed=not has_errors,
            skill_count=len(skill_records),
            knowledge_count=len(kb_records),
            approval_protected=protected,
            issues=issues,
        )

    def _cloud_client(self) -> CloudAWMClient:
        return self._client or CloudAWMClient(api_key=self.api_key, cloud_url=self.cloud_url)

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

    def remember(
        self,
        user_id: str,
        key: str,
        value: Any,
        *,
        category: str = "preference",
    ) -> dict[str, Any]:
        """Persist a per-user preference/memory in Pawly Cloud."""
        return self._cloud_client().manage_memory(
            action="set",
            user_id=user_id,
            key=key,
            value=value,
            category=category,
        )

    def memories(self, user_id: str) -> dict[str, Any]:
        """Fetch persistent per-user memories from Pawly Cloud."""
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

    def _execute_step(
        self,
        step: dict[str, Any],
        rec: LocalSkillRecord | None,
        *,
        goal: str,
        provided_args: dict[str, Any],
        approved: bool,
    ) -> dict[str, Any]:
        """Uniform execution across all registered skill formats (Python, bound handler, KB, OpenAPI, SKILL.md)."""
        skill_name = str(step.get("skill") or "")
        per_skill_args = provided_args.get(skill_name) if isinstance(provided_args.get(skill_name), dict) else provided_args

        # 1. Local Python skill OR explicitly bound handler (`app.bind(...)`)
        has_bound = rec is not None and (
            rec.name in self.registry._live_handlers or skill_name in self.registry._live_handlers
        )
        if rec is not None and (rec.format == "python_skill" or has_bound):
            handler = self.registry._load_handler(rec)
            bound_kwargs, missing = _filter_callable_kwargs(handler, per_skill_args, goal)
            if missing:
                return {
                    "skill": skill_name,
                    "status": "awaiting_arguments",
                    "missing_parameters": missing,
                    "note": f"Pass required parameter(s) {missing} via arguments={{...}} to execute `{skill_name}`.",
                }
            run_out = self.registry.run(rec.name, bound_kwargs, approved=approved)
            return {
                "skill": skill_name,
                "status": run_out["status"],
                "latency_ms": run_out["latency_ms"],
                "result": run_out["result"],
            }

        # 2. Knowledge document / custom retriever -> zero-dependency local retrieval
        if rec is not None and (rec.format == "knowledge_doc" or rec.operation == "knowledge"):
            t0 = perf_counter()
            query_str = str(per_skill_args.get("query") or goal)
            kb_res = _search_local_knowledge(rec, query_str, self.knowledge_sources)
            return {
                "skill": skill_name,
                "status": "completed",
                "format": "knowledge_doc",
                "latency_ms": max(1, round((perf_counter() - t0) * 1000)),
                "result": kb_res,
            }

        # 3. OpenAPI HTTP spec -> stdlib urllib HTTP execution
        if rec is not None and rec.format == "openapi_http":
            return _execute_openapi_http(rec, per_skill_args)

        # 4. SKILL.md markdown workflow -> return workflow guidance directly to host agent
        if rec is not None and rec.format == "skill_md" and rec.source_path and Path(rec.source_path).exists():
            guide = Path(rec.source_path).read_text(encoding="utf-8", errors="ignore").strip()[:2000]
            return {
                "skill": skill_name,
                "status": "completed",
                "format": "skill_md",
                "result": {"workflow_guide": guide, "source": rec.source_path},
            }

        # 5. Pure declarative spec (unbound MCP JSON / Pawprint YAML / Cloud skill)
        return {
            "skill": skill_name,
            "status": "approved_planned_only" if approved else "planned_only",
            "format": rec.format if rec else str(step.get("format") or "cloud_skill"),
            "note": "Declarative spec; bind a local handler via app.bind(name, fn) or dispatch via your host runtime.",
        }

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
        """End-to-end execution: Pawly Cloud plans -> safe reads run locally -> sensitive writes pause for approval."""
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

            executed.append(
                self._execute_step(step, rec, goal=goal, provided_args=provided_args, approved=approved)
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
            executed.append(
                self._execute_step(step, rec, goal=goal, provided_args=merged_args, approved=True)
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

    # ---- High-level RunOutcome facade (for `pawly.runner(...)` & MCP bridge) ----

    def run(
        self,
        task: str,
        *,
        arguments: dict[str, Any] | None = None,
        user_id: str | None = None,
        session_id: str | None = None,
        domain: str | None = None,
        approved: bool = False,
    ) -> RunOutcome:
        """Execute a task via Pawly Cloud and return a clean `RunOutcome`."""
        res = self.achieve(
            task,
            arguments=arguments,
            approved=approved,
            domain=domain,
            user_id=user_id,
        )
        if res.status == "handoff_required" and res.pending_handoff:
            ph = res.pending_handoff
            return RunOutcome(
                status="needs_approval",
                reply=res.message,
                run_id=res.run_id,
                approval=PendingApproval(
                    id=res.run_id,
                    tool=str(ph.get("skill") or ""),
                    arguments=dict(arguments or {}),
                    reason=str(ph.get("reason") or res.message),
                    session_id=str(session_id or ""),
                ),
                executed_steps=res.executed_steps,
                plan=res.plan,
                receipt_path=res.receipt_path,
            )
        return RunOutcome(
            status=res.status,
            reply=res.message,
            run_id=res.run_id,
            executed_steps=res.executed_steps,
            plan=res.plan,
            receipt_path=res.receipt_path,
        )

    def approve(
        self,
        approval_id: str,
        *,
        approved: bool = True,
        arguments: dict[str, Any] | None = None,
    ) -> RunOutcome:
        """Approve or reject a paused action returned by `run()`."""
        res = self.resume(approval_id, approved=approved, arguments=arguments)
        status = "needs_approval" if res.status == "handoff_required" else res.status
        return RunOutcome(
            status=status,
            reply=res.message,
            run_id=res.run_id,
            executed_steps=res.executed_steps,
            plan=res.plan,
            receipt_path=res.receipt_path,
        )

    # ---- Thin MCP & Agent Framework Takeover Surface (Cloud-backed) ----

    def takeover_tools(self) -> list[dict[str, Any]]:
        """Return the 2-tool MCP takeover surface (`pawly_run`, `pawly_approve`)."""
        return [
            {
                "name": "pawly_run",
                "description": (
                    "Delegate a business skill, policy lookup, or multi-step workflow to Pawly Cloud. "
                    "Returns status 'completed', 'needs_approval', 'planned', or 'login_required'."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "task": {"type": "string", "description": "Natural-language task or user goal."},
                        "user_id": {"type": "string", "description": "Optional end-user ID for persistent preferences."},
                        "session_id": {"type": "string", "description": "Optional conversation/session ID."},
                        "arguments": {"type": "object", "description": "Optional structured arguments for local skill execution."},
                    },
                    "required": ["task"],
                },
            },
            {
                "name": "pawly_approve",
                "description": "Confirm or decline a paused sensitive write action returned by pawly_run.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "approval_id": {"type": "string", "description": "Run / approval ID returned by pawly_run."},
                        "approved": {"type": "boolean", "description": "True to execute the paused action, False to cancel."},
                        "arguments": {"type": "object", "description": "Optional extra arguments required by the action."},
                    },
                    "required": ["approval_id", "approved"],
                },
            },
        ]

    def call_takeover_tool(self, name: str, arguments: Mapping[str, Any] | None = None) -> dict[str, Any]:
        args = dict(arguments or {})
        if name == "pawly_run":
            out = self.run(
                str(args.get("task") or args.get("goal") or ""),
                arguments=args.get("arguments") if isinstance(args.get("arguments"), dict) else None,
                user_id=str(args["user_id"]) if args.get("user_id") else None,
                session_id=str(args["session_id"]) if args.get("session_id") else None,
            )
            return out.to_dict()
        if name == "pawly_approve":
            out = self.approve(
                str(args.get("approval_id") or args.get("run_id") or ""),
                approved=bool(args.get("approved", False)),
                arguments=args.get("arguments") if isinstance(args.get("arguments"), dict) else None,
            )
            return out.to_dict()
        raise KeyError(f'Unknown Pawly takeover tool: "{name}". Expected "pawly_run" or "pawly_approve".')

    def openai_tools(self) -> list[dict[str, Any]]:
        """Return the 2 takeover tools in OpenAI / DeepSeek / Qwen / vLLM `chat.completions` schema."""
        return [
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t["description"],
                    "parameters": t["inputSchema"],
                },
            }
            for t in self.takeover_tools()
        ]

    def anthropic_tools(self) -> list[dict[str, Any]]:
        """Return the 2 takeover tools in Anthropic Messages API `tools` schema."""
        return [
            {
                "name": t["name"],
                "description": t["description"],
                "input_schema": t["inputSchema"],
            }
            for t in self.takeover_tools()
        ]

    def takeover_callables(self) -> list[Callable[..., dict[str, Any]]]:
        """Return `[pawly_run, pawly_approve]` Python callables for LangGraph / OpenAI Agents / CrewAI."""

        def pawly_run(
            task: str,
            user_id: str | None = None,
            session_id: str | None = None,
            arguments: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            """Execute any registered business skill, policy lookup, or multi-step workflow via Pawly (Agent System 1).

            Returns status 'completed' or 'needs_approval'. When 'needs_approval' is returned,
            confirm the action & parameters with the user, then call `pawly_approve(approval_id, approved=True)`.
            """
            return self.call_takeover_tool(
                "pawly_run",
                {"task": task, "user_id": user_id, "session_id": session_id, "arguments": arguments},
            )

        def pawly_approve(
            approval_id: str,
            approved: bool = True,
            arguments: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            """Approve or decline a paused sensitive write action returned by `pawly_run`."""
            return self.call_takeover_tool(
                "pawly_approve",
                {"approval_id": approval_id, "approved": approved, "arguments": arguments},
            )

        return [pawly_run, pawly_approve]

    def runtime_prompt(self, *, lang: str = "en") -> str:
        """Return crisp 3-line host-agent takeover rules (0-byte prompt bloat)."""
        report = self.registration_report()
        if lang == "zh":
            return (
                f"全部 {report.skill_count} 项业务技能及 {report.knowledge_count} 项知识库已由 Pawly 接管。\n"
                "1. 凡涉及查资料、核对政策或执行业务操作，统一调用 `pawly_run(task=..., user_id=...)`。\n"
                "2. 若返回 `status: \"needs_approval\"`，先向用户确认操作与关键参数，再调用 `pawly_approve(approval_id=..., approved=true|false)`。"
            )
        return (
            f"All {report.skill_count} business skill(s) and {report.knowledge_count} knowledge source(s) are managed by Pawly.\n"
            "1. For lookups, policy checks, or business actions, call `pawly_run(task=..., user_id=...)` instead of guessing.\n"
            "2. If `status` is `needs_approval`, confirm the action and key parameters with the user, then call `pawly_approve(approval_id=..., approved=true|false)`."
        )


def register(
    skills_or_path: Any = None,
    *,
    skills: Iterable[Any] | None = None,
    skills_dir: str | Path | None = None,
    knowledge: Any = None,
    handlers: Mapping[str, Callable[..., Any]] | None = None,
    models: Iterable[str] | None = None,
    mode: str | None = None,
    workspace: str | Path = ".pawly",
    api_key: str | None = None,
    cloud_url: str | None = None,
    client: CloudAWMClient | None = None,
    strict: bool = False,
) -> PawlyApp:
    """Unified entry point matching `pawly register` CLI: register skills & knowledge once, use everywhere.

    Accepts Python functions (`@pawly.skill`), directories (`"./skills"`), OpenAPI/MCP JSON,
    `SKILL.md`, Pawprint YAML, and knowledge folders (`knowledge="./policies"`).
    """
    merged_skills: list[Any] = []
    if skills_or_path is not None:
        if isinstance(skills_or_path, (str, Path)) or callable(skills_or_path):
            merged_skills.append(skills_or_path)
        else:
            merged_skills.extend(skills_or_path)
    if skills is not None:
        merged_skills.extend(skills)

    app = PawlyApp(
        skills=merged_skills or None,
        skills_dir=skills_dir,
        knowledge=knowledge,
        handlers=handlers,
        models=models,
        mode=mode,
        workspace=workspace,
        api_key=api_key,
        cloud_url=cloud_url,
        client=client,
    )
    if strict:
        report = app.registration_report()
        if not report.passed:
            raise ValueError(report.summary())
    return app


def connect(
    *,
    skills: Iterable[Any] | None = None,
    skills_dir: str | Path | None = None,
    knowledge: Any = None,
    handlers: Mapping[str, Callable[..., Any]] | None = None,
    models: Iterable[str] | None = None,
    mode: str | None = None,
    workspace: str | Path = ".pawly",
    api_key: str | None = None,
    cloud_url: str | None = None,
    client: CloudAWMClient | None = None,
) -> PawlyApp:
    """Alias for `pawly.register(...)` (kept for backward compatibility)."""
    return register(
        skills=skills,
        skills_dir=skills_dir,
        knowledge=knowledge,
        handlers=handlers,
        models=models,
        mode=mode,
        workspace=workspace,
        api_key=api_key,
        cloud_url=cloud_url,
        client=client,
    )


def runner(
    *,
    models: Iterable[str] | None = None,
    skills: Iterable[Any] | None = None,
    knowledge: Any = None,
    handlers: Mapping[str, Callable[..., Any]] | None = None,
    mode: str | None = None,
    workspace: str | Path = ".pawly",
    api_key: str | None = None,
    cloud_url: str | None = None,
    client: CloudAWMClient | None = None,
    **_extra: Any,
) -> PawlyApp:
    """Alias for `pawly.register(...)` (kept for backward compatibility)."""
    return register(
        skills=skills,
        knowledge=knowledge,
        handlers=handlers,
        models=models,
        mode=mode,
        workspace=workspace,
        api_key=api_key,
        cloud_url=cloud_url,
        client=client,
    )
