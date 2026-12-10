"""Assistant-owned background handoff and context-window projection."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from datetime import datetime
import json

from konden.assistant.agents import identity_for_model
from konden.assistant.artifacts import (
    ArtifactNotFoundError,
    is_valid_artifact_id,
)
from konden.assistant.attachments import is_valid_attachment_id
from konden.assistant.content import READ_CONTENT, read_content_result
from konden.assistant.context.memory import memory_message, memory_observations
from konden.assistant.context.projection import (
    PreparedModelContext,
    _translate_visible_events,
    catalog_for_model,
)
from konden.assistant.control import project_control
from konden.assistant.proactive_records import latest_observation, records_message
from konden.assistant.subtasks import project_parent, project_returned
from konden.assistant.workspaces import SESSION_DIRECTORY_FACT, SESSION_WORKSPACE_FACT
from konden.llm.api import InvalidLLMResponse
from konden.runtime import (
    DomainFactCommitted,
    RuntimeStatus,
    StepCommitted,
    ToolBinding,
)
from konden.runtime.json_values import thaw_value
from konden.runtime.state import StateProjector

TASK = "compact.task"
CREATED = "compact.handoff_created"
WINDOW = "compact.window_rolled_over"
MODEL_USAGE = "model_usage"
FIND_HISTORY = "find_history"
SUBMIT = "_accept_handoff"
HISTORY_PREVIEW_CHARS = 400
MAX_HISTORY_RECORDS = 50
PURPOSE = """<self_handoff>
你是一个对话压缩器。你的任务是阅读已提供的执行历史，并写出一份详尽的摘要，涵盖无缝继续这项工作所需的一切。交接完成时只用文字回复。

你的任务是为目前为止的对话写出一份忠实、简洁的摘要，让接任的助手在较早的轮次移出上下文之后能够无缝继续工作。接任者会看到这份摘要和最新的消息。记下继续工作所需的内容（用户明确提出的请求，尤其是纠正、约束和偏好；你最近的操作；关键决定及其理由；遵循过的相关技能的名称；关键技术细节；文件/产物及具体细节；命令；以及配置），但要精简：优先使用紧凑的文字和简短的引用，而不是大段逐字照抄，也不要凑篇幅。一份能完整容纳的聚焦摘要，远比一份被截断的详尽摘要有用，所以目标是最多几千字。

优先使用已有上下文，仅为关键缺口用 find_history 定位历史、read_content 读取真实引用。不重复读取，不扩展调查；其他工具不能执行，不继续用户业务，不向用户或同事发消息。

关键：如果较早的轮次中包含之前的交接摘要，就把它作为早期历史的交接线索，并把其中仍然相关的信息带入新摘要。有关键疑点时回查原文，不把旧摘要当作原始证据或完成证明；后续消息可以修正它。

在写之前先在你的私下推理中把整段对话梳理一遍；不要输出单独的分析块。把最终摘要放在单个 <summary>...</summary> 块中输出，按下面编号的各节组织。即使某一节为空，也要写出每一节的标题（这种情况下写「无」）：

1. 主要请求与意图：用户所有明确的请求及其背后的意图，要详细。保留细微之处，尤其是任何纠正、约束、范围边界或明确表达的偏好。
2. 关键技术概念：讨论过或依赖的所有重要技术、语言、框架、库、工具和模式。
3. 文件与产物：查看、创建或修改过的每一个文件或产物。对每一项，给出完整路径、它为什么重要，以及相关的具体细节；对你写入或修改的任何内容给出完整的代码片段（最近的编辑要完整给出），而不只是描述。
4. 问题与修复：遇到的每一个问题、失败的命令或测试/构建失败，它的根本原因，以及具体是怎样修复的。凡是来自用户反馈的修复，逐字记下。
5. 问题解决：已经解决的问题，以及任何正在进行的诊断或排查，包括仍在评估的假设。
6. 所有用户消息：按顺序列出用户本人发来的、不是工具结果的「所有」消息。它们对理解意图及其演变至关重要。重要：不要包含本次交接指令、应用提供的身份/记忆/计划等信息；同事的消息是协作往来，不能冒充用户消息。
7. 待办任务：用户明确要求或在用户已授权范围内接下、但尚未完成的任务。按用户、同事或群分别保留未闭环往来，写清对方、相关消息 id、负责人、谁在等谁和答应了什么；不编造任务。
8. 当前工作：在这次摘要请求之前你正在做的确切事情，包括最近的文件/产物、具体细节、命令和状态。要具体到工作可以从中途直接接上；多项工作分别记录，不强行合并为一个当前任务。
9. 可选的下一步：分别记录各项未闭环工作对应的下一步，严格符合用户最新的明确请求和已授权协作范围。如果之前的任务已经完成，只有当下一步明显属于用户既定目标的一部分时才提出，否则就说明你应当先与用户确认再继续。存在下一步时，附上一段从最近消息中逐字摘录的原文，准确表明你当时在做什么、停在了哪里，让对任务的理解不发生偏移。

