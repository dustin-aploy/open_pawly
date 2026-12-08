"""Pawly Cloud SDK — connect local skills & AI agents to Pawly Cloud (zero local engine)."""

from importlib.metadata import PackageNotFoundError, version as _pkg_version

try:
    __version__ = _pkg_version("pawly")
except PackageNotFoundError:  # pragma: no cover - source checkout fallback
    __version__ = "0.5.0"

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
from .local_registry import LocalRegistry, LocalSkillParam, LocalSkillRecord, skill

__all__ = [
    "__version__",
    "AchieveResult",
    "CloudAWMClient",
    "CloudAWMError",
    "CloudAgentToolbox",
    "LocalRegistry",
    "LocalSkillParam",
    "LocalSkillRecord",
    "PawlyApp",
    "PawlyApprovalRequiredError",
    "PaymentMethodRequiredError",
    "SkillValidationIssue",
    "TrialLimitReachedError",
    "clear_credentials",
    "connect",
    "load_credentials",
    "resolve_api_key",
    "resolve_cloud_url",
    "save_credentials",
    "skill",
    "validate_local_skills",
    "wrap_agent_tools",
    "wrap_claude_skills",
    "wrap_crewai_tools",
    "wrap_langgraph_tools",
    "wrap_openclaw_tools",
    "wrap_openai_tools",
]
