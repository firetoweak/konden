from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from inspect import isawaitable
from typing import Literal

from konden.runtime import (
    CommandOutcome,
    DomainFactCommitted,
    OutcomeStatus,
    StepCommitted,
    ToolBinding,
    ToolTerminal,
    UserMessageReceived,
)

ANSWER_SOURCE = "clarification_answer"
REPLY_DESCRIPTION = "要回复的用户发言编号。多段对话交错或补报进展时，分别指定对应请求的编号。省略时跟随本次来信。"


def delivery_outcome(result):
    # Only explicit refusals before delivery qualify. An interrupted attempt remains unknown.
    return CommandOutcome(OutcomeStatus.SUCCEEDED if result["ok"] else OutcomeStatus.REJECTED, value=result)


def delivery_binding(handler):
    async def deliver(context, arguments):
        result = await handler(context, arguments)
        return ToolTerminal(delivery_outcome(result))

    return ToolBinding(deliver)


def command_cutoff(events, command_id):
    step = next(e.payload.step for e in reversed(events) if isinstance(e.payload, StepCommitted)
                and any(c.command_id == command_id for c in e.payload.step.commands))
    return step.observed_journal_position


async def check_reply(journal, session_id, command_id, sequence):
    if sequence is None:
        return None
    events = await journal.snapshot(session_id)
    if sequence <= command_cutoff(events, command_id):
        target = events[sequence - 1]
        if isinstance(target.payload, UserMessageReceived):
            if not (target.delivery and target.delivery.source == ANSWER_SOURCE):
                return None
            qid = target.delivery.delivery_id
            if any(
                isinstance(event.payload, DomainFactCommitted)
                and event.payload.fact_type == "clarification.question_sent"
                and event.delivery is not None
                and event.delivery.delivery_id == qid
                and event.payload.data.get("in_inbox")
                for event in events[:sequence]
            ):
                return None
    return {"ok": False, "code": "INVALID_ARGUMENT", "error": "请使用对应请求的用户发言编号。"}


USER_MESSAGE_SENT = "bot.user_message_sent"


DeliverySink = Callable[[str, str, str], Awaitable[None] | None]
"""Route one Session's output. The Host decides where each Session lands."""

PreviewPhase = Literal["started", "delta", "aborted"]
PreviewSink = Callable[
    [str, PreviewPhase, str, str | None],
    Awaitable[None] | None,
]
ThinkingPhase = Literal["started", "delta", "finished", "aborted"]
ThinkingSink = Callable[
    [str, ThinkingPhase, str, str | None],
    Awaitable[None] | None,
]


@dataclass(slots=True)
class PreviewEmitter:
    """Disposable Channel streams, separate from committed messages."""

    sink: PreviewSink | None = None
    thinking_sink: ThinkingSink | None = None
    _active: dict[str, str] = field(default_factory=dict, init=False)
    _thinking: dict[str, str] = field(default_factory=dict, init=False)

    @property
    def enabled(self) -> bool:
        return self.sink is not None or self.thinking_sink is not None

    async def start(self, session_id: str, output_id: str) -> None:
        if self.sink is None:
            return
        self._active[session_id] = output_id
        await _emit_preview(self.sink, session_id, "started", output_id, None)

    async def append(self, session_id: str, output_id: str, text: str) -> None:
        if self.sink is None:
            return
        if self._active[session_id] != output_id:
            raise RuntimeError("preview output is not active")
        await _emit_preview(self.sink, session_id, "delta", output_id, text)

    async def abort(self, session_id: str) -> None:
        if self.sink is None:
            return
        output_id = self._active.pop(session_id, None)
        if output_id is not None:
            await _emit_preview(
                self.sink, session_id, "aborted", output_id, None
            )

    async def start_thinking(self, session_id: str, output_id: str) -> None:
        if self.thinking_sink is None or session_id in self._thinking:
            return
        self._thinking[session_id] = output_id
        await _emit_thinking(
            self.thinking_sink, session_id, "started", output_id, None
        )

    async def append_thinking(
        self, session_id: str, output_id: str, text: str
    ) -> None:
        if self.thinking_sink is None:
            return
        if self._thinking.get(session_id) != output_id:
            raise RuntimeError("thinking output is not active")
        await _emit_thinking(
            self.thinking_sink, session_id, "delta", output_id, text
        )

    async def finish_thinking(self, session_id: str, output_id: str) -> None:
        if self.thinking_sink is None:
            return
        active = self._thinking.pop(session_id, None)
        if active is None:
            return
        if active != output_id:
            raise RuntimeError("finished thinking is not the active stream")
        await _emit_thinking(
            self.thinking_sink, session_id, "finished", output_id, None
        )

    async def abort_thinking(self, session_id: str) -> None:
        if self.thinking_sink is None:
            return
        output_id = self._thinking.pop(session_id, None)
        if output_id is not None:
            await _emit_thinking(
                self.thinking_sink, session_id, "aborted", output_id, None
            )


async def _emit_preview(
    sink: PreviewSink,
    session_id: str,
    phase: PreviewPhase,
    output_id: str,
    text: str | None,
) -> None:
    emitted = sink(session_id, phase, output_id, text)
    if isawaitable(emitted):
        await emitted


async def _emit_thinking(
    sink: ThinkingSink,
    session_id: str,
    phase: ThinkingPhase,
    output_id: str,
    text: str | None,
) -> None:
    emitted = sink(session_id, phase, output_id, text)
    if isawaitable(emitted):
        await emitted


async def emit_delivery(
    sink: DeliverySink,
    session_id: str,
    output_id: str,
    text: str,
) -> None:
    """把助手正文交给 Channel，实时投递与会话历史共用同一输出标识。"""
    emitted = sink(session_id, output_id, text)
    if isawaitable(emitted):
        await emitted