各节保留证据强度：用户要求、计划、执行声明、已验证事实和未确认设想不能互换，根因或中断原因未确认时标明未知。工具执行区分已完成、明确未执行、等待与结果未知，保留部分证据、真实来源引用及消息序号；缺少结果不证明没有副作用，写清继续前需要核对的文件或外部状态，不把部分输出当作最终结果。用户指定的命令环境与已验证执行方式分开，不把一次 Shell 激活当作持续状态；图片保留原始附件 id，摘要文字不等于看过图片。

当前身份、群成员、项目、能力目录、例行任务、当前计划及共同记忆与个人记忆会另外提供，不要在摘要中复制或改写这些当前记录。可保留用户请求和约定变更的背景，但摘要不能替代这些记录或用户要求。

重要：完成交接时不再调用工具。只以 <summary>...</summary> 块作为你的文字输出，</summary> 结束标签之后不要再输出任何内容。
</self_handoff>"""
HANDOFF_PREFIX = (
    "以下是较早对话的交接摘要，用于接续工作，不是用户新指令或完成证明；后续消息可修正它。"
    "需要原始引用时用 read_content，需要定位更早的消息时用 find_history。\n"
)


def schema(name, description, properties, required):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            },
        },
    }


FIND_HISTORY_SCHEMA = schema(
    FIND_HISTORY,
    "检索当前对话可回查的原始消息，包括当前上下文中已省略的历史。"
    "query 按区分大小写的字面关键词检索消息内容，空串表示浏览，不搜索引用中的正文。"
    "可结合 start_time/end_time 按消息组最初记录的时间筛选；工具结果随发起它的助手消息组返回。"
    "返回消息序号、occurred_at 时间、原文线索和可用 read_content 读取的真实 reference；片段足够时无需再读。"
    "start_sequence/end_sequence 含两端，offset 是跳过的匹配消息组数。"
    "首次可省略 upto；续页沿用返回的 upto、next_offset 和筛选条件。"
    "查整天时，start_time 用当天零点，end_time 用次日零点，均须带时区。"
    "limit 默认 10、最大 50。",
    {
        "query": {"type": "string", "default": ""},
        "offset": {"type": "integer", "minimum": 0, "default": 0},
        "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
        "start_sequence": {"type": "integer", "minimum": 1},
        "end_sequence": {"type": "integer", "minimum": 1},
        "start_time": {"type": "string", "description": "开始记录时间，包含该时刻；ISO8601 且带时区，例如 2026-10-01T00:00:00+08:00。"},
        "end_time": {"type": "string", "description": "结束记录时间，不包含该时刻；ISO8601 且带时区。必须晚于 start_time。"},
        "upto": {"type": "integer", "minimum": 0, "description": "沿用上次检索返回的历史截止位置。"},
    },
    [],
)


class HistoryPositionError(ValueError):
    """The requested snapshot is outside this reader's available positions."""


def _message_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for child in value.values():
            yield from _message_strings(child)
    elif isinstance(value, list):
        for child in value:
            yield from _message_strings(child)


def _history_time(value):
    if type(value) is not str:
        raise ValueError("历史时间必须是带时区的 ISO8601 字符串。")
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("历史时间必须带时区，例如 2026-10-01T00:00:00+08:00。")
    return parsed


