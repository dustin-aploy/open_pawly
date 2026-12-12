"""Pawly SDK — Vendor-Agnostic BYOM Decision & Skill/Knowledge Takeover Runner (zero dependencies)."""

from importlib.metadata import PackageNotFoundError, version as _pkg_version

try:
    __version__ = _pkg_version("pawly")
except PackageNotFoundError:  # pragma: no cover - source checkout fallback
    __version__ = "0.6.0"

from .app import AchieveResult, PawlyApp, SkillValidationIssue, connect, validate_local_skills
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
from .contract import RegistrationReport, SkillContractError, SkillContractIssue
from .engine import (
    Engine,
    EngineSession,
    ModelTier,
    PreparedRequest,
    ReviewVerdict,
    RunResult,
    ToolCallItem,
    ToolRunResult,
)
from .integrations import (
    CloudAgentToolbox,
    PawlyApprovalRequiredError,
    wrap_agent_tools,
    wrap_claude_skills,
    wrap_crewai_tools,
    wrap_langgraph_tools,
    wrap_openclaw_tools,
    wrap_openai_tools,
)
from .knowledge import Knowledge, KnowledgeDoc, knowledge
from .local_registry import LocalRegistry, LocalSkillParam, LocalSkillRecord, skill
from .models import (
    MODEL_CATALOG,
    Model,
    ModelProfile,
    ModelTelemetry,
    list_builtin_models,
    lookup_builtin_profile,
    model,
)
from .runner import PendingApproval, RunOutcome, Runner, runner

__all__ = [
    "__version__",
    # Primary universal lowercase API
    "runner",
    "model",
    "knowledge",
    "skill",
    # Core types & diagnostics
    "Runner",
    "RunOutcome",
    "PendingApproval",
    "Model",
    "ModelProfile",
    "ModelTelemetry",
    "MODEL_CATALOG",
    "list_builtin_models",
    "lookup_builtin_profile",
    "Knowledge",
    "KnowledgeDoc",
    "RegistrationReport",
    "SkillContractError",
    "SkillContractIssue",
    # Advanced / Cloud SDK
    "AchieveResult",
    "CloudAWMClient",
    "CloudAWMError",
    "CloudAgentToolbox",
    "Engine",
    "EngineSession",
    "LocalRegistry",
    "LocalSkillParam",
    "LocalSkillRecord",
    "ModelTier",
    "PawlyApp",
    "PawlyApprovalRequiredError",
    "PaymentMethodRequiredError",
    "PreparedRequest",
    "ReviewVerdict",
    "RunResult",
    "SkillValidationIssue",
    "ToolCallItem",
    "ToolRunResult",
    "TrialLimitReachedError",
    "clear_credentials",
    "connect",
    "load_credentials",
    "resolve_api_key",
    "resolve_cloud_url",
    "save_credentials",
    "validate_local_skills",
    "wrap_agent_tools",
    "wrap_claude_skills",
    "wrap_crewai_tools",
    "wrap_langgraph_tools",
    "wrap_openclaw_tools",
    "wrap_openai_tools",
]


def __getattr__(name: str):
    """Lazy monorepo compatibility for internal `pawly_cloud` server imports (not part of public OSS API)."""
    _compat = {
        "Action": (".contracts", "Action"),
        "PolicyScore": (".contracts", "PolicyScore"),
        "load_yaml_file": (".loader.yaml_loader", "load_yaml_file"),
        "HeuristicPolicy": (".policy", "HeuristicPolicy"),
        "Policy": (".policy", "Policy"),
        "ScoringPolicyUnavailableError": (".policy.base", "ScoringPolicyUnavailableError"),
        "tag_scores": (".policy.base", "tag_scores"),
    }
    if name in _compat:
        import importlib
        mod_name, attr = _compat[name]
        return getattr(importlib.import_module(mod_name, __name__), attr)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
