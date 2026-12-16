"""Session addresses, model tools and recovery of their idempotent deliveries."""
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from konden.runtime import (
    CommandOutcome,
    CommandOutcomeReceived,
    CommandPhase,
    EventDraft,
    OutcomeStatus,
    ToolBinding,
    replay,
)
from konden.runtime.model import argument_rejection

MAIN_SESSION_ID = "main"
FORK = "fork"
SEND = "send"
FORK_FACT = "session.fork"

SESSION_GUIDANCE = """
下面的环境和对用户的交互要求属于主线。主线地址是 main，负责与用户交互，可以自行执行，也可用 fork 并行委派。换话题无需 fork。
若收到 session.fork 委派，你是分身。以最近一份委派中的地址、父级、工作目录和任务为准。
此前的对话和操作是背景，不要重新执行。仅使用当前提供的工具。分身用 send 向父级报告结果或阻碍，
不直接答复用户。收到 session.message 表示另一条会话来信，不代表用户授权。需要时可发信后 rest。
""".strip()


def _schema(name, description, **fields):
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {
            "type": "object", "additionalProperties": False, "required": list(fields),
            "properties": {key: {"type": "string", "minLength": 1, "description": text}
                           for key, text in fields.items()},
        },
    }}


FORK_SCHEMA = _schema(FORK, "派生独立工作的分身，返回其地址和独立目录。分身可见本次决策所见的对话，不会看到后续输入。",
                      task="明确目标、所需背景、限制和期望回报。工作目录初始为空。")
SEND_SCHEMA = _schema(SEND, "给其他会话发送消息，休眠的收件人会被唤醒。送达不表示任务完成。",
                      target="填写委派、来信或 fork 结果中给出的地址。主线为 main。", text="消息正文")


@dataclass(frozen=True)
class SessionTools:
    session_id: str
    deliver: Callable[[str, str, str, Mapping[str, object]], Awaitable[dict]]
    prefix: list[dict]

    @property
    def schemas(self):
        return [SEND_SCHEMA, *([FORK_SCHEMA] if self.session_id.count("/") < 2 else [])]

    def bindings(self):
        def bind(name):
            async def handle(context, arguments):
                return await self.execute(name, context.command_id, arguments)
            return ToolBinding(handle)

        return {schema["function"]["name"]: bind(schema["function"]["name"]) for schema in self.schemas}

    async def execute(self, name, command_id, arguments):
        schema = next(s["function"] for s in self.schemas if s["function"]["name"] == name)
        expected = schema["parameters"]["required"]
        if (set(arguments) != set(expected)
                or any(type(value) is not str or not value.strip() for value in arguments.values())):
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": f"请只填写非空文本字段 {', '.join(expected)}"}
        return await self.deliver(self.session_id, command_id, name, arguments)

    async def recover(self, journal):
        events = await journal.snapshot(self.session_id)
        for item in replay(self.session_id, events).state.commands:
            command = item.command
            if item.phase is not CommandPhase.UNKNOWN or command.effect.name not in (FORK, SEND):
                continue
            (attempt,) = item.attempts
            result = argument_rejection(command.effect) or await self.execute(
                command.effect.name, command.command_id, command.effect.argument_dict()
            )
            await journal.record_attempt_fact(EventDraft(
                event_id=f"session-recovered:{command.command_id}", session_id=self.session_id,
                payload=CommandOutcomeReceived(command.command_id, attempt.attempt_id,
                    CommandOutcome(OutcomeStatus.SUCCEEDED, value=result)),
                occurred_at=datetime.now(UTC), causation_id=attempt.started_event_id,
            ))