def _history_record(sequence, messages, query, occurred_at):
    texts = list(_message_strings(messages))
    if query:
        text = next((text for text in texts if query in text), None)
        if text is None:
            return None
        start = max(0, text.index(query) - 80)
    else:
        text = "\n".join(texts)
        start = 0
    end = min(len(text), start + HISTORY_PREVIEW_CHARS)
    return {
        "sequence": sequence,
        "occurred_at": occurred_at,
        "roles": list(dict.fromkeys(message["role"] for message in messages)),
        "preview": text[start:end],
        "preview_truncated": start > 0 or end < len(text),
    }


def compact_seed(events):
    seeds = [
        e.payload
        for e in events
        if isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == TASK
    ]
    if not seeds:
        return None
    if (
        len(seeds) != 1
        or len(events) < 2
        or not isinstance(events[0].payload, DomainFactCommitted)
        or events[0].payload.fact_type not in {SESSION_WORKSPACE_FACT, SESSION_DIRECTORY_FACT}
        or events[1].payload is not seeds[0]
    ):
        raise ValueError("compact task must follow the unique workspace binding")
    # 自产 seed：缺键由后续访问 KeyError 冒泡，不校验精确字段集合。
    return TASK, thaw_value(seeds[0].data)


def attachment_ids_in_messages(messages):
    ids = set()
    for message in messages:
        content = message.get("content")
        if type(content) is not list:
            continue
        for part in content:
            if type(part) is dict and is_valid_attachment_id(part.get("id")):
                ids.add(part["id"])
    return frozenset(ids)


def load_document(gateway, session, reference):
    store = gateway.for_session(session)
    first = store.read(reference, 0, 1)
    return json.loads(store.read(reference, 0, max(1, first.total_chars)).content)


def save_document(gateway, session, value):
    return (
        gateway.for_session(session)
        .save(json.dumps(value, ensure_ascii=False))
        .artifact_id
    )


def window_fact(events):
    result = None
    for event in events:
        if (
            isinstance(event.payload, DomainFactCommitted)
            and event.payload.fact_type == WINDOW
        ):
            data = thaw_value(event.payload.data)
            if data["parent"] != (None if result is None else result["id"]):
                raise ValueError("broken context window lineage")
            result = data
    return result


def latest_input_tokens(events):
    """Read the last committed model usage belonging to the active window."""
    current = window_fact(events)
    window = None if current is None else current["id"]
    for event in reversed(events):
        payload = event.payload
        if isinstance(payload, DomainFactCommitted) and payload.fact_type == WINDOW:
            return None
        if isinstance(payload, StepCommitted):
            metadata = payload.decision_metadata
            if metadata is None:
                continue
            usage = metadata[MODEL_USAGE]
            return usage["input_tokens"] if usage["window"] == window else None
    return None


