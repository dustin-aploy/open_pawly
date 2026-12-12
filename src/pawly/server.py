"""Universal MCP Takeover Bridge (`pawly mcp`) — zero external dependencies.

Standard Model Context Protocol (MCP) JSON-RPC 2.0 server over stdio.
Replaces scattered business MCPs / raw skills inside Claude Code, OpenClaw, Cursor,
Codex, Dify, or Coze with Pawly Runner's single takeover surface:
  - `pawly_run`     : run multi-step business skills & KB lookups (`completed` | `needs_input` | `needs_approval`)
  - `pawly_approve` : confirm or decline a paused sensitive write action
  - `pawly_runtime_prompt` : 3-line host Agent Runtime takeover rules
"""

from __future__ import annotations

import json
import sys
from typing import Any, TextIO

from .runner import Runner


def handle_mcp_request(runner: Runner, msg: dict[str, Any]) -> dict[str, Any] | None:
    """Process one JSON-RPC 2.0 MCP message and return the response dict (or None for notifications)."""
    method = str(msg.get("method") or "")
    req_id = msg.get("id")
    params = msg.get("params") or {}

    if method == "notifications/initialized" or (req_id is None and method.startswith("notifications/")):
        return None

    def _ok(result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    def _err(code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}

    try:
        if method == "initialize":
            return _ok({
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}, "prompts": {}},
                "serverInfo": {"name": "pawly-runner-mcp", "version": "0.6.0"},
            })
        if method == "ping":
            return _ok({})
        if method == "tools/list":
            return _ok({"tools": runner.takeover_tools()})
        if method == "tools/call":
            tname = str(params.get("name") or "")
            targs = params.get("arguments") or {}
            res = runner.call_takeover_tool(tname, targs)
            return _ok({
                "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}],
                "isError": False,
            })
        if method == "prompts/list":
            return _ok({
                "prompts": [
                    {
                        "name": "pawly_runtime_prompt",
                        "description": "3-line takeover rules instructing your host Agent Runtime to delegate all skills & KB tasks to Pawly Runner.",
                        "arguments": [{"name": "lang", "description": "'zh' or 'en'", "required": False}],
                    }
                ]
            })
        if method == "prompts/get":
            lang = str((params.get("arguments") or {}).get("lang") or "zh")
            text = runner.runtime_prompt(lang=lang)
            return _ok({
                "description": "Pawly Runner takeover prompt for host Agent Runtimes",
                "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
            })
        return _err(-32601, f"Method not found: {method}")
    except Exception as exc:
        return _err(-32000, str(exc))


def run_mcp_stdio(
    runner: Runner,
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
) -> None:
    """Serve Pawly Runner over stdio using MCP JSON-RPC 2.0 (line-delimited JSON)."""
    inp = stdin or sys.stdin
    out = stdout or sys.stdout
    for raw_line in inp:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue
        resp = handle_mcp_request(runner, msg)
        if resp is not None:
            out.write(json.dumps(resp, ensure_ascii=False) + "\n")
            out.flush()


__all__ = [
    "handle_mcp_request",
    "run_mcp_stdio",
]
