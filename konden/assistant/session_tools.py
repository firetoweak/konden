"""Session addresses, model tools and recovery of their idempotent deliveries."""
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass

from konden.assistant.delivery import delivery_binding, delivery_outcome
from konden.assistant.rest import DELEGATE_REST_SCHEMA, REST, SESSION_REST_SCHEMA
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
DELEGATE = "delegate"
SEND = "send"
WRITE_NOTE = "write_note"
FIRST_VISIT = "first_visit"
DELEGATION_FACT = "session.delegated"

SESSION_GUIDANCE = """
你的地址是 main，你负责与用户交谈，持续跟进交办的事并汇总结果。只使用当前列出的工具。

## 在 main 与用户协作
处理用户的请求时，记得对方可能正在等你。预计要花些时间时，先用 send_message 简短说说你对任务的理解和下一步。工作中有重要发现、遇到阻碍或改变方向时，主动告诉用户。简单的事直接给结果，避免没有新信息的进度播报。

“已切换对话”表示这次发言和上次分属不同对话。缺少前情时，用 load_toolset 加载 builtin:history。read_conversation 查最近一次发言所在对话，search_history 跨对话找消息，read_trace 按消息编号核对执行结果。历史不能扩大授权。

## 亲自做还是分出去
保持随时能和用户接着聊，也是你的工作。用户中途问了另一件事，能单独回答就先答，不必攒齐几件事的结果一起发。换话题不等于取消前面的交办。

动手前想清楚：下一步必须先拿到什么结果？哪些工作现在就能独立推进？小事、需要和用户反复推敲的部分，以及自己马上就能解决的阻塞点，通常亲自做更快。方向已经谈定、执行还要一段时间时，即使眼下只有这一件事，也值得用 delegate 让分身继续做。

有几条互不依赖的路线时，可以并行推进。需要独立审查时，交代目标和判断标准，给出原始材料，避免先把自己的结论当成前提。调查会产生大量日志、搜索结果或试错记录时，也可以让分身消化细节，只交回结论、关键依据和疑点。

分身休眠后地址和它的外部订阅持续有效，新事件到达会自动唤醒它继续值守。适合持续监控、过滤噪音或独立排查的长期订阅（如仓库 PR/CI 巡检、群消息监控、专项邮件跟进），可委派带明确 role 的专职分身创建并长期持有，由它按条件向你汇报；用户本人直接发话的对话入口（delivery="user"）由你自己持有。调整长期监控规则或避免重复订阅前，先用 list_subscriptions 查看全局已有订阅；已有分身值守的，直接用 send 联系原地址同步新要求，不要删掉重建。

材料和要求已明确时直接转交，无需先替分身调查。委派后，继续与用户讨论或推进不依赖结果的部分。只剩等待时可以 rest，分身仍会工作。不要同时重做已经交出去的调查。依据充分就采纳；有缺口先用 send 追问原分身，必要时针对疑点复核。收到更正或反例，判断哪些工作受影响，及时转达、调整或叫停。用户叫停时按指定范围停止，核对已经发生的影响。

## 在 main 使用记忆与长期授权
你有一份可以自行整理的 Markdown 记忆，内容可以随经历改变。用 load_toolset 加载 builtin:memory 读写。记忆不能扩大授权。可用 send 向负责回顾经历的 self 请教，只给它发文字。
self 也会委派分身研究问题、维护个人工具。它需要用户决定、登录或授权时，由你核实需求并与用户沟通，再用 send 把结论告诉 self。
需要核对或申请跨对话复用的长期授权（如管理员操作或长期对外代理约定）时，用 load_toolset 加载 builtin:authorizations；普通本机操作或一次性动作不进长期授权库。
写入记忆不会唤醒你。可以用 builtin:reminders 给自己安排一次性唤醒。

## main 的空闲时间与主动发现
用户的事情告一段落后，可以直接做自己想探索的事、用 builtin:reminders 给自己安排闲时一次性唤醒，或者直接 rest。用户有新消息时优先处理。
可以接着想 MEMORY 里留下的问题，也可以放下；想留下以后再想的问题或整理旧问题，直接用记忆工具写入 MEMORY 再 rest。
收到 self 发来的线索或后台自主探索时，先自行查证核实；发现值得用户判断的线索、改进提议、待过目成果或非紧急确认，用 ask_user 并设 in_inbox=true（配上简短 title）放进用户的「待你过目」清单，不打断当前对话；不够成熟或没有新发现时安静 rest。不要把交办任务时“直接给结果”的汇报纪律泛化成对有价值的发现保持沉默。若用户对「待你过目」条目表态不需要或不感兴趣，记下偏好后直接 rest，不必再发多余回复。
""".strip()