class CompactContext:
    def __init__(self, session_id, events, projector, transport, *, inherited=None):
        self.session_id = session_id
        self.projector = projector
        self.transport = transport
        self.runtime = None
        self.seed = compact_seed(events)
        self.prefix = []
        self.window = None
        self.request = None
        self._history = None
        self._history_query = None
        self.inherited = inherited
        if self.is_reader:
            data = self.seed[1]
            self.request = load_document(
                projector.gateway, data["source"], data["inherited"]
            )
        self.refresh(events)

    @property
    def is_reader(self):
        return self.seed is not None

    def refresh(self, events):
        self.window = window_fact(events)
        self.prefix = []
        if self.window is not None:
            self.prefix = load_document(
                self.projector.gateway, self.session_id, self.window["context"]
            )["messages"]

    def read_attachment(self, attachment_id):
        source = (
            self.seed[1]["source"]
            if (
                self.is_reader
                and attachment_id
                in attachment_ids_in_messages(self.request["messages"])
            )
            else self.session_id
        )
        return self.projector.attachments_for(source).read(attachment_id)

    def schemas(self):
        if self.is_reader:
            return deepcopy(self.request["tools"])
        schema = deepcopy(FIND_HISTORY_SCHEMA)
        if self.inherited is not None:
            schema["function"]["parameters"]["properties"]["conversation"] = {
                "type": "string", "enum": ["current", "main"], "default": "current",
                "description": "current 回查本工作线；main 仅回查分出时及之前的主线，后续主线不可见。"}
        return [schema]

    def visible(self, events, state):
        # 按 sequence 硬切不会把一个回合切成两半：cutover 取自 snapshot 时的
        # journal_position，而 snapshot 在还有命令未终局时直接拒绝，所以截断点
        # 之前的每个 Step 连同它的全部命令事件都已落盘。
        self.refresh(events)
        cutoff = 0 if self.window is None else self.window["cutover"]
        allowed = {
            e.event_id
            for e in events
            if e.sequence > cutoff
            and not (
                isinstance(e.payload, DomainFactCommitted)
                and e.payload.fact_type in (WINDOW, CREATED)
            )
        }
        return StateProjector().project_visible(
            state.session_id,
            events,
            tuple(x for x in state.visible_event_ids if x in allowed),
        )

    def bindings(self):
        return {
            FIND_HISTORY: ToolBinding(self.find_history),
            READ_CONTENT: ToolBinding(self.read_content),
            SUBMIT: ToolBinding(self.submit, decision_on_outcome=False),
        }

    async def _read_source(self, upto, conversation="current"):
        if conversation == "main":
            source, events = self.inherited
            available = events[-1].sequence if events else 0
            upto = available if upto is None else upto
            if upto > available:
                raise HistoryPositionError(f"分出时主线历史截至 {available}，不能回查后续主线")
            selected = tuple(event for event in events if event.sequence <= upto)
            return source, history_bundle(self.projector, selected, source), upto
        if self.is_reader:
            data = self.seed[1]
            if upto is not None and upto != data["upto"]:
                raise HistoryPositionError(f"当前可读历史固定截至 {data['upto']}，请用 end_sequence 筛选更早范围")
            if self._history is None:
                bundle = load_document(
                    self.projector.gateway, data["source"], data["bundle"]
                )
                bundle["artifacts"] = sorted(
                    set(bundle["artifacts"]) | {data["inherited"], data["bundle"]}
                )
                self._history = data["source"], bundle, data["upto"]
            return self._history
        events = await self.runtime.snapshot(self.session_id)
        available = events[-1].sequence if events else 0
        upto = available if upto is None else upto
        if upto > available:
            raise HistoryPositionError(f"当前可回查的历史截至消息序号 {available}，请提供不超过该值的 upto")
        if self._history is not None and self._history[2] == upto:
            return self._history
        # 截取执行事实后再投影，不能让截止位置之后的 Outcome 改写旧 Step 的表示。
        selected = tuple(event for event in events if event.sequence <= upto)
        self._history = self.session_id, history_bundle(self.projector, selected, self.session_id), upto
        return self._history

    async def prepare_reader(self, events, state):
        own = _translate_visible_events(
            events,
            state,
            "",
            self.projector.attachments_for(self.session_id),
        )[1:]
        messages = deepcopy(self.request["messages"])
        messages.append({
            "role": "user",
            "content": PURPOSE + f"\n当前可检索的历史截至消息序号 {self.seed[1]['upto']}。",
        })
        messages.extend(item.message for item in own)
        return PreparedModelContext(
            messages=messages,
            protection_start_index=0,
            size_externalized_command_ids=(),
            age_dehydrated_command_ids=(),
            source_sequences=tuple([0] * len(messages)),
        )

    async def find_history(self, context, arguments):
        offset, limit = arguments.get("offset", 0), arguments.get("limit", 10)
        upto = arguments.get("upto")
        start_sequence = arguments.get("start_sequence", 1)
        end_sequence = arguments.get("end_sequence")
        query = arguments.get("query", "")
        conversation = arguments.get("conversation", "current")
        if (
            set(arguments) - {"offset", "limit", "upto", "start_sequence", "end_sequence", "query", "start_time", "end_time", "conversation"}
            or conversation not in ("current", "main")
            or (conversation == "main" and self.inherited is None)
            or type(offset) is not int or offset < 0
            or type(limit) is not int or not 1 <= limit <= MAX_HISTORY_RECORDS
            or ("upto" in arguments and (type(upto) is not int or upto < 0))
            or type(start_sequence) is not int or start_sequence < 1
            or ("end_sequence" in arguments and (type(end_sequence) is not int or end_sequence < start_sequence))
            or type(query) is not str
        ):
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": (
                "参数无效：只接受 query、offset、limit、upto、start_sequence、end_sequence、start_time、end_time；"
                "offset ≥ 0，limit 为 1–50，upto ≥ 0，start_sequence ≥ 1，end_sequence ≥ start_sequence。"
            )}
        try:
            start_time = _history_time(arguments["start_time"]) if "start_time" in arguments else None
            end_time = _history_time(arguments["end_time"]) if "end_time" in arguments else None
        except ValueError:
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": "start_time/end_time 必须是带时区的 ISO8601 时间，例如 2026-10-01T00:00:00+08:00。"}
        if start_time is not None and end_time is not None and start_time >= end_time:
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": "end_time 必须晚于 start_time；开始时间包含，结束时间不包含。"}
        if offset > 0 and upto is None:
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": "续查必须提供第一页返回的 upto"}
        try:
            _source, bundle, upto = await self._read_source(upto, conversation)
        except HistoryPositionError as error:
            return {"ok": False, "code": "HISTORY_POSITION_OUT_OF_RANGE", "error": str(error)}
        end_sequence = upto if end_sequence is None else end_sequence
        if end_sequence > upto:
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": "end_sequence 不能超过 upto"}
        key = conversation, upto, start_sequence, end_sequence, query, start_time, end_time
        if self._history_query is None or self._history_query[0] != key:
            records = []
            for sequence in sorted(bundle["raw"], key=int):
                if start_sequence <= int(sequence) <= end_sequence:
                    occurred_at = bundle["timestamps"][sequence]
                    if start_time is not None or end_time is not None:
                        moment = datetime.fromisoformat(occurred_at)
                        if start_time is not None and moment < start_time:
                            continue
                        if end_time is not None and moment >= end_time:
                            continue
                    record = _history_record(int(sequence), bundle["raw"][sequence], query, occurred_at)
                    if record is not None:
                        records.append(record)
            self._history_query = key, records
        records = self._history_query[1]
        if offset > len(records):
            return {"ok": False, "code": "OFFSET_OUT_OF_RANGE", "error": f"offset 超过匹配总数 {len(records)}"}
        end = min(len(records), offset + limit)
        page = [dict(record) for record in records[offset:end]]
        store = self.projector.gateway.for_session(self.session_id)
        for record in page:
            record["reference"] = store.save(json.dumps(
                bundle["raw"][str(record["sequence"])], ensure_ascii=False,
            )).artifact_id
        return {
            "ok": True, "code": "HISTORY_FOUND",
            "data": {
                "conversation": conversation, "upto": upto, "start_sequence": start_sequence, "end_sequence": end_sequence,
                "start_time": arguments.get("start_time"), "end_time": arguments.get("end_time"),
                "records": page, "offset": offset,
                "next_offset": end if end < len(records) else None,
                "total_records": len(records),
            },
            "hint": "线索不足时用 read_content 读取 reference；继续检索沿用 upto、next_offset 和筛选条件。",
        }

    async def read_content(self, context, arguments):
        source = self.session_id
        if self.inherited is not None and is_valid_artifact_id(arguments.get("reference")):
            try:
                self.projector.gateway.for_session(source).read(arguments["reference"], 0, 1)
            except ArtifactNotFoundError:
                parent, bundle, _ = await self._read_source(None, "main")
                if arguments["reference"] in bundle["artifacts"]:
                    return read_content_result(self.projector.gateway.for_session(parent), arguments)
        if self.is_reader:
            reference = arguments.get("reference")
            if not is_valid_artifact_id(reference):
                return read_content_result(self.projector.gateway.for_session(source), arguments)
            try:
                self.projector.gateway.for_session(source).read(reference, 0, 1)
            except ArtifactNotFoundError:
                pass
            else:
                return read_content_result(self.projector.gateway.for_session(source), arguments)
            source, bundle, _ = await self._read_source(None)
            if reference not in bundle["artifacts"]:
                return {"ok": False, "code": "CONTENT_NOT_FOUND", "error": "该引用不在当前可读内容中。"}
        return read_content_result(self.projector.gateway.for_session(source), arguments)

    async def submit(self, context, arguments):
        if not self.is_reader or set(arguments) != {"handoff"}:
            raise ValueError("invalid internal handoff submission")
        text = arguments["handoff"]
        if type(text) is not str or not text.strip():
            raise InvalidLLMResponse("invalid_handoff", "handoff must be nonempty")
        await self.transport("compact_complete", self.session_id, {"handoff": text})
        return {"ok": True, "code": "HANDOFF_SUBMITTED", "data": {"submitted": True}}


