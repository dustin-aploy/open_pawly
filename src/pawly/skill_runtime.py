"""Cloud skill runtime client.

Local ``pawly.achieve`` is unchanged. This client calls Pawly Cloud for an
installed skill and returns recoverable run statuses instead of treating a
missing connection or balance as a generic failure.
"""

from __future__ import annotations

from typing import Any

from .managed_access import ManagedAccessClient, ManagedAccessError


class SkillRuntimeClient(ManagedAccessClient):
    def achieve(
        self,
        *,
        app_id: str,
        user: str,
        objective: str,
        skill: str,
        action: str = "",
        arguments: dict[str, Any] | None = None,
        pawprint: str = "allow",
    ) -> dict[str, Any]:
        try:
            return self._request(
                "POST",
                "/v1/runs",
                {
                    "app_id": app_id,
                    "user": user,
                    "objective": objective,
                    "skill_id": skill,
                    "action": action,
                    "arguments": dict(arguments or {}),
                    "pawprint": pawprint,
                },
            )
        except ManagedAccessError as exc:
            if exc.code in {"SKILL_NOT_INSTALLED", "MANAGED_ACCESS_UNAVAILABLE", "POLICY_DENIED"}:
                return {"status": "failed", "code": exc.code, "message": exc.message}
            raise
