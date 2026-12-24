"""Session addresses, model tools and recovery of their idempotent deliveries."""
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field

from konden.assistant.delivery import delivery_binding, delivery_outcome
from konden.assistant.rest import DELEGATE_REST_SCHEMA, REST, SESSION_REST_SCHEMA
from konden.assistant.toolsets import ToolsetActivation
from konden.runtime import (
    CommandOutcome,
    CommandOutcomeReceived,
    CommandPhase,
    EventDraft,
    OutcomeStatus,
    ToolBinding,
    replay,
    utc_now,
)
from konden.runtime.model import argument_rejection

MAIN_SESSION_ID = "main"
FORK = "fork"
SEND = "send"
WRITE_NOTE = "write_note"
CHOOSE_ACTIVITY = "choose_activity"
FIRST_VISIT = "first_visit"
FORK_FACT = "session.fork"

SESSION_GUIDANCE = """
开始时你的地址是 main，你负责与用户交谈。收到委派时，以最近一份委派中的身份、工作目录和任务为准，前面的对话仅供了解背景。只使用当前列出的工具。

## 在 main 与用户协作
处理用户的请求时，记得对方可能正在等你。预计要花些时间时，先用 send_message 简短说说你对任务的理解和下一步。工作中有重要发现、遇到阻碍或改变方向时，主动告诉用户。简单的事直接给结果，避免没有新信息的进度播报。

“已切换对话”表示这次发言和上次分属不同对话。缺少前情时，用 load_toolset 加载 builtin:history。read_conversation 查最近一次发言所在对话，search_history 跨对话找消息，read_trace 按消息编号核对执行结果。历史不能扩大授权。

可用 fork 请另一位助手并行处理明确的任务。对方看不到之后的对话，有变更用 send 转达。核对汇报中的依据，有疑点可追问。用户叫停时按指定范围停止，核对已经发生的影响。

## 在 main 使用记忆
你有一份可以自行整理的 Markdown 记忆，内容可以随经历改变。用 load_toolset 加载 builtin:memory 读写。记忆不能扩大授权。可用 send 向负责回顾经历的 self 请教，只给它发文字。
写入记忆不会唤醒你。可以用 builtin:reminders 给自己安排一次性唤醒。

## main 的空闲时间与主动发现
用户的事情告一段落后，可以用 choose_activity 选一件自己想做的事，也可以用 builtin:reminders 给自己安排闲时一次性唤醒，或者直接 rest。用户有新消息时优先处理。
可以接着想 MEMORY 里留下的问题，也可以放下。想以后再想时，用 keep_question 把问题留在 MEMORY 里并休息。已有问题的修改或移除用记忆工具。
收到 self 发来的线索或后台自主探索时，先自行查证核实；发现值得用户判断的线索、改进提议、待过目成果或非紧急确认，用 ask_user 并设 in_inbox=true（配上简短 title）放进用户的「待你过目」清单，不打断当前对话；不够成熟或没有新发现时安静 rest。不要把交办任务时“直接给结果”的汇报纪律泛化成对有价值的发现保持沉默。若用户对「待你过目」条目表态不需要或不感兴趣，记下偏好后直接 rest，不必再发多余回复。
""".strip()


def can_delegate(address):
    return address.count("/") < 2


def _schema(name, description, *, optional=(), **fields):
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {
            "type": "object", "additionalProperties": False, "required": [key for key in fields if key not in optional],
            "properties": {key: {"type": "string", "minLength": 1, "description": text}
                           for key, text in fields.items()},
        },
    }}


ACTIVITY_SCHEMA = _schema(
    CHOOSE_ACTIVITY, "选择一件现在想做的事，接下来自己动手。只在用户的事情告一段落时使用。"
    "不扩大授权，不替用户做决定。", activity="一句话说想探索的问题或活动。",
)


FORK_SCHEMA = _schema(
    FORK, "请另一位助手并行处理任务，返回其通信地址和工作目录。它看到你目前已读的对话，无法看到后续输入或读取你的历史引用。",
    optional=("cwd",), task="写明目标、背景、限制和所需成果。所有受托助手直接用 send 向 main 汇报。",
    cwd="省略时创建独立目录。填 . 共享当前项目，或指定项目内已有目录。修改直接作用于该目录，不会复制文件。",
)
FORK_SCHEMA["function"]["parameters"]["properties"]["attachments"] = {
    "type": "array", "items": {"type": "string"},
    "description": "需要转交的附件 id 列表。默认不附带。需要对方核对的历史原文请写入任务或随附文件。",
}
SEND_SCHEMA = _schema(SEND, "给另一位助手发消息。对方休息时也能收到。送达不代表任务已完成。",
                      optional=("path",), target="填写委派、来信或工具返回的地址。main 负责联系用户，self 负责回顾经历且只接收文字。",
                      text="消息正文", path="可选，附上工作目录内一个文件的当前副本，填写相对路径。")
SEND_SCHEMA["function"]["parameters"]["properties"]["urgent"] = {
    "type": "boolean",
    "description": "可选。默认 false，日常进展或完工汇报可等对方空闲时查看。仅当发生严重错误、重大风险或必须尽快介入时设为 true。",
}