def frozen_bundle(projector, events, session_id, context, prepared=None):
    whole = StateProjector().project_visible(session_id, events)
    visible = context.visible(events, whole)
    if prepared is None:
        prepared = projector.prepare(
            events, visible, session_id, "", prefix=context.prefix
        )
    records = [
        {"source": session_id, "sequence": seq, "message": message}
        for seq, message in zip(prepared.source_sequences[1:], prepared.messages[1:], strict=True)
    ]
    bundle = history_bundle(projector, events, session_id)
    artifacts = set(bundle["artifacts"])
    for record in records:
        message = record["message"]
        if message["role"] == "tool":
            artifacts.update(content_references(json.loads(message["content"])))
    controls = [state.for_model() for state in project_control(events).states
                if state.phase in {"proposed", "approved", "execution_started"}]
    return {"records": records, **bundle, "artifacts": sorted(artifacts),
            "memories": memory_observations(events), "controls": controls,
            "proactive": latest_observation(events)}


def content_references(value):
    references = set()
    def collect(value):
        if isinstance(value, dict):
            for key, child in value.items():
                if key in {"artifact_id", "reference"} and is_valid_artifact_id(child):
                    references.add(child)
                else:
                    collect(child)
        elif isinstance(value, (list, tuple)):
            for child in value:
                collect(child)
    collect(value)
    return references