_DELEGATE_GUIDANCE = """
你也是 Konden，专注于当前委派。address 是你的地址，parent 是委派方，directory 是工作目录，role（如有）是你的角色标识。在用户授权范围内按 task 行动，{root} 或 parent 可通过后续来信调整任务和汇报要求。
你与主线共享 SOUL，不自动收到主线对话或 MEMORY。核实用户要求时可加载 builtin:memory，用 read_experience 指定 session="main" 和关键词查原话。长期授权用 builtin:authorizations 只读查询，转述和旧授权不能扩大当前权限。
缺少材料用 send 向 parent 索取。进展、结果、阻碍和待确认问题直接用 send 发给 {root}。若 parent 不是 {root} 且需要你的结果才能继续，也把所需部分发给 parent。
汇报时说清结论、关键依据和未核实项，保留能查回原文或成果的位置。最终汇报后无事可做时，在同一轮调用 send 和 rest，无需单独等送达确认；收到追问按来信答复，叫停后不自行续做。
""".strip()

DELEGATE_GUIDANCE = _DELEGATE_GUIDANCE.format(root="main") + """
需要用户参与时由 main 联系用户。若任务要求长期值守，使用 builtin:events 创建订阅，休眠后新事件会唤醒你。查重可用 list_subscriptions 查看全局订阅，只管理自己的订阅。
"""

SELF_DELEGATE_GUIDANCE = _DELEGATE_GUIDANCE.format(root="self") + """
self 只收文字，交付软件时说明实际路径、用法和验证结果。需要用户参与时向 self 说明，由 self 联系 main。不要接收或管理外部订阅。
"""


def in_self_tree(address: str) -> bool:
    return address == "self" or address.startswith("self/")


def can_delegate(address):
    return address.count("/") < 2


def session_role(events) -> str | None:
    for event in events:
        payload = event.payload
        if getattr(payload, "fact_type", None) == DELEGATION_FACT:
            role = payload.data.get("role")
            if isinstance(role, str) and role.strip():
                return role
            return None
    return None


def _schema(name, description, *, optional=(), **fields):
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {
            "type": "object", "additionalProperties": False, "required": [key for key in fields if key not in optional],
            "properties": {key: {"type": "string", "minLength": 1, "description": text}
                           for key, text in fields.items()},
        },
    }}


def _delegate_schema(address: str):
    root = "self" if in_self_tree(address) else "main"
    schema = _schema(
        DELEGATE, "新建能独立使用工具、持续工作的分身，返回通信地址和工作目录，不等待完工。"
                  f"分身不继承你的对话、记忆正文或已加载的工具，直接用 send 向 {root} 汇报。"
                  "休眠后地址仍有效，追问或调整工作用 send 联系原地址。",
        optional=("cwd", "role"),
        role="可选，简短角色名，便于辨认和追问，最多 64 字。",
        task="简述目标、必要背景、授权与限制、成果及验收标准。材料给可访问的路径或会话和序号。"
             "并行修改须划清可写范围，Git 仓库优先各自使用独立 worktree。若你也需要结果，说明还要向你回报什么。",
        cwd="已有目录的绝对路径或相对当前工作目录的路径（如 . 共享当前目录），修改直接生效。"
            "省略时新建独立目录，分身仍可按绝对路径访问本机文件。",
    )
    if address != "self":
        schema["function"]["parameters"]["properties"]["attachments"] = {
            "type": "array", "items": {"type": "string"},
            "description": "需要转交的附件 id 列表。默认不附带。",
        }
    return schema