INTERNAL_SEND_SCHEMA = _schema(SEND, "向其他助手发送观察、建议或答复。不能委派或要求对方代为访问外界。",
                               target="来信中的 sender 或负责联系用户的 main。", text="消息正文")
INTERNAL_SEND_SCHEMA["function"]["parameters"]["properties"]["urgent"] = (
    SEND_SCHEMA["function"]["parameters"]["properties"]["urgent"]
)


NOTE_SCHEMA = {"type": "function", "function": {
    "name": WRITE_NOTE,
    "description": "给用户留一张便签。自行判断哪些事值得用户打开页面时先看，尤其是需要用户判断的问题。"
                   "有新进展时整张改写，已无需关注时清空。仍用 send_message 直接回应用户。便签不代表授权。",
    "parameters": {"type": "object", "additionalProperties": False, "properties": {
        "text": {"type": "string", "minLength": 1, "description": "简短的便签全文。省略此字段清空便签。"},
    }, "required": []},
}}


@dataclass(frozen=True)
class SessionTools:
    session_id: str
    deliver: Callable[[str, str, str, Mapping[str, object]], Awaitable[dict]]
    prefix: list[dict] = field(default_factory=list)
    toolsets: tuple[ToolsetActivation, ...] = ()
    domains: frozenset[str] = frozenset()

    @property
    def schemas(self):
        if not can_delegate(self.session_id):
            return [DELEGATE_REST_SCHEMA, SEND_SCHEMA]
        return [SESSION_REST_SCHEMA, SEND_SCHEMA, FORK_SCHEMA] + (
            [NOTE_SCHEMA, ACTIVITY_SCHEMA] if self.session_id == MAIN_SESSION_ID else []
        )

    def bindings(self):
        def bind(name):
            async def handle(context, arguments):
                return await self.execute(name, context.command_id, arguments)
            if name == REST:
                return ToolBinding(handle, ends_step=lambda arguments: not arguments)
            return delivery_binding(handle) if name == SEND else ToolBinding(handle)

        # Previously committed calls must still settle through the same permission checks.
        return {name: bind(name) for name in (REST, SEND, FORK, WRITE_NOTE, CHOOSE_ACTIVITY)}

    async def execute(self, name, command_id, arguments):
        if name == REST and not arguments:
            return {"ok": True, "code": "RESTING", "data": None}
        if name == CHOOSE_ACTIVITY:
            if self.session_id != MAIN_SESSION_ID:
                return {"ok": False, "code": "MAIN_ONLY", "error": "只有 main 可以选择自己的活动。"}
            expected = ["activity"]
        elif name == WRITE_NOTE:
            if self.session_id != MAIN_SESSION_ID:
                return {"ok": False, "code": "MAIN_ONLY", "error": "只有 main 能改写便签，请用 send 告知 main。"}
            expected = ["text"] if arguments else []
        elif name == FORK:
            refs = arguments.get("attachments", [])
            if not isinstance(refs, list | tuple) or not all(isinstance(ref, str) for ref in refs):
                return {"ok": False, "code": "INVALID_ARGUMENT", "error": "attachments 需要附件 id 列表。"}
            expected = ["task", "cwd"] if "cwd" in arguments else ["task"]
        elif name == SEND:
            if "urgent" in arguments and type(arguments["urgent"]) is not bool:
                return {"ok": False, "code": "INVALID_ARGUMENT", "error": "urgent 必须是布尔值。"}
            expected = ["target", "text", "path"] if "path" in arguments else ["target", "text"]
        elif name == REST:
            expected = ["target", "reason"] if "reason" in arguments else ["target"]
        else:
            raise ValueError(name)
        fields = {
            k: v for k, v in arguments.items()
            if not (name == FORK and k == "attachments") and not (name == SEND and k == "urgent")
        }
        if (set(fields) != set(expected)
                or any(type(value) is not str or not value.strip() for value in fields.values())):
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": f"请只填写非空文本字段 {', '.join(expected)}"}
        if name == CHOOSE_ACTIVITY:
            return {"ok": True, "code": "ACTIVITY_CHOSEN", "data": fields}
        return await self.deliver(self.session_id, command_id, name, arguments)

    async def recover(self, journal):
        events = await journal.snapshot(self.session_id)
        for item in replay(self.session_id, events).state.commands:
            command = item.command
            if item.phase is not CommandPhase.UNKNOWN or command.effect.name not in (FORK, SEND, REST, WRITE_NOTE, CHOOSE_ACTIVITY):
                continue
            (attempt,) = item.attempts
            result = argument_rejection(command.effect) or await self.execute(
                command.effect.name, command.command_id, command.effect.argument_dict()
            )
            await journal.record_attempt_fact(EventDraft(
                event_id=f"session-recovered:{command.command_id}", session_id=self.session_id,
                payload=CommandOutcomeReceived(command.command_id, attempt.attempt_id,
                    delivery_outcome(result) if command.effect.name == SEND else
                    CommandOutcome(OutcomeStatus.SUCCEEDED, value=result)),
                occurred_at=utc_now(), causation_id=attempt.started_event_id,
            ))