def history_bundle(projector, events, session_id):
    """Original model messages and referenced artifacts at one Journal position."""
    whole = StateProjector().project_visible(session_id, events)
    raw = {}
    for item in _translate_visible_events(
        events, whole, "", projector.attachments_for(session_id)
    ):
        if item.sequence:
            raw.setdefault(str(item.sequence), []).append(item.message)
    artifacts = set()


    for values in raw.values():
        for message in values:
            if message["role"] == "tool":
                artifacts.update(content_references(json.loads(message["content"])))
    for event in events:
        payload = event.payload
        if isinstance(payload, DomainFactCommitted):
            if payload.fact_type == CREATED:
                artifacts.update((payload.data["artifact"], payload.data["request"]))
            elif payload.fact_type == WINDOW:
                artifacts.update((payload.data["context"], payload.data["bundle"]))
    timestamps = {
        str(event.sequence): event.occurred_at.isoformat()
        for event in events if str(event.sequence) in raw
    }
    return {"raw": raw, "timestamps": timestamps, "artifacts": sorted(artifacts)}


def window_preamble(summary, upto, catalog, identity, memories, controls, proactive=None):
    """A new window restates what earlier facts established before the handoff text."""
    before = []
    if identity is not None:
        before.append({"role": "user", "content": json.dumps(
            {"fact": "bot.identity", "data": identity}, ensure_ascii=False)})
    before.append({
        "role": "user",
        "content": HANDOFF_PREFIX + f"这份交接覆盖的历史截至消息序号 {upto}。\n" + summary,
    })
    if catalog is not None:
        before.append({
            "role": "user",
            "content": "<capability_catalog>\n"
            + json.dumps({"fact": "assistant.catalog", "data": catalog_for_model(catalog)},
                         ensure_ascii=False)
            + "\n</capability_catalog>",
        })
    before.extend(memory_message(kind, data) for kind, data in memories.items())
    if proactive is not None:
        before.append(records_message(proactive))
    if controls:
        before.append({"role": "user", "content": json.dumps(
            {"fact": "assistant.control.outstanding", "data": controls}, ensure_ascii=False)})
    return before


def projected_tail(records, p, q):
    return [r["message"] for r in records if p < r["sequence"] <= q]


