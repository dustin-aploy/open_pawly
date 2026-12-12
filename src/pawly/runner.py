"""`pawly.Runner` — Vendor-agnostic BYOM Decision & Skill/Knowledge Takeover Engine.

Pawly is NOT a chatbot and NOT an extra tool added beside 30 raw skills in your
Agent Runtime's toolbox. Pawly TAKES OVER all of your business skills and knowledge
bases so your Agent Runtime stays focused purely on user conversation:

  User <-> Your Agent Runtime (chat, clarify missing info, confirm writes — 0 raw skills)
                 ↕  Single takeover boundary (`pawly_run` / `pawly_approve`)
           Pawly Runner (takes over ALL skills + knowledge + BYOM model ladder)
                 ├── Step 1: Resolve BYOM model profiles (built-in catalog + overrides + telemetry)
                 ├── Step 2: `runner.register(...)` — validate 6 Pawly Skill Rules & build 0-LLM chains
                 └── Step 3: `runner.run(...)` — returns `completed` | `needs_input` | `needs_approval`
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import importlib.util
import json
import os
from pathlib import Path
import re
from typing import Any, Callable, Mapping, Sequence
import urllib.error
import urllib.parse
import urllib.request
from uuid import uuid4

from .contract import RegistrationReport, SkillContractError, validate_registered_tools
from .engine import Engine, EngineSession, ToolCallItem
from .knowledge import Knowledge, build_knowledge
from .models import Model, ModelTelemetry, make_universal_runner, parse_model_spec

_INTERNAL_ASK_USER_TOOL = "request_user_input"


def _slug(raw: str) -> str:
    return re.sub(r"[^a-z0-9_]+", "_", raw.strip().lower()).strip("_") or "skill"


def _make_openapi_handler(
    base_url: str,
    method: str,
    route_path: str,
    path_params: set[str],
    query_params: set[str],
    auth_env: str | None = None,
) -> Callable[..., Any]:
    def _call(**kwargs: Any) -> Any:
        resolved_path = route_path
        query: dict[str, Any] = {}
        body: dict[str, Any] = {}
        for k, v in kwargs.items():
            if k in path_params or f"{{{k}}}" in resolved_path:
                resolved_path = resolved_path.replace(f"{{{k}}}", urllib.parse.quote(str(v), safe=""))
            elif method.upper() in {"GET", "DELETE"} or k in query_params:
                query[k] = v
            else:
                body[k] = v
        url = base_url.rstrip("/") + "/" + resolved_path.lstrip("/")
        if query:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(query)
        headers = {"Accept": "application/json"}
        if auth_env:
            token = os.environ.get(auth_env, "").strip()
            if token:
                headers["Authorization"] = f"Bearer {token}" if not token.lower().startswith("bearer ") else token
        data = None
        if method.upper() not in {"GET", "DELETE"} and body:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=30.0) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                try:
                    return json.loads(raw)
                except Exception:
                    return {"status": resp.status, "body": raw}
        except urllib.error.HTTPError as exc:
            return {"error": f"HTTP {exc.code}", "body": exc.read().decode("utf-8", errors="replace")[:400]}
        except Exception as exc:
            return {"error": str(exc)}

    return _call


def _load_python_skill_file(path: Path) -> list[Callable[..., Any]]:
    mod_name = f"_pawly_user_skill_{_slug(path.stem)}_{abs(hash(str(path.resolve()))) % 100000}"
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    if spec is None or spec.loader is None:
        return []
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return [attr for attr in vars(module).values() if callable(attr) and hasattr(attr, "__pawly_skill__")]


def _load_json_skill_file(
    path: Path,
    handlers: Mapping[str, Callable[..., Any]],
) -> list[dict[str, Any]]:
    try:
        parsed = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return []
    out: list[dict[str, Any]] = []
    if isinstance(parsed, dict) and isinstance(parsed.get("paths"), dict):
        servers = parsed.get("servers") or []
        base_url = str((servers[0] or {}).get("url") or "http://localhost:8000") if servers else "http://localhost:8000"
        auth_env = str(parsed.get("x-pawly-auth-env") or "").strip() or None
        for route_path, methods in parsed["paths"].items():
            if not isinstance(methods, dict):
                continue
            for method, op_obj in methods.items():
                if method.lower() not in {"get", "post", "put", "patch", "delete"} or not isinstance(op_obj, dict):
                    continue
                op_id = _slug(str(op_obj.get("operationId") or f"{method}_{route_path}"))
                desc = str(op_obj.get("summary") or op_obj.get("description") or f"{method.upper()} {route_path}").strip()
                props: dict[str, Any] = {}
                required: list[str] = []
                path_params: set[str] = set()
                query_params: set[str] = set()
                for p in op_obj.get("parameters") or []:
                    if not isinstance(p, dict) or not p.get("name"):
                        continue
                    pname = str(p["name"])
                    props[pname] = p.get("schema") or {"type": "string"}
                    if p.get("description"):
                        props[pname]["description"] = str(p["description"])
                    if p.get("required"):
                        required.append(pname)
                    loc = str(p.get("in") or "query").lower()
                    if loc == "path":
                        path_params.add(pname)
                    elif loc == "query":
                        query_params.add(pname)
                req_body = ((op_obj.get("requestBody") or {}).get("content") or {}).get("application/json") or {}
                body_schema = req_body.get("schema") if isinstance(req_body, dict) else None
                if isinstance(body_schema, dict) and isinstance(body_schema.get("properties"), dict):
                    for bp, bs in body_schema["properties"].items():
                        props[str(bp)] = bs
                    for br in body_schema.get("required") or []:
                        if str(br) not in required:
                            required.append(str(br))
                is_write = method.lower() in {"post", "put", "patch", "delete"}
                handler = handlers.get(op_id) or _make_openapi_handler(
                    base_url, method, route_path, path_params, query_params, auth_env=auth_env
                )
                out.append({
                    "name": op_id,
                    "description": desc,
                    "parameters": {"type": "object", "properties": props, "required": required},
                    "operation": "write" if is_write else "read",
                    "requires_approval": bool(op_obj.get("x-pawly-require-approval", False)),
                    "handler": handler,
                })
        return out

    raw_tools = parsed.get("tools") if isinstance(parsed, dict) and isinstance(parsed.get("tools"), list) else (
        parsed if isinstance(parsed, list) else ([parsed] if isinstance(parsed, dict) and parsed.get("name") else [])
    )
    for t in raw_tools:
        if not isinstance(t, dict) or not t.get("name"):
            continue
        tname = _slug(str(t["name"]))
        schema = t.get("inputSchema") or t.get("parameters") or {"type": "object", "properties": {}}
        out.append({
            "name": tname,
            "description": str(t.get("description") or tname).strip(),
            "parameters": schema,
            "requires_approval": bool(t.get("require_approval") or t.get("requires_handoff") or False),
            "handler": handlers.get(tname) or handlers.get(str(t["name"])),
        })
    return out


def _collect_skills(
    skills: Any,
    handlers: Mapping[str, Callable[..., Any]],
) -> tuple[list[Any], list[str]]:
    """Collect executable tools + SOP notes from any mix of Python functions, folders, OpenAPI, MCP, SKILL.md."""
    tools: list[Any] = []
    sop_notes: list[str] = []
    if skills is None:
        return tools, sop_notes

    items = [skills] if isinstance(skills, (str, Path, Mapping)) or callable(skills) else list(skills)
    for item in items:
        if item is None:
            continue
        if callable(item) or isinstance(item, Mapping):
            tools.append(item)
            continue
        if isinstance(item, (str, Path)):
            p = Path(item)
            if not p.exists():
                raise FileNotFoundError(f"Skill path not found: {p}")
            paths = sorted(p.rglob("*")) if p.is_dir() else [p]
            for f in paths:
                if not f.is_file() or f.name.startswith(".") or "__pycache__" in f.parts:
                    continue
                suf = f.suffix.lower()
                if suf == ".py":
                    tools.extend(_load_python_skill_file(f))
                elif suf == ".json":
                    tools.extend(_load_json_skill_file(f, handlers))
                elif f.name.lower() == "skill.md" or (suf in {".yaml", ".yml"} and ".pawprint" in f.name.lower()):
                    text = f.read_text(encoding="utf-8", errors="ignore").strip()
                    if text:
                        sop_notes.append(f"[Skill SOP: {f.name}]\n{text[:2000]}")
            continue
        if hasattr(item, "name") and (callable(getattr(item, "func", None)) or callable(getattr(item, "run", None))):
            fn = getattr(item, "func", None) or getattr(item, "run")
            tools.append({
                "name": str(item.name),
                "description": str(getattr(item, "description", "") or item.name),
                "parameters": getattr(item, "args_schema", None) if isinstance(getattr(item, "args_schema", None), dict) else {"type": "object", "properties": {}},
                "handler": fn,
            })
            continue
        raise TypeError(f"Unsupported skill item: {type(item).__name__}")
    return tools, sop_notes


def _parse_simple_yaml(raw: str) -> dict[str, Any]:
    """Minimal pure-stdlib YAML/JSON parser supporting standard `pawly.yaml` configs."""
    text = raw.strip()
    if not text:
        return {}
    if text.startswith("{"):
        return json.loads(text)
    try:
        import yaml  # type: ignore[import-not-found]
        loaded = yaml.safe_load(text)
        return loaded if isinstance(loaded, dict) else {}
    except Exception:
        pass

    result: dict[str, Any] = {}
    current_key: str | None = None
    current_item: dict[str, Any] | None = None
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        stripped = line.strip()
        if indent == 0 and ":" in stripped:
            k, v = stripped.split(":", 1)
            k = k.strip()
            v = v.strip().strip("\"'")
            current_key = k
            current_item = None
            result[k] = [] if v == "" else v
        elif current_key is not None and stripped.startswith("- "):
            val = stripped[2:].strip()
            if not isinstance(result.get(current_key), list):
                result[current_key] = []
            if ":" in val and not val.startswith(("http://", "https://", "./", "/")):
                sub_k, sub_v = val.split(":", 1)
                current_item = {sub_k.strip(): sub_v.strip().strip("\"'")}
                result[current_key].append(current_item)
            else:
                current_item = None
                result[current_key].append(val.strip("\"'"))
        elif current_item is not None and ":" in stripped:
            sub_k, sub_v = stripped.split(":", 1)
            current_item[sub_k.strip()] = sub_v.strip().strip("\"'")
    return result


@dataclass(slots=True)
class PendingApproval:
    """Structured approval request returned when a sensitive write skill pauses."""

    id: str
    tool: str
    arguments: dict[str, Any]
    reason: str
    session_id: str = "default"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class RunOutcome:
    """3-state decision & execution outcome returned by `runner.run(...)` or `runner.approve(...)`.

    Status values:
      - `"completed"`      : Multi-step skills & KB lookups finished cleanly (`reply` has result).
      - `"needs_input"`    : Missing user info mid-task (`question`, `missing_fields`); host Runtime
                             asks the user and calls `runner.run(user_answer, session_id=...)` to resume.
      - `"needs_approval"` : Sensitive write paused (`approval`); host Runtime confirms with user and
                             calls `runner.approve(approval.id, approved=True|False)`.
    """

    reply: str
    status: str = "completed"  # "completed" | "needs_input" | "needs_approval" | "max_turns"
    needs_input: bool = False
    question: str = ""
    missing_fields: list[str] = field(default_factory=list)
    needs_approval: bool = False
    approval: PendingApproval | None = None
    stats: dict[str, Any] = field(default_factory=dict)
    session_id: str = "default"

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reply": self.reply,
            "needs_input": self.needs_input,
            "question": self.question or None,
            "missing_fields": list(self.missing_fields),
            "needs_approval": self.needs_approval,
            "approval": self.approval.to_dict() if self.approval else None,
            "session_id": self.session_id,
            "stats": self.stats,
        }


@dataclass(slots=True)
class _PausedApproval:
    approval: PendingApproval
    session: EngineSession
    pending_call: ToolCallItem
    remaining_calls: list[ToolCallItem]


@dataclass(slots=True)
class _PausedInput:
    session: EngineSession
    ask_call: ToolCallItem
    remaining_calls: list[ToolCallItem]


def _make_ask_user_tool_spec() -> dict[str, Any]:
    return {
        "name": _INTERNAL_ASK_USER_TOOL,
        "description": (
            "Pause execution and ask the host Agent Runtime to collect missing required information "
            "from the user (e.g. email, order_id, preferred date) before proceeding."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "question": {"type": "string", "description": "Clear, concise question to ask the user."},
                "missing_fields": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List of missing required field names (e.g. ['email', 'order_id']).",
                },
            },
            "required": ["question"],
        },
        "operation": "read",
        "requires_approval": False,
        "handler": lambda question, missing_fields=None: {"question": question, "missing_fields": missing_fields or []},
    }


class Runner:
    """Universal BYOM Decision & Skill/Knowledge Takeover Engine.

    3-Step Lifecycle:
      1. Configure your BYOM model pool (any vendor): `runner = pawly.Runner(models=[...])`
      2. Register & validate all skills + knowledge: `report = runner.register(skills=..., knowledge=...)`
      3. Replace your Agent Runtime's raw skills with `runner.takeover_callables()` (or `pawly mcp`)
         + 3-line `runner.runtime_prompt()`.
    """

    def __init__(
        self,
        *,
        models: str | Model | Sequence[str | Model | Mapping[str, Any]] | None = None,
        model: str | Model | Mapping[str, Any] | None = None,
        skills: Any = None,
        knowledge: Any = None,
        mode: str | None = None,
        instructions: str = "",
        llm: Callable[..., Any] | None = None,
        handlers: Mapping[str, Callable[..., Any]] | None = None,
        strict: bool = True,
        enable_instant_chaining: bool = True,
        enable_guards: bool = True,
        enable_ask_user: bool = True,
        telemetry_path: str | Path | None = None,
    ) -> None:
        raw_models: list[Any] = []
        if models is not None:
            if isinstance(models, (str, Model, Mapping)):
                raw_models.append(models)
            else:
                raw_models.extend(models)
        if model is not None:
            raw_models.append(model)
        if not raw_models:
            raw_models = ["openai/gpt-6-luna"]

        self.models: list[Model] = [parse_model_spec(m) for m in raw_models]
        self._model_by_id: dict[str, Model] = {m.id: m for m in self.models}
        self.mode: str = mode or ("turbo" if len(self.models) == 1 else "autopilot")
        self.instructions = instructions
        self.enable_instant_chaining = enable_instant_chaining
        self.enable_guards = enable_guards
        self.enable_ask_user = enable_ask_user
        self.telemetry = ModelTelemetry(telemetry_path)
        self._runner = make_universal_runner(self._model_by_id, custom_llm=llm, telemetry=self.telemetry)

        self._raw_skills: list[Any] = []
        self._handlers: dict[str, Callable[..., Any]] = dict(handlers or {})
        self._sop_notes: list[str] = []
        self.knowledge: Knowledge | None = None
        self.skill_names: list[str] = []
        self.registration_report: RegistrationReport | None = None
        self._engine: Engine | None = None
        self._sessions: dict[str, EngineSession] = {}
        self._paused_approvals: dict[str, _PausedApproval] = {}
        self._paused_inputs: dict[str, _PausedInput] = {}

        if skills is not None or knowledge is not None:
            self.register(skills=skills, knowledge=knowledge, handlers=handlers, strict=strict)
        else:
            self._rebuild_engine()

    def model_profiles(self) -> list[dict[str, Any]]:
        """Inspect how Pawly resolved every BYOM model's tier, capabilities, cache pricing & online telemetry."""
        tele = self.telemetry.snapshot()
        out: list[dict[str, Any]] = []
        n = len(self.models)
        for idx, m in enumerate(self.models):
            prof, source = m.resolve_profile(ladder_index=idx, ladder_size=n)
            out.append({
                "id": m.id,
                "provider": m.provider,
                "protocol": m.resolved_protocol,
                "tier": prof.tier,
                "effort": m.effort or prof.default_effort,
                "profile_source": source,
                "capabilities": {
                    "tool_use": prof.tool_use_score,
                    "reasoning": prof.reasoning_score,
                    "kb": prof.kb_score,
                },
                "pricing_per_1m_usd": {
                    "cached_input": prof.cached_input_per_m,
                    "cache_write": prof.cache_write_per_m,
                    "output": prof.output_per_m,
                },
                "supports_prompt_cache": prof.supports_prompt_cache,
                "supports_reasoning_effort": prof.supports_reasoning_effort,
                "telemetry": tele.get(m.id, {"calls": 0}),
            })
        return out

    def register(
        self,
        *,
        skills: Any = None,
        knowledge: Any = None,
        handlers: Mapping[str, Callable[..., Any]] | None = None,
        strict: bool = True,
    ) -> RegistrationReport:
        """Register & validate business skills and knowledge bases against the 6 Pawly Skill Rules.

        Raises `SkillContractError` when `strict=True` and any `error`-level contract violation
        is found (e.g. missing description, unguarded sensitive write, hardcoded secret).
        """
        if handlers:
            self._handlers.update(handlers)

        if skills is not None:
            new_tools, new_sops = _collect_skills(skills, self._handlers)
            self._raw_skills.extend(new_tools)
            self._sop_notes.extend(new_sops)

        if knowledge is not None:
            kb = build_knowledge(knowledge)
            if kb is not None:
                if self.knowledge is None:
                    self.knowledge = kb
                else:
                    self.knowledge.add(kb)

        engine = self._rebuild_engine()
        internal_names = frozenset({_INTERNAL_ASK_USER_TOOL}) if self.enable_ask_user else frozenset()
        report = validate_registered_tools(
            engine._tools,
            knowledge_docs=self.knowledge.doc_count if self.knowledge is not None else 0,
            nested_write_detected=engine._has_nested_write_schema,
            internal_tool_names=internal_names,
        )
        self.registration_report = report
        if strict and not report.passed:
            raise SkillContractError(report)
        return report

    def _rebuild_engine(self) -> Engine:
        kb_tools = self.knowledge.as_tools() if self.knowledge is not None else []
        all_tools: list[Any] = [*self._raw_skills, *kb_tools]
        if self.enable_ask_user:
            all_tools.append(_make_ask_user_tool_spec())

        prompt_parts: list[str] = []
        if self.instructions.strip():
            prompt_parts.append(self.instructions.strip())
        if self.knowledge is not None:
            prompt_parts.append(
                f"You have access to a knowledge base ({self.knowledge.doc_count} docs) via "
                f"`{self.knowledge.prefix}_search`, `{self.knowledge.prefix}_grep`, and `{self.knowledge.prefix}_read`. "
                "Always check relevant policies in the knowledge base before answering policy questions or executing writes."
            )
        if self.enable_ask_user:
            prompt_parts.append(
                "If required user information (such as email, order ID, or date) is missing and cannot be looked up "
                f"from tools, call `{_INTERNAL_ASK_USER_TOOL}` to ask the host Agent Runtime to collect it from the user."
            )
        if self._sop_notes:
            prompt_parts.extend(self._sop_notes)
        combined_prompt = "\n\n".join(prompt_parts)

        n = len(self.models)
        tiers = [m.to_tier(ladder_index=idx, ladder_size=n) for idx, m in enumerate(self.models)]
        self._engine = Engine(
            tools=all_tools,
            models=tiers,
            mode=self.mode,
            llm=self._runner,
            system_prompt=combined_prompt,
            enable_instant_chaining=self.enable_instant_chaining,
            enable_guards=self.enable_guards,
        )
        internal = {_INTERNAL_ASK_USER_TOOL} if self.enable_ask_user else set()
        self.skill_names = [t.name for t in self._engine._tools if t.name not in internal]
        return self._engine

    @classmethod
    def from_config(
        cls,
        config_path: str | Path,
        *,
        llm: Callable[..., Any] | None = None,
        handlers: Mapping[str, Callable[..., Any]] | None = None,
        strict: bool = True,
    ) -> "Runner":
        """Load & validate a Pawly Runner from `pawly.yaml` or `pawly.json`."""
        p = Path(config_path)
        cfg = _parse_simple_yaml(p.read_text(encoding="utf-8"))
        base_dir = p.parent

        def _resolve_paths(val: Any) -> Any:
            if val is None:
                return None
            items = [val] if isinstance(val, str) else list(val)
            resolved = []
            for it in items:
                if isinstance(it, str):
                    cand = Path(it)
                    resolved.append(str(cand if cand.is_absolute() else (base_dir / cand)))
                else:
                    resolved.append(it)
            return resolved

        return cls(
            models=cfg.get("models") or cfg.get("model"),
            skills=_resolve_paths(cfg.get("skills")),
            knowledge=_resolve_paths(cfg.get("knowledge")),
            mode=str(cfg["mode"]) if cfg.get("mode") else None,
            instructions=str(cfg.get("instructions") or ""),
            llm=llm,
            handlers=handlers,
            strict=strict,
            telemetry_path=str(base_dir / ".pawly" / "model_telemetry.json"),
        )

    def _get_session(self, session_id: str, user_id: str | None = None) -> EngineSession:
        assert self._engine is not None
        sess = self._sessions.get(session_id)
        if sess is None:
            sess = self._engine.session(user_id=user_id)
            self._sessions[session_id] = sess
        return sess

    def reset(self, session_id: str | None = None) -> None:
        """Clear session state for one session (or all sessions if omitted)."""
        if session_id is None:
            self._sessions.clear()
            self._paused_approvals.clear()
            self._paused_inputs.clear()
        else:
            self._sessions.pop(session_id, None)
            self._paused_inputs.pop(session_id, None)
            for aid in [k for k, v in self._paused_approvals.items() if v.approval.session_id == session_id]:
                self._paused_approvals.pop(aid, None)

    def _run_tool_batch(
        self,
        sess: EngineSession,
        calls: list[ToolCallItem],
        *,
        session_id: str,
    ) -> RunOutcome | None:
        """Execute a tool batch, pausing cleanly on `request_user_input` or sensitive write approval."""
        assert self._engine is not None
        for idx, tc in enumerate(calls):
            if tc.name == _INTERNAL_ASK_USER_TOOL:
                q = str(tc.arguments.get("question") or "请补充完成此操作所需的必要信息。").strip()
                missing = [str(f) for f in (tc.arguments.get("missing_fields") or []) if f]
                self._paused_inputs[session_id] = _PausedInput(
                    session=sess,
                    ask_call=tc,
                    remaining_calls=calls[idx + 1 :],
                )
                return RunOutcome(
                    reply=q,
                    status="needs_input",
                    needs_input=True,
                    question=q,
                    missing_fields=missing,
                    stats=sess.stats(),
                    session_id=session_id,
                )

            reg = self._engine._tools_by_name.get(tc.name)
            if reg is not None and reg.requires_approval:
                aid = f"apr_{uuid4().hex[:10]}"
                reason = reg.approval_reason or f'Sensitive write action "{tc.name}" requires explicit user confirmation.'
                approval = PendingApproval(
                    id=aid,
                    tool=tc.name,
                    arguments=dict(tc.arguments),
                    reason=reason,
                    session_id=session_id,
                )
                self._paused_approvals[aid] = _PausedApproval(
                    approval=approval,
                    session=sess,
                    pending_call=tc,
                    remaining_calls=calls[idx + 1 :],
                )
                return RunOutcome(
                    reply=f"等待用户确认：即将执行敏感操作 `{tc.name}`（参数：{json.dumps(tc.arguments, ensure_ascii=False)}）。{reason}",
                    status="needs_approval",
                    needs_approval=True,
                    approval=approval,
                    stats=sess.stats(),
                    session_id=session_id,
                )

            sess.run_tools([tc], approved=False)
        return None

    def _drive_session(
        self,
        sess: EngineSession,
        *,
        session_id: str,
        max_turns: int = 20,
    ) -> RunOutcome:
        for _ in range(max_turns):
            req = sess.prepare()
            resp = self._runner(req)
            verdict = sess.review(resp)
            if verdict.should_retry:
                continue
            if verdict.is_final:
                return RunOutcome(
                    reply=verdict.reply,
                    status="completed",
                    stats=sess.stats(),
                    session_id=session_id,
                )
            paused = self._run_tool_batch(sess, list(verdict.tool_calls), session_id=session_id)
            if paused is not None:
                return paused
        return RunOutcome(reply="", status="max_turns", stats=sess.stats(), session_id=session_id)

    # ------------------------------------------------------------------
    # Core Decision & Execution API (`run` + `approve`)
    # ------------------------------------------------------------------
    def run(
        self,
        task: str,
        *,
        user_id: str | None = None,
        session_id: str = "default",
        max_turns: int = 20,
    ) -> RunOutcome:
        """Decide & execute a multi-step business task across all registered skills & knowledge.

        Automatically resumes a session paused in `needs_input` state with 100% KV-cache preservation.
        """
        paused_in = self._paused_inputs.pop(session_id, None)
        if paused_in is not None:
            sess = paused_in.session
            sess.messages.append({
                "role": "tool",
                "tool_call_id": paused_in.ask_call.id,
                "name": paused_in.ask_call.name,
                "content": json.dumps({"user_response": task}, ensure_ascii=False),
            })
            if paused_in.remaining_calls:
                paused = self._run_tool_batch(sess, paused_in.remaining_calls, session_id=session_id)
                if paused is not None:
                    return paused
            return self._drive_session(sess, session_id=session_id, max_turns=max_turns)

        sess = self._get_session(session_id, user_id=user_id)
        sess.add_user_message(task)
        return self._drive_session(sess, session_id=session_id, max_turns=max_turns)

    def approve(
        self,
        approval_id: str,
        *,
        approved: bool = True,
        arguments: dict[str, Any] | None = None,
        max_turns: int = 20,
    ) -> RunOutcome:
        """Approve or reject a paused sensitive write action and resume the exact session."""
        paused = self._paused_approvals.pop(approval_id, None)
        if paused is None:
            raise KeyError(f'Unknown or already resolved approval_id: "{approval_id}"')
        sess = paused.session
        tc = paused.pending_call
        if arguments is not None:
            tc = ToolCallItem(id=tc.id, name=tc.name, arguments=dict(arguments), zero_llm=tc.zero_llm)

        if approved:
            sess.run_tools([tc], approved=True)
        else:
            sess.messages.append({
                "role": "tool",
                "tool_call_id": tc.id,
                "name": tc.name,
                "content": json.dumps({"status": "declined_by_user", "message": "User declined this write action."}),
            })

        if paused.remaining_calls:
            paused_next = self._run_tool_batch(sess, paused.remaining_calls, session_id=paused.approval.session_id)
            if paused_next is not None:
                return paused_next

        return self._drive_session(sess, session_id=paused.approval.session_id, max_turns=max_turns)

    # ------------------------------------------------------------------
    # Full Skill & Knowledge Takeover Surface for ANY Host Agent Runtime
    # ------------------------------------------------------------------
    def runtime_prompt(self, *, lang: str = "zh") -> str:
        """Return the 3-line takeover rules for your host Agent Runtime (replaces raw skill prompts)."""
        kb_zh = f"及 {self.knowledge.doc_count} 篇知识库文档" if self.knowledge is not None else ""
        kb_en = f" and {self.knowledge.doc_count} knowledge-base docs" if self.knowledge is not None else ""
        if lang.lower().startswith("en"):
            return (
                f"All {len(self.skill_names)} business skills{kb_en} are managed exclusively by Pawly Runner.\n"
                "1. For any data lookup, policy verification, or business action, call `pawly_run(task=..., session_id=...)` — never guess.\n"
                "2. If `pawly_run` returns `status: \"needs_input\"`, ask the user for the requested info and call `pawly_run(task=<user answer>, session_id=...)` to continue.\n"
                "3. If `pawly_run` returns `status: \"needs_approval\"`, clearly confirm the exact action and parameters with the user, then call `pawly_approve(approval_id=..., approved=true|false)`."
            )
        return (
            f"全部 {len(self.skill_names)} 项业务技能{kb_zh}已由 Pawly Runner 全量接管（你不直接持有底层业务工具）。\n"
            "1. 凡涉及查资料/查订单、核对政策或执行业务操作，统一调用 `pawly_run(task=..., session_id=...)`，禁止凭空猜测。\n"
            "2. 若返回 `status: \"needs_input\"`，向用户追问缺失信息，拿到回答后用同一个 `session_id` 再次调用 `pawly_run` 继续。\n"
            "3. 若返回 `status: \"needs_approval\"`，先向用户复述操作与关键参数并征得同意，确认后再调用 `pawly_approve(approval_id=..., approved=true|false)`。"
        )

    def takeover_tools(self) -> list[dict[str, Any]]:
        """Return the ONLY 2 JSON-Schema tools (`pawly_run`, `pawly_approve`) to REPLACE raw skills in your Agent Runtime."""
        cap_desc = ", ".join(self.skill_names[:12])
        if len(self.skill_names) > 12:
            cap_desc += f", ... (+{len(self.skill_names) - 12} more)"
        return [
            {
                "name": "pawly_run",
                "description": (
                    "Delegate business skill orchestration and knowledge-base queries to Pawly Runner "
                    f"(sub-second chaining, BYOM routing, exact math). Managed capabilities: {cap_desc or 'general'}."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "task": {"type": "string", "description": "User's business goal or clarifying reply with all known IDs/context."},
                        "user_id": {"type": "string", "description": "Optional user identifier."},
                        "session_id": {"type": "string", "description": "Stable conversation/session ID (default: 'default')."},
                    },
                    "required": ["task"],
                },
            },
            {
                "name": "pawly_approve",
                "description": "Approve or decline a sensitive write action paused by `pawly_run`.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "approval_id": {"type": "string", "description": "The approval.id returned by `pawly_run`."},
                        "approved": {"type": "boolean", "description": "True if user confirmed; False if declined.", "default": True},
                    },
                    "required": ["approval_id"],
                },
            },
        ]

    def call_takeover_tool(self, name: str, arguments: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Dispatch `pawly_run` or `pawly_approve` from an MCP client or host Agent Runtime."""
        args = dict(arguments or {})
        if name in {"pawly_run", "pawly_execute"}:
            res = self.run(
                str(args.get("task") or args.get("goal") or args.get("message") or ""),
                user_id=str(args["user_id"]) if args.get("user_id") else None,
                session_id=str(args.get("session_id") or "default"),
            )
            return res.to_dict()
        if name == "pawly_approve":
            res = self.approve(
                str(args["approval_id"]),
                approved=bool(args.get("approved", True)),
            )
            return res.to_dict()
        raise KeyError(f'Unknown Pawly takeover tool "{name}". Expected "pawly_run" or "pawly_approve".')

    def takeover_callables(self) -> list[Callable[..., dict[str, Any]]]:
        """Return `[pawly_run, pawly_approve]` Python callables to REPLACE your Agent Runtime's raw skill list."""
        runner = self

        def pawly_run(task: str, user_id: str = "default", session_id: str = "default") -> dict[str, Any]:
            """Delegate business skills and knowledge-base execution to Pawly Runner."""
            return runner.run(task, user_id=user_id, session_id=session_id).to_dict()

        def pawly_approve(approval_id: str, approved: bool = True) -> dict[str, Any]:
            """Approve or decline a paused sensitive write action in Pawly Runner."""
            return runner.approve(approval_id, approved=approved).to_dict()

        return [pawly_run, pawly_approve]


def runner(
    *,
    models: str | Model | Sequence[str | Model | Mapping[str, Any]] | None = None,
    model: str | Model | Mapping[str, Any] | None = None,
    skills: Any = None,
    knowledge: Any = None,
    mode: str | None = None,
    instructions: str = "",
    llm: Callable[..., Any] | None = None,
    handlers: Mapping[str, Callable[..., Any]] | None = None,
    strict: bool = True,
    enable_instant_chaining: bool = True,
    enable_guards: bool = True,
    enable_ask_user: bool = True,
    telemetry_path: str | Path | None = None,
) -> Runner:
    """Create a vendor-agnostic BYOM Pawly `Runner` (lowercase canonical entry point).

    Also supports `pawly.runner.from_config("pawly.yaml")`.
    """
    return Runner(
        models=models,
        model=model,
        skills=skills,
        knowledge=knowledge,
        mode=mode,
        instructions=instructions,
        llm=llm,
        handlers=handlers,
        strict=strict,
        enable_instant_chaining=enable_instant_chaining,
        enable_guards=enable_guards,
        enable_ask_user=enable_ask_user,
        telemetry_path=telemetry_path,
    )


runner.from_config = Runner.from_config  # type: ignore[attr-defined]


__all__ = [
    "PendingApproval",
    "RunOutcome",
    "Runner",
    "runner",
]
