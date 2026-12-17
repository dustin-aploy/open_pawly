"""Drop-in 1-line wrappers to connect any existing AI agent framework to Pawly Cloud.

Supports plain Python tool loops, OpenAI Agents SDK, LangGraph, CrewAI, Claude Skills,
and OpenClaw — all backed strictly by Pawly Cloud AWM (zero local policy engine).
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import wraps
from typing import Any, Callable, Iterable, Mapping

from .app import PawlyApp, connect


class PawlyApprovalRequiredError(RuntimeError):
    """Raised when a wrapped write tool requires explicit user approval before execution."""

    def __init__(self, tool_name: str, reason: str, run_id: str = "", arguments: dict[str, Any] | None = None):
        super().__init__(f'Tool "{tool_name}" requires user approval: {reason}')
        self.tool_name = tool_name
        self.reason = reason
        self.run_id = run_id
        self.arguments = dict(arguments or {})


@dataclass(slots=True)
class CloudAgentToolbox:
    """Cloud-backed Pawly wrapper around an existing agent's tools."""

    app: PawlyApp
    handlers: dict[str, Callable[..., Any]]
    default_user_id: str | None = None

    def route_tools(self, goal: str, *, user_id: str | None = None, limit: int = 5) -> dict[str, Any]:
        """Ask Pawly Cloud which minimal subset of tools should be exposed to your LLM for this goal."""
        plan = self.app.route(goal, limit=limit, user_id=user_id or self.default_user_id)
        selected_names = [str(s.get("skill") or "") for s in (plan.get("steps") or []) if s.get("skill")]
        selected_handlers = {name: self.handlers[name] for name in selected_names if name in self.handlers}
        return {
            "status": plan.get("status", "ready"),
            "confidence": plan.get("confidence", 0.0),
            "selected_names": selected_names,
            "selected_handlers": selected_handlers,
            "plan": plan,
        }

    def execute(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        *,
        approved: bool = False,
    ) -> dict[str, Any]:
        """Execute a registered local tool with Pawly approval-gate enforcement and receipt logging."""
        rec = self.app.registry.get(tool_name)
        if rec is not None and rec.requires_handoff and not approved:
            raise PawlyApprovalRequiredError(
                tool_name=tool_name,
                reason=rec.handoff_reason or "Sensitive write tool requires explicit user approval.",
                arguments=arguments,
            )
        if rec is not None and rec.format == "python_skill":
            return self.app.registry.run(tool_name, arguments or {}, approved=approved)
        fn = self.handlers.get(tool_name)
        if fn is None:
            raise KeyError(f'Tool "{tool_name}" is not registered in this Pawly toolbox.')
        result = fn(**(arguments or {}))
        return {"skill": tool_name, "status": "completed", "result": result}

    def as_callables(self) -> dict[str, Callable[..., Any]]:
        """Return drop-in wrapped Python callables enforcing Pawly approval gates."""
        wrapped: dict[str, Callable[..., Any]] = {}
        for name, fn in self.handlers.items():
            wrapped[name] = _wrap_single_callable(self, name, fn)
        return wrapped


def _wrap_single_callable(toolbox: CloudAgentToolbox, tool_name: str, fn: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(fn)
    def _guarded(*args: Any, pawly_approved: bool = False, **kwargs: Any) -> Any:
        rec = toolbox.app.registry.get(tool_name)
        if rec is not None and rec.requires_handoff and not pawly_approved:
            raise PawlyApprovalRequiredError(
                tool_name=tool_name,
                reason=rec.handoff_reason or "Sensitive write tool requires explicit user approval.",
                arguments=kwargs,
            )
        return fn(*args, **kwargs)

    return _guarded


def _extract_tool_map(tools: Mapping[str, Callable[..., Any]] | Iterable[Any]) -> dict[str, Callable[..., Any]]:
    if isinstance(tools, Mapping):
        return {str(k): v for k, v in tools.items() if callable(v)}
    out: dict[str, Callable[..., Any]] = {}
    for item in tools:
        if callable(item):
            name = getattr(item, "_pawly_skill_name", None) or getattr(item, "__name__", None) or type(item).__name__
            out[str(name)] = item
        elif hasattr(item, "name") and callable(getattr(item, "func", None)):
            out[str(item.name)] = item.func
        elif hasattr(item, "name") and callable(getattr(item, "run", None)):
            out[str(item.name)] = item.run
    return out


def wrap_agent_tools(
    tools: Mapping[str, Callable[..., Any]] | Iterable[Any],
    *,
    app: PawlyApp | None = None,
    api_key: str | None = None,
    cloud_url: str | None = None,
    user_id: str | None = None,
) -> CloudAgentToolbox:
    """Wrap any existing agent's tools with Pawly Cloud routing, approval gates, and user-aware memory."""
    tool_map = _extract_tool_map(tools)
    pawly_app = app or connect(skills=list(tool_map.values()), api_key=api_key, cloud_url=cloud_url)
    if app is not None:
        for fn in tool_map.values():
            pawly_app.register(fn)
    return CloudAgentToolbox(app=pawly_app, handlers=tool_map, default_user_id=user_id)


# Framework-specific ergonomic aliases (all backed by Pawly Cloud AWM)
wrap_openai_tools = wrap_agent_tools
wrap_langgraph_tools = wrap_agent_tools
wrap_crewai_tools = wrap_agent_tools
wrap_claude_skills = wrap_agent_tools
wrap_openclaw_tools = wrap_agent_tools