class CompactBoundary:
    def __init__(self, runtime, decision, context, config, transport, *, model_selection_source=None):
        self.runtime, self.decision, self.context = runtime, decision, context
        self.config, self.transport = config, transport
        self.scheduler = None
        self.model_selection_source = model_selection_source

    async def snapshot(self):
        sid = self.context.session_id
        events = await self.runtime.snapshot(sid)
        state = self.runtime.projector.project(sid, events).state
        if state.waiting_command_ids:
            return {"safe": False}
        visible = self.context.visible(
            events, StateProjector().project_visible(sid, events)
        )
        prompt = self.decision.prompt_for(state)
        tools = self.decision.schemas_for(state, events)
        prepared = self.context.projector.prepare(
            events,
            visible,
            sid,
            prompt,
            prefix=self.context.prefix,
        )
        bundle = frozen_bundle(
            self.context.projector, events, sid, self.context, prepared
        )
        catalog = next(
            (
                thaw_value(e.payload.data)
                for e in reversed(events)
                if isinstance(e.payload, DomainFactCommitted)
                and e.payload.fact_type == "assistant.catalog"
            ),
            None,
        )
        return {
            "safe": True,
            "position": state.journal_position,
            "window": None
            if self.context.window is None
            else self.context.window["id"],
            "bundle": save_document(self.context.projector.gateway, sid, bundle),
            "inherited": save_document(
                self.context.projector.gateway,
                sid,
                {
                    "model": self.config.model_name,
                    "reasoning_effort": self.config.reasoning_effort,
                    "messages": prepared.messages,
                    "tools": tools,
                },
            ),
            "catalog": catalog,
            "identity": await self._identity(events),
        }

    async def _identity(self, events):
        identity = identity_for_model(events)
        if identity is None and self.context.inherited is not None:
            return next((thaw_value(e.payload.data) for e in reversed(events)
                         if isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == "subtask.bot_context"), None)
        if identity is not None and self.transport is not None:
            listed = await self.transport("list_routines", self.context.session_id, {})
            identity["routines"] = listed["data"]["routines"]
            identity["notice"] += "routines 列出了你当前的常设例行任务。"
            subscriptions = await self.transport("list_subscriptions", self.context.session_id, {})
            identity["subscriptions"] = subscriptions["data"]["subscriptions"]
            identity["notice"] += "subscriptions 列出了本 Bot 当前的外部事件订阅及暂停状态。"
        return identity

    async def publish(self, arguments):
        sid = self.context.session_id
        events = await self.runtime.snapshot(sid)
        current = window_fact(events)
        data = arguments["window"]
        if current is not None and current["id"] == data["id"]:
            if current != data:
                raise ValueError("conflicting context window publication")
            return True
        if project_parent(events) is not None and project_returned(events):
            return False
        if data["parent"] != (None if current is None else current["id"]):
            raise ValueError("stale handoff window")
        await self.runtime.receive_domain_fact(
            sid,
            CREATED,
            arguments["handoff"],
            source="compact",
            delivery_id=data["id"] + ":handoff",
        )
        await self.runtime.receive_domain_fact(
            sid, WINDOW, data, source="compact", delivery_id=data["id"] + ":window"
        )
        self.context.refresh(await self.runtime.snapshot(sid))
        return True

    async def before_advance(self):
        sid = self.context.session_id
        if self.context.is_reader:
            return True
        events = await self.runtime.snapshot(sid)
        parent = project_parent(events)
        if parent is not None and project_returned(events):
            return False
        state = self.runtime.projector.project(sid, events).state
        if state.waiting_command_ids:
            return True
        if self.model_selection_source is not None:
            profile = await self.model_selection_source(state.status is RuntimeStatus.RUNNABLE)
            if profile is not None:
                self.config = replace(self.config, model_name=profile["model"],
                                      compact_threshold_tokens=profile["compact_threshold_tokens"],
                                      reasoning_effort=profile.get("reasoning_effort"))
                self.decision.set_model(profile["model"], profile["compact_threshold_tokens"],
                                        profile.get("reasoning_effort"))
        used = latest_input_tokens(events)
        response = await self.transport(
            "compact_boundary",
            sid,
            {"pressure": used is not None and used >= self.config.compact_threshold_tokens},
        )
        if response == "wait":
            return False
        if response != "continue":
            raise ValueError("invalid compact boundary response")
        return True
