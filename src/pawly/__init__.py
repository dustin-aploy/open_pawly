"""Pawly — Agent System 1 Python SDK, CLI & MCP Client (v0.8.0, zero dependencies).

Quickstart:
    import pawly

    @pawly.skill(description="Search catalog products by query and max price.")
    def search_products(query: str, max_price: float = 350.0) -> dict:
        return {"results": [{"sku": "WH-1000XM5", "price": 298.0}]}

    @pawly.skill(description="Place a checkout order.", write=True, require_approval=True)
    def place_order(sku: str, quantity: int = 1) -> dict:
        return {"status": "order_submitted", "sku": sku, "quantity": quantity}

    app = pawly.register(
        skills=[search_products, place_order],
        knowledge="./policies",
        models=["openai/gpt-6-luna", "openai/gpt-6.1-terra", "openai/gpt-6.1-sol"],
    )

    # Drop into LangGraph / OpenAI Agents / CrewAI (every tool wrapped with Plane-2 Contracts + Plane-3 Guards):
    tools = app.tools(user_id="u1")

    # Or run end-to-end with your BYOM models:
    out = app.run("Find wireless headphones under $350 and place an order", user_id="u1")
    if out.needs_approval and out.approval:
        out = app.approve(out.approval.id, approved=True)
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version as _pkg_version
from typing import Any

try:
    __version__ = _pkg_version("pawly")
except PackageNotFoundError:  # pragma: no cover - source checkout fallback
    __version__ = "0.8.0"

from .app import (
    PawlyApp,
    PawlyApprovalRequiredError,
    PawlySession,
    PendingApproval,
    RegistrationReport,
    ReviewVerdict,
    RunOutcome,
    SkillValidationIssue,
    ToolCallItem,
    register,
    validate_local_skills,
)
from .cloud_client import (
    CloudAWMClient,
    CloudAWMError,
    PaymentMethodRequiredError,
    TrialLimitReachedError,
    clear_credentials,
    load_credentials,
    resolve_api_key,
    resolve_cloud_url,
    save_credentials,
)
from .knowledge import Knowledge, KnowledgeDoc, knowledge
from .local_registry import LocalRegistry, LocalSkillParam, LocalSkillRecord, skill
from .models import (
    MODEL_CATALOG,
    Model,
    ModelProfile,
    ModelTier,
    PreparedRequest,
    list_builtin_models,
    lookup_builtin_profile,
    model,
)
from .server import handle_mcp_request, run_mcp_stdio


class ScoringPolicyUnavailableError(RuntimeError):
    """Raised when hosted policy scoring cannot be reached."""


_LEGACY_EXPORTS: dict[str, tuple[str, str]] = {
    "Action": (".contracts", "Action"),
    "PolicyScore": (".contracts", "PolicyScore"),
    "Policy": (".policy.base", "Policy"),
    "tag_scores": (".policy.base", "tag_scores"),
    "HeuristicPolicy": (".policy.heuristic", "HeuristicPolicy"),
    "load_yaml_file": (".loader.yaml_loader", "load_yaml_file"),
    "load_pawprint_file": (".pawprint_loader", "load_pawprint_file"),
    "CloudEngineClient": (".cloud_client", "CloudEngineClient"),
    "ModelTelemetry": (".models", "ModelTelemetry"),
}


def __getattr__(name: str) -> Any:
    target = _LEGACY_EXPORTS.get(name)
    if target is not None:
        mod_name, attr_name = target
        import importlib

        mod = importlib.import_module(mod_name, __name__)
        return getattr(mod, attr_name)
    raise AttributeError(f"module 'pawly' has no attribute {name!r}")


__all__ = [
    "__version__",
    # Primary SDK entrypoints
    "register",
    "skill",
    "knowledge",
    "model",
    # Core app, session & result models
    "PawlyApp",
    "PawlySession",
    "RunOutcome",
    "ReviewVerdict",
    "PendingApproval",
    "ToolCallItem",
    "PreparedRequest",
    "RegistrationReport",
    "SkillValidationIssue",
    "PawlyApprovalRequiredError",
    "validate_local_skills",
    # Local registry, knowledge & BYOM model catalog
    "LocalRegistry",
    "LocalSkillParam",
    "LocalSkillRecord",
    "Knowledge",
    "KnowledgeDoc",
    "Model",
    "ModelProfile",
    "ModelTier",
    "MODEL_CATALOG",
    "list_builtin_models",
    "lookup_builtin_profile",
    # Pawly Cloud client & auth helpers
    "CloudAWMClient",
    "CloudAWMError",
    "TrialLimitReachedError",
    "PaymentMethodRequiredError",
    "resolve_api_key",
    "resolve_cloud_url",
    "load_credentials",
    "save_credentials",
    "clear_credentials",
    # MCP stdio server
    "handle_mcp_request",
    "run_mcp_stdio",
]