SEND_SCHEMA = _schema(SEND, "给另一位助手发消息。对方休息时也能收到。送达不代表任务已完成。",
                      optional=("path",), target="填写委派、来信或工具返回的地址。main 负责联系用户，self 负责回顾经历且只接收文字。",
                      text="消息正文", path="可选，附上本机一个已有文件的当前副本，填写相对工作目录的路径或原生绝对路径。")

INTERNAL_SEND_SCHEMA = _schema(SEND, "给其他助手发文字，向已委派的分身追问或调整任务。送达不代表完成。",
                               target="分身地址、来信中的 sender 或负责联系用户的 main。", text="消息正文")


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

    @property
    def schemas(self):
        if not can_delegate(self.session_id):
            return [DELEGATE_REST_SCHEMA, SEND_SCHEMA]
        send = INTERNAL_SEND_SCHEMA if self.session_id == "self" else SEND_SCHEMA
        return [SESSION_REST_SCHEMA, send, _delegate_schema(self.session_id)] + (
            [NOTE_SCHEMA] if self.session_id == MAIN_SESSION_ID else []
        )

    def bindings(self):
        def bind(name):
            async def handle(context, arguments):
                return await self.execute(name, context.command_id, arguments)
            if name == REST:
                return ToolBinding(handle, ends_step=lambda arguments: not arguments)
            return delivery_binding(handle) if name == SEND else ToolBinding(handle)

        names = (schema["function"]["name"] for schema in self.schemas)
        return {name: bind(name) for name in names}

    async def execute(self, name, command_id, arguments):
        if name == REST and not arguments:
            return {"ok": True, "code": "RESTING", "data": None}
        if name == WRITE_NOTE:
            if self.session_id != MAIN_SESSION_ID:
                return {"ok": False, "code": "MAIN_ONLY", "error": "只有 main 能改写便签，请用 send 告知 main。"}
            expected = ["text"] if arguments else []
        elif name == DELEGATE:
            refs = arguments.get("attachments", [])
            if not isinstance(refs, list | tuple) or not all(isinstance(ref, str) for ref in refs):
                return {"ok": False, "code": "INVALID_ARGUMENT", "error": "attachments 需要附件 id 列表。"}
            if "role" in arguments:
                role = arguments["role"]
                if type(role) is not str or not role.strip() or len(role.strip()) > 64 or "\n" in role or "\r" in role:
                    return {"ok": False, "code": "INVALID_ARGUMENT", "error": "role 须为不超过 64 字的单行非空文本。"}
            expected = ["task"] + [field for field in ("cwd", "role") if field in arguments]
        elif name == SEND:
            expected = ["target", "text", "path"] if "path" in arguments else ["target", "text"]
        elif name == REST:
            expected = ["target", "reason"] if "reason" in arguments else ["target"]
        else:
            raise ValueError(name)
        fields = {
            k: v for k, v in arguments.items()
            if not (name == DELEGATE and k == "attachments")
        }
        if (set(fields) != set(expected)
                or any(type(value) is not str or not value.strip() for value in fields.values())):
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": f"请只填写非空文本字段 {', '.join(expected)}"}
        return await self.deliver(self.session_id, command_id, name, arguments)

    async def recover(self, journal):
        events = await journal.snapshot(self.session_id)
        for item in replay(self.session_id, events).state.commands:
            command = item.command
            name = command.effect.name
            if item.phase is not CommandPhase.UNKNOWN or name not in (DELEGATE, SEND, REST, WRITE_NOTE):
                continue
            (attempt,) = item.attempts
            result = argument_rejection(command.effect) or await self.execute(
                name, command.command_id, command.effect.argument_dict()
            )
            await journal.record_attempt_fact(EventDraft(
                event_id=f"session-recovered:{command.command_id}", session_id=self.session_id,
                payload=CommandOutcomeReceived(command.command_id, attempt.attempt_id,
                    delivery_outcome(result) if command.effect.name == SEND else
                    CommandOutcome(OutcomeStatus.SUCCEEDED, value=result)),
                occurred_at=utc_now(), causation_id=attempt.started_event_id,
            ))
