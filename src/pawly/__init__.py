"""Pawly — Agent System 1 powered by core AWM (official Python SDK, CLI & MCP client, zero dependencies)."""

from importlib.metadata import PackageNotFoundError, version as _pkg_version

try:
    __version__ = _pkg_version("pawly")
except PackageNotFoundError:  # pragma: no cover - source checkout fallback
    __version__ = "0.7.0"

from .app import (
    AchieveResult,
    PawlyApp,
    PendingApproval,
    RegistrationReport,
    RunOutcome,
    SkillValidationIssue,
    connect,
    register,
    runner,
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
from .knowledge import KnowledgeDocMeta, KnowledgeSource, knowledge
from .local_registry import LocalRegistry, LocalSkillParam, LocalSkillRecord, skill
from .server import handle_mcp_request, run_mcp_stdio

__all__ = [
    "__version__",
    # Primary SDK entrypoints
    "register",
    "connect",
    "runner",
    "skill",
    "knowledge",
    # App & result models
    "PawlyApp",
    "AchieveResult",
    "RunOutcome",
    "PendingApproval",
    "RegistrationReport",
    "SkillValidationIssue",
    "validate_local_skills",
    # Local registry & knowledge manifests
    "LocalRegistry",
    "LocalSkillParam",
    "LocalSkillRecord",
    "KnowledgeSource",
    "KnowledgeDocMeta",
    # Pawly Cloud client & auth helpers
    "CloudAWMClient",
    "CloudAWMError",
    "TrialLimitReachedError",
    "PaymentMethodRequiredError",
    "load_credentials",
    "save_credentials",
    "clear_credentials",
    "resolve_api_key",
    "resolve_cloud_url",
    # Framework 1-line connectors & MCP stdio bridge
    "CloudAgentToolbox",
    "PawlyApprovalRequiredError",
    "wrap_agent_tools",
    "wrap_openai_tools",
    "wrap_langgraph_tools",
    "wrap_crewai_tools",
    "wrap_claude_skills",
    "wrap_openclaw_tools",
    "handle_mcp_request",
    "run_mcp_stdio",
]
