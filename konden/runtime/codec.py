from __future__ import annotations

from hashlib import sha256
import json

from konden.runtime.events import (
    EVENT_SCHEMA_VERSION,
    AttemptOrphaned,
    CommandOutcomeReceived,
    DecisionCancelled,
    DispatchAttemptStarted,
    DomainFactCommitted,
    EventDraft,
    EventPayload,
    StepCommitted,
    StepContinuationCancelled,
    UserMessageReceived,
)
from konden.runtime.json_values import thaw_value
from konden.runtime.model import (
    Command,
    CommandOutcome,
    InvokeTool,
    ModelDecision,
    OutcomeStatus,
    Step,
)

DELIVERY_FINGERPRINT_VERSION = 3

_USER_MESSAGE = "user.message.received"
_STEP_COMMITTED = "step.committed"
_ATTEMPT_STARTED = "command.attempt.started"
_OUTCOME_RECEIVED = "command.outcome.received"
_ATTEMPT_ORPHANED = "command.attempt.orphaned"
_DECISION_CANCELLED = "decision.cancelled"
_STEP_CONTINUATION_CANCELLED = "step.continuation.cancelled"
_DOMAIN_FACT_COMMITTED = "domain.fact.committed"


def _json_dumps(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _effect_to_data(effect: InvokeTool) -> dict[str, object]:
    return {
        "type": "invoke_tool",
        "name": effect.name,
        "arguments": [[key, thaw_value(value)] for key, value in effect.arguments],
    }


def _effect_from_data(data: dict[str, object]) -> InvokeTool:
    kind = data["type"]
    if kind == "invoke_tool":
        return InvokeTool(
            name=data["name"],
            arguments=tuple((item[0], item[1]) for item in data["arguments"]),
        )
    raise ValueError(f"unknown command effect: {kind}")


def _outcome_to_data(outcome: CommandOutcome) -> dict[str, object]:
    return {
        "status": outcome.status.value,
        "value": thaw_value(outcome.value),
        "error_type": outcome.error_type,
        "error_message": outcome.error_message,
    }


def _outcome_from_data(data: dict[str, object]) -> CommandOutcome:
    return CommandOutcome(
        status=OutcomeStatus(data["status"]),
        value=data["value"],
        error_type=data["error_type"],
        error_message=data["error_message"],
    )


def _command_to_data(command: Command) -> dict[str, object]:
    return {
        "command_id": command.command_id,
        "effect": _effect_to_data(command.effect),
        "decision_on_outcome": command.decision_on_outcome,
    }


def _command_from_data(data: dict[str, object]) -> Command:
    return Command(
        command_id=data["command_id"],
        effect=_effect_from_data(data["effect"]),
        decision_on_outcome=data["decision_on_outcome"],
    )


def _decision_to_data(decision: ModelDecision) -> dict[str, object]:
    return {
        "content": decision.content,
        "command_requests": [
            _effect_to_data(effect) for effect in decision.command_requests
        ],
    }


def _decision_from_data(data: dict[str, object]) -> ModelDecision:
    return ModelDecision(
        content=data["content"],
        command_requests=tuple(
            _effect_from_data(effect) for effect in data["command_requests"]
        ),
    )


def _step_to_data(step: Step) -> dict[str, object]:
    return {
        "step_id": step.step_id,
        "trigger_event_ids": list(step.trigger_event_ids),
        "observed_notice_ids": list(step.observed_notice_ids),
        "decision_cursor": step.decision_cursor,
        "basis_state_version": step.basis_state_version,
        "observed_journal_position": step.observed_journal_position,
        "decision": _decision_to_data(step.decision),
        "commands": [_command_to_data(command) for command in step.commands],
    }


def _step_from_data(data: dict[str, object]) -> Step:
    return Step(
        step_id=data["step_id"],
        trigger_event_ids=_event_ids_from_data(data["trigger_event_ids"]),
        observed_notice_ids=_event_ids_from_data(data.get("observed_notice_ids", [])),
        decision_cursor=data["decision_cursor"],
        basis_state_version=data["basis_state_version"],
        observed_journal_position=data["observed_journal_position"],
        decision=_decision_from_data(data["decision"]),
        commands=tuple(_command_from_data(command) for command in data["commands"]),
    )


def _event_ids_from_data(data: object) -> tuple[str, ...]:
    if type(data) is not list:
        raise TypeError("decision input event ids must be a list")
    return tuple(data)

def encode_payload(payload: EventPayload) -> tuple[str, str]:
    if isinstance(payload, UserMessageReceived):
        kind = _USER_MESSAGE
        data = {"content": payload.content}
        if payload.new_conversation:
            data["new_conversation"] = True
    elif isinstance(payload, StepCommitted):
        kind = _STEP_COMMITTED
        data = {"step": _step_to_data(payload.step), "decision_metadata": thaw_value(payload.decision_metadata)}
    elif isinstance(payload, DispatchAttemptStarted):
        kind = _ATTEMPT_STARTED
        data = {
            "attempt_id": payload.attempt_id,
            "command_id": payload.command_id,
            "attempt_number": payload.attempt_number,
            "claim_token": payload.claim_token,
            "worker_id": payload.worker_id,
        }
    elif isinstance(payload, CommandOutcomeReceived):
        kind = _OUTCOME_RECEIVED
        data = {
            "command_id": payload.command_id,
            "attempt_id": payload.attempt_id,
            "outcome": _outcome_to_data(payload.outcome),
        }
    elif isinstance(payload, AttemptOrphaned):
        kind = _ATTEMPT_ORPHANED
        data = {"command_id": payload.command_id, "attempt_id": payload.attempt_id}
    elif isinstance(payload, DecisionCancelled):
        kind = _DECISION_CANCELLED
        data = {"trigger_event_ids": list(payload.trigger_event_ids)}
    elif isinstance(payload, StepContinuationCancelled):
        kind = _STEP_CONTINUATION_CANCELLED
        data = {"step_event_id": payload.step_event_id}
    elif isinstance(payload, DomainFactCommitted):
        kind = _DOMAIN_FACT_COMMITTED
        data = {
            "fact_type": payload.fact_type,
            "data": thaw_value(payload.data),
            "requests_decision": payload.requests_decision,
            **({"urgent": True} if payload.urgent else {}),
        }
    else:
        raise TypeError(type(payload).__name__)
    return kind, _json_dumps(data)


def decode_payload(
    kind: str,
    schema_version: int,
    payload_json: str,
) -> EventPayload:
    if schema_version != EVENT_SCHEMA_VERSION:
        raise ValueError(f"unsupported event schema version: {schema_version}")
    raw = json.loads(payload_json)
    if not isinstance(raw, dict):
        raise ValueError(f"invalid event payload: {kind}")
    data: dict[str, object] = raw
    if kind == _USER_MESSAGE:
        return UserMessageReceived(data["content"], new_conversation=data.get("new_conversation", False))
    if kind == _STEP_COMMITTED:
        return StepCommitted(_step_from_data(data["step"]), data["decision_metadata"])
    if kind == _ATTEMPT_STARTED:
        return DispatchAttemptStarted(**data)
    if kind == _OUTCOME_RECEIVED:
        return CommandOutcomeReceived(
            command_id=data["command_id"],
            attempt_id=data["attempt_id"],
            outcome=_outcome_from_data(data["outcome"]),
        )
    if kind == _ATTEMPT_ORPHANED:
        return AttemptOrphaned(data["command_id"], data["attempt_id"])
    if kind == _DECISION_CANCELLED:
        return DecisionCancelled(_event_ids_from_data(data["trigger_event_ids"]))
    if kind == _STEP_CONTINUATION_CANCELLED:
        return StepContinuationCancelled(data["step_event_id"])
    if kind == _DOMAIN_FACT_COMMITTED:
        return DomainFactCommitted(
            fact_type=data["fact_type"],
            data=data["data"],
            requests_decision=data["requests_decision"], urgent=data.get("urgent", False),
        )
    raise ValueError(f"unsupported event type: {kind}")


def delivery_fingerprint(draft: EventDraft) -> str:
    kind, payload_json = encode_payload(draft.payload)
    value = {
        "session_id": draft.session_id,
        "event_type": kind,
        "schema_version": draft.schema_version,
        "payload": json.loads(payload_json),
        "causation_id": draft.causation_id,
        "correlation_id": draft.correlation_id,
        "artifact_refs": list(draft.artifact_refs),
    }
    digest = sha256(_json_dumps(value).encode("utf-8")).hexdigest()
    return f"v{DELIVERY_FINGERPRINT_VERSION}:{digest}"
