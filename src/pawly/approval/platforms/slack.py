"""Slack approval notification platform (Pawly official webhook/bot)."""

from __future__ import annotations

import json
from typing import Any
from urllib import request as urllib_request

try:
    import httpx
except ImportError:  # pragma: no cover - stdlib fallback when httpx is not installed
    httpx = None  # type: ignore[assignment]

from .base import ApprovalNotificationMessage, NotificationDeliveryResult


def _post_json(url: str, payload: dict[str, Any], *, headers: dict[str, str] | None = None, timeout: int = 30) -> dict[str, Any]:
    if httpx is not None:
        response = httpx.post(url, headers=headers, json=payload, timeout=timeout)
        response.raise_for_status()
        try:
            return response.json()
        except Exception:
            return {"ok": True}
    req_headers = {"Content-Type": "application/json", **(headers or {})}
    req = urllib_request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=req_headers,
        method="POST",
    )
    with urllib_request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8", errors="ignore").strip()
        if not body:
            return {"ok": True}
        try:
            return json.loads(body)
        except json.JSONDecodeError:
            return {"ok": True, "raw": body}


class SlackApprovalNotificationPlatform:
    channel = "slack"

    def send(
        self,
        message: ApprovalNotificationMessage,
        *,
        credentials: dict[str, Any] | None = None,
        recipient: dict[str, Any] | None = None,
    ) -> NotificationDeliveryResult:
        creds = dict(credentials or {})
        dest = dict(recipient or {})
        webhook_url = str(
            dest.get("webhook_url")
            or creds.get("webhook_url")
            or creds.get("SLACK_WEBHOOK_URL")
            or ""
        ).strip()
        bot_token = str(creds.get("bot_token") or creds.get("SLACK_BOT_TOKEN") or "").strip()
        channel = str(dest.get("channel") or creds.get("channel") or creds.get("SLACK_CHANNEL") or "").strip()

        actions = []
        if message.approve_url:
            actions.append(
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Approve"},
                    "style": "primary",
                    "url": message.approve_url,
                }
            )
        if message.reject_url:
            actions.append(
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Reject"},
                    "style": "danger",
                    "url": message.reject_url,
                }
            )
        blocks: list[dict[str, Any]] = [
            {"type": "section", "text": {"type": "mrkdwn", "text": f"*{message.title()}*\n{message.summary}"}},
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": f"Approval `{message.approval_id}` · risk `{message.risk_level}`",
                    }
                ],
            },
        ]
        if actions:
            blocks.append({"type": "actions", "elements": actions})

        try:
            if webhook_url:
                _post_json(
                    webhook_url,
                    {"text": message.body(), "blocks": blocks},
                    timeout=30,
                )
                return NotificationDeliveryResult(
                    channel=self.channel,
                    ok=True,
                    detail="slack_webhook_sent",
                    external_reference={"mode": "webhook"},
                )
            if not bot_token or not channel:
                return NotificationDeliveryResult(
                    channel=self.channel,
                    ok=False,
                    detail="slack_webhook_or_bot_credentials_required",
                )
            data = _post_json(
                "https://slack.com/api/chat.postMessage",
                {"channel": channel, "text": message.body(), "blocks": blocks},
                headers={"Authorization": f"Bearer {bot_token}"},
                timeout=30,
            )
        except Exception as exc:  # noqa: BLE001
            return NotificationDeliveryResult(channel=self.channel, ok=False, detail=str(exc))
        if not data.get("ok"):
            return NotificationDeliveryResult(channel=self.channel, ok=False, detail=str(data.get("error") or data))
        return NotificationDeliveryResult(
            channel=self.channel,
            ok=True,
            detail="slack_bot_sent",
            external_reference={"ts": data.get("ts", ""), "channel": data.get("channel", channel)},
        )
