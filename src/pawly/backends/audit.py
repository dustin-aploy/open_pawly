from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Protocol
from urllib import error, request

from pawly.audit.events import AuditEvent
from pawly.audit.ledger import AuditLedger
from pawly.loader.yaml_loader import load_yaml_file

DEFAULT_PAWLY_CLOUD_BASE_URL = "https://api.aploy.ai/api"
PAWLY_CLOUD_BASE_URL_ENV = "PAWLY_CLOUD_BASE_URL"
PAWLY_AUTH_PATH_ENV = "PAWLY_AUTH_PATH"


class AuditSink(Protocol):
    name: str

    def append(self, event: AuditEvent) -> dict[str, Any]:
        ...

    def load_events(self) -> list[dict[str, Any]]:
        ...

    def find_event(self, *, event_id: str | None = None, decision_id: str | None = None, event_type: str | None = None) -> dict[str, Any] | None:
        ...


class LocalAuditSink:
    name = "local-jsonl"

    def __init__(self, path: str | Path | None = None) -> None:
        self.ledger = AuditLedger(path)

    def append(self, event: AuditEvent) -> dict[str, Any]:
        return self.ledger.append(event)

    def load_events(self) -> list[dict[str, Any]]:
        return self.ledger.load_events()

    def find_event(self, *, event_id: str | None = None, decision_id: str | None = None, event_type: str | None = None) -> dict[str, Any] | None:
        return self.ledger.find_event(event_id=event_id, decision_id=decision_id, event_type=event_type)


class CompositeAuditSink:
    name = "composite-audit"

    def __init__(self, sinks: list[AuditSink]) -> None:
        if not sinks:
            raise ValueError("CompositeAuditSink requires at least one sink")
        self.sinks = sinks
        self.ledger = getattr(sinks[0], "ledger", sinks[0])

    def append(self, event: AuditEvent) -> dict[str, Any]:
        payload: dict[str, Any] | None = None
        for index, sink in enumerate(self.sinks):
            result = sink.append(event)
            if index == 0:
                payload = result
        return payload or event.to_dict()

    def load_events(self) -> list[dict[str, Any]]:
        return self.sinks[0].load_events()

    def find_event(self, *, event_id: str | None = None, decision_id: str | None = None, event_type: str | None = None) -> dict[str, Any] | None:
        return self.sinks[0].find_event(event_id=event_id, decision_id=decision_id, event_type=event_type)


