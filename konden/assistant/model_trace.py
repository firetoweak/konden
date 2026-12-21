"""Recorded model exchanges shared by decision making and execution trace."""

from datetime import UTC, datetime
import json
from uuid import uuid4

from konden.assistant.context.tool_view import public_arguments, public_extensions
from konden.runtime.events import DeliveryIdentity, DomainFactCommitted, EventDraft

MODEL_RESPONSE_REJECTED = "assistant.model_response_rejected"


def model_manifest(frame, model, messages, tools, tool_choice, result):
    usage = result.usage
    response = result.response
    return {
        "schema": "decision-replay-manifest/v2",
        "decision_basis": {
            "trigger_event_ids": list(frame.trigger_event_ids),
            "decision_cursor": frame.decision_cursor,
            "basis_state_version": frame.basis_state_version,
            "observed_journal_position": frame.observed_journal_position,
            "visible_event_ids": list(frame.state.visible_event_ids),
        },
        "request": {
            "projector": "model-context/v1",
            "model": model,
            "messages": messages,
            "tools": tools,
            "tool_choice": tool_choice,
        },
        "response": {
            "content": response.content,
            "calls": [{"id": call.id, "name": call.name, "arguments": public_arguments(call.name, call.arguments)}
                      for call in response.calls],
            "message_extensions": public_extensions(response.message_extensions),
        },
        "usage": {
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "cache_read_input_tokens": usage.cached_input_tokens,
            "cache_write_input_tokens": usage.cache_write_input_tokens,
        },
    }


def save_model_manifest(gateway, session_id, manifest) -> str:
    return gateway.for_session(session_id).save(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True)
    ).artifact_id


async def record_rejected_response(journal, gateway, frame, manifest, *, correcting: bool) -> None:
    session_id = frame.state.session_id
    ref = save_model_manifest(gateway, session_id, manifest)
    exchange_id = uuid4().hex
    await journal.accept_delivery(EventDraft(
        event_id=f"event_{exchange_id}",
        session_id=session_id,
        payload=DomainFactCommitted(MODEL_RESPONSE_REJECTED, {
            "usage": manifest["usage"],
            "correcting": correcting,
        }),
        occurred_at=datetime.now(UTC),
        causation_id=frame.trigger_event.event_id,
        artifact_refs=(ref,),
        delivery=DeliveryIdentity(MODEL_RESPONSE_REJECTED, exchange_id),
    ))
