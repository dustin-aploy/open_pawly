"""Managed Access SDK for Open Pawly.

The local runtime keeps its own Credential Provider. This client calls Pawly
Cloud for tools Pawly is allowed to broker. It does not store provider secrets.
"""

from __future__ import annotations

import json
from typing import Any, Callable
from urllib import error, request


class ManagedAccessError(RuntimeError):
    def __init__(self, code: str, message: str, recovery: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.recovery = dict(recovery or {})


Transport = Callable[[str, str, dict[str, Any] | None, dict[str, str]], tuple[int, dict[str, Any]]]


class ManagedAccessClient:
    """Project API key client for Pawly Managed Access.

    ``endpoint`` is the Pawly Cloud origin, for example ``https://cloud.example``.
    A missing endpoint fails closed. This client does not call providers directly.
    """

    def __init__(self, api_key: str, *, endpoint: str = "", transport: Transport | None = None, timeout: float = 20.0) -> None:
        self.api_key = api_key
        self.endpoint = endpoint.rstrip("/")
        self.transport = transport
        self.timeout = timeout
        self.tools = _Tools(self)
        self.connections = _Connections(self)

    def providers(self) -> dict[str, Any]:
        return self._request("GET", "/v1/providers")

    def usage(self) -> dict[str, Any]:
        return self._request("GET", "/v1/usage")

    def balance(self) -> dict[str, Any]:
        return self._request("GET", "/v1/billing/balance")

    def set_budget(self, **body: Any) -> dict[str, Any]:
        return self._request("POST", "/v1/billing/budget", body)

    def approve(self, approval_id: str, status: str = "approved") -> dict[str, Any]:
        return self._request("POST", f"/v1/approvals/{approval_id}", {"status": status})

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self.api_key:
            raise ManagedAccessError("AUTH_EXPIRED", "A Pawly API key is required.")
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        try:
            if self.transport is not None:
                status, payload = self.transport(method, path, body, headers)
            else:
                status, payload = self._http(method, path, body, headers)
        except OSError as exc:
            raise ManagedAccessError("PROVIDER_ERROR", "Pawly Cloud is unavailable. The call was not sent to a provider.") from exc
        if status >= 400:
            error_body = payload.get("error") if isinstance(payload, dict) else None
            if isinstance(error_body, dict):
                raise ManagedAccessError(str(error_body.get("code") or "PROVIDER_ERROR"), str(error_body.get("message") or "Request failed."), dict(error_body.get("recovery") or {}))
            raise ManagedAccessError("PROVIDER_ERROR", "Pawly Cloud rejected the request.")
        return payload

    def _http(self, method: str, path: str, body: dict[str, Any] | None, headers: dict[str, str]) -> tuple[int, dict[str, Any]]:
        if not self.endpoint:
            raise OSError("Pawly Cloud endpoint is not configured")
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = request.Request(self.endpoint + path, data=data, headers=headers, method=method)
        opener = request.build_opener(request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=self.timeout) as response:
                raw = response.read().decode("utf-8")
                return int(response.status), json.loads(raw) if raw else {}
        except error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                payload = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                payload = {"error": {"code": "PROVIDER_ERROR", "message": raw[:200]}}
            return int(exc.code), payload
        except error.URLError as exc:
            raise OSError(f"Pawly Cloud is unavailable: {exc}") from exc


class _Tools:
    def __init__(self, client: ManagedAccessClient) -> None:
        self._client = client

    async def execute(self, tool: str, arguments: dict[str, Any] | None = None, **extra: Any) -> dict[str, Any]:
        return self.execute_sync(tool, arguments, **extra)

    def execute_sync(self, tool: str, arguments: dict[str, Any] | None = None, **extra: Any) -> dict[str, Any]:
        body = {"tool": tool, "arguments": dict(arguments or {}), **extra}
        return self._client._request("POST", "/v1/tools/execute", body)

    def pricing(self, tool_id: str) -> dict[str, Any]:
        return self._client._request("GET", f"/v1/tools/{tool_id}/pricing")

    def access(self, tool_id: str, **query: Any) -> dict[str, Any]:
        suffix = ""
        if query:
            from urllib.parse import urlencode

            suffix = "?" + urlencode({key: value for key, value in query.items() if value})
        return self._client._request("GET", f"/v1/tools/{tool_id}/access{suffix}")


class _Connections:
    def __init__(self, client: ManagedAccessClient) -> None:
        self._client = client

    async def create(self, provider: str, end_user_id: str = "", **extra: Any) -> dict[str, Any]:
        return self.create_sync(provider, end_user_id, **extra)

    def create_sync(self, provider: str, end_user_id: str = "", **extra: Any) -> dict[str, Any]:
        body = {"provider": provider, "end_user_id": end_user_id, **extra}
        return self._client._request("POST", "/v1/connections", body)

    def list(self, end_user_id: str = "") -> dict[str, Any]:
        suffix = f"?end_user_id={end_user_id}" if end_user_id else ""
        return self._client._request("GET", f"/v1/connections{suffix}")

    def delete(self, connection_id: str) -> dict[str, Any]:
        return self._client._request("DELETE", f"/v1/connections/{connection_id}")