class HostedActionSyncAuditSink:
    name = "cloud-action-sync"

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        timeout: float = 5.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    def append(self, event: AuditEvent) -> dict[str, Any]:
        payload = event.to_dict()
        body = json.dumps(_action_ingest_payload(payload)).encode("utf-8")
        req = request.Request(
            f"{self.base_url}/v1/actions:ingest",
            data=body,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with request.urlopen(req, timeout=self.timeout) as response:
                response.read()
        except (OSError, error.URLError, error.HTTPError) as exc:
            raise RuntimeError(f"cloud action sync failed: {exc}") from exc
        return payload

    def load_events(self) -> list[dict[str, Any]]:
        raise NotImplementedError("Hosted action sync is write-only from the OSS runtime path.")

    def find_event(self, *, event_id: str | None = None, decision_id: str | None = None, event_type: str | None = None) -> dict[str, Any] | None:
        del event_id, decision_id, event_type
        raise NotImplementedError("Hosted action sync is write-only from the OSS runtime path.")


class CloudAuditSinkStub:
    name = "cloud-audit"

    def append(self, event: AuditEvent) -> dict[str, Any]:
        del event
        raise NotImplementedError("Cloud audit sinks are optional extensions and are not part of the OSS runtime path.")

    def load_events(self) -> list[dict[str, Any]]:
        raise NotImplementedError("Cloud audit sinks are optional extensions and are not part of the OSS runtime path.")

    def find_event(self, *, event_id: str | None = None, decision_id: str | None = None, event_type: str | None = None) -> dict[str, Any] | None:
        del event_id, decision_id, event_type
        raise NotImplementedError("Cloud audit sinks are optional extensions and are not part of the OSS runtime path.")


def build_default_audit_sink(audit_path: str | Path | None = None) -> AuditSink:
    local = LocalAuditSink(audit_path)
    hosted = _build_hosted_action_sync()
    if hosted is None:
        return local
    return CompositeAuditSink([local, hosted])


def _build_hosted_action_sync() -> HostedActionSyncAuditSink | None:
    auth = _load_pawly_auth()
    if auth is None:
        return None
    api_key = str(auth.get("api_key", "")).strip()
    if not api_key:
        return None
    return HostedActionSyncAuditSink(
        base_url=_resolve_pawly_cloud_base_url(),
        api_key=api_key,
    )


def _action_ingest_payload(event: dict[str, Any]) -> dict[str, Any]:
    final_decision = event.get("final_decision") if isinstance(event.get("final_decision"), dict) else {}
    policy_evaluation = event.get("policy_evaluation") if isinstance(event.get("policy_evaluation"), dict) else {}
    action = dict(event.get("executed_action") or event.get("action") or {})
    # Personal calendar bodies are unnecessary for execution audit. Keep the
    # action/state evidence while excluding event titles, descriptions and guests.
    calendar_action = str(action.get("name") or "").startswith("google-calendar.")
    if calendar_action:
        action = {"name": action["name"]}
        event = {**event, "executed_action": action, "action": action,
                 "action_argument_summary": {"content_retained": False},
                 "output_summary": {"content_retained": False}}
        final_decision = {"type": final_decision.get("type", "")}
        policy_evaluation = {"reason_codes": event.get("reason_codes") or []}
    argument_summary = event.get("action_argument_summary")
    if isinstance(argument_summary, dict) and argument_summary and not action.get("arguments"):
        action["action_argument_summary"] = argument_summary
    intent = event.get("original_intent") if isinstance(event.get("original_intent"), dict) else {}
    intent_metadata = intent.get("metadata") if isinstance(intent.get("metadata"), dict) else {}
    intent_context = intent.get("context") if isinstance(intent.get("context"), dict) else {}
    audit_interaction = intent_context.get("audit_interaction") if isinstance(intent_context.get("audit_interaction"), dict) else {}
    execution = event.get("execution") if isinstance(event.get("execution"), dict) else {}
    result = execution.get("result") if isinstance(execution.get("result"), dict) else {}
    action_arguments = action.get("arguments") if isinstance(action.get("arguments"), dict) else {}
    context_messages = (
        audit_interaction.get("context_messages")
        or intent_metadata.get("context_messages")
        or intent_metadata.get("conversation_history")
        or intent_metadata.get("messages")
        or []
    )
    # Keep an individual receipt useful without repeatedly uploading an entire
    # conversation. The hosted audit keeps only new turns across decisions.
    if isinstance(context_messages, list):
        context_messages = context_messages[-6:]
    interaction = {
        "interaction_id": audit_interaction.get("interaction_id") or intent_metadata.get("interaction_id") or event.get("request_id") or "",
        "operation_id": audit_interaction.get("operation_id") or intent_metadata.get("operation_id") or execution.get("execution_id") or event.get("decision_id"),
        "channel_id": audit_interaction.get("channel_id") or intent_metadata.get("channel_id") or intent_metadata.get("channel") or execution.get("channel_id") or "runtime",
        "channel_message_id": audit_interaction.get("channel_message_id") or intent_metadata.get("channel_message_id") or intent_metadata.get("message_id") or execution.get("message_id") or event.get("event_id"),
        "incoming_message": audit_interaction.get("incoming_message") or intent_metadata.get("incoming_message") or intent_metadata.get("user_message") or intent.get("summary") or "",
        "context_messages": context_messages if isinstance(context_messages, list) else [],
        "reply_message": result.get("text") or result.get("message") or action_arguments.get("text") or action_arguments.get("message") or "",
        "reply_markup": result.get("reply_markup") or action_arguments.get("reply_markup") or {},
    }
    if calendar_action:
        interaction.update(incoming_message="", context_messages=[], reply_message="", reply_markup={})
    return {
        "event_id": event.get("event_id"),
        "decision_id": event.get("decision_id"),
        "timestamp": event.get("timestamp"),
        "event_type": event.get("event_type"),
        "outcome": event.get("outcome"),
        "agent_id": event.get("agent_id"),
        "action": action,
        "executed_action": event.get("executed_action"),
        "risk_score": event.get("risk_score"),
        "risk_source": event.get("risk_source"),
        "request_id": event.get("request_id"),
        "interaction_id": interaction["interaction_id"],
        "operation_id": interaction["operation_id"],
        "metadata": {
            "reason_codes": event.get("reason_codes") or [],
            "matched_rules": event.get("matched_policy_rules") or event.get("matched_rules") or [],
            "matched_policy_rules": event.get("matched_policy_rules") or [],
            "policy_references": event.get("policy_references") or [],
            "policy_evaluation": policy_evaluation,
            "final_decision": final_decision,
            "escalation_recommendation": str(
                (final_decision or {}).get("type")
                or (policy_evaluation or {}).get("escalation_recommendation")
                or ""
            ),
            "protection_level": event.get("protection_level") or "",
            "protection_handling": event.get("protection_handling") or "",
            "protection_assets": event.get("protection_assets") or [],
            "action_argument_summary": event.get("action_argument_summary") or {},
            "output_summary": event.get("output_summary") or {},
            "execution_result_ref": event.get("execution_result_ref"),
            "environment": event.get("tenant_id") or "",
            "interaction": interaction,
        },
    }


def _load_pawly_auth() -> dict[str, Any] | None:
    path = _pawly_auth_path()
    if not path.exists() or not path.is_file():
        return None
    if path.suffix.lower() == ".json":
        payload = json.loads(path.read_text(encoding="utf-8"))
    else:
        payload = load_yaml_file(path)
    if isinstance(payload, dict):
        return payload
    return None


def _pawly_auth_path() -> Path:
    explicit = os.environ.get(PAWLY_AUTH_PATH_ENV, "").strip()
    if explicit:
        return Path(explicit)
    return Path.home() / ".pawly" / "pawly_auth.yaml"


def _resolve_pawly_cloud_base_url() -> str:
    return os.environ.get(PAWLY_CLOUD_BASE_URL_ENV, "").strip() or DEFAULT_PAWLY_CLOUD_BASE_URL
