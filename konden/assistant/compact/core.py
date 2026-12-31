"""Assistant-owned background handoff and context-window projection."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import json

from konden.assistant.artifacts import (
    ArtifactNotFoundError,
    is_valid_artifact_id,
)
from konden.assistant.attachments import is_image_attachment_id, is_valid_attachment_id
from konden.assistant.content import (
    READ_CONTENT,
    READ_CONTENT_SCHEMA,
    read_content_result,
)
from konden.assistant.context.memory import (
    PERSONAL_MEMORY,
    SOUL,
    memory_message,
    memory_observations,
    soul_message,
)
from konden.assistant.context.projection import (
    HANDOFF_SUMMARY_TAG,
    PreparedModelContext,
    catalog_for_model,
    parse_tool_payload,
    system_event_content,
    wrap_xml,
)
from konden.assistant.context.tool_view import restore_messages
from konden.assistant.control import project_control
from konden.assistant.experience import is_dream
from konden.assistant.memory import token_count
from konden.assistant.session_tools import DELEGATION_FACT
from konden.assistant.workspaces import SESSION_DIRECTORY_FACT, SESSION_WORKSPACE_FACT
from konden.llm.api import InvalidLLMResponse
from konden.runtime import (
    CommandOutcomeReceived,
    DomainFactCommitted,
    StepCommitted,
    ToolBinding,
)
from konden.runtime.json_values import thaw_value
from konden.runtime.state import StateProjector, last_stop

TASK = "compact.task"
CREATED = "compact.handoff_created"
WINDOW = "compact.window_rolled_over"
MODEL_USAGE = "model_usage"
FIND_HISTORY = "find_history"
SUBMIT = "_accept_handoff"
HISTORY_PREVIEW_CHARS = 400
MAX_HISTORY_RECORDS = 50
IMAGE_TOKEN_ESTIMATE = 1200
REALTIME_VISUAL_COMPACT_COUNT = 24
REALTIME_STOP_COMPACT_MIN_IMAGES = 6
MAX_RETAINED_HANDOFF_IMAGES = 4
PURPOSE = """现在只为接手者整理此前的工作。前面的请求、工具调用和结果都是历史材料。不要继续执行业务或联系用户。已有信息不足时，只用 find_history 定位原消息、read_content 读取已经给出的引用。

按事项写一份可以据此接续的简短交接。保留仍有效的要求、纠正、偏好、授权与叫停范围，说明做过什么、依据和结果、未决事项及下一步。保留关键文件路径、执行环境、命令、验收结果和可核对的消息序号。问题卡保留 question_id 和已有的 reply_to，往来要写明谁在等谁、对方地址及待确认内容。若历史包含实时协作网页操作和截图，压缩为已完成的页面操作、当前停留位置与未完事项，无需逐帧复述过程画面。不要抄录整段代码、凭据或工具清单。

区分计划、尝试与已核实的结果。没有结果或只有部分输出时，写明继续前须核对什么，不能推定操作未生效。旧摘要只供定位，以后来确认的事实为准。没有待办时如实写明。
最后只输出一个 <summary>...</summary> 文字块。"""
HANDOFF_PREFIX = (
    "以下是较早对话的交接摘要，仅供接续工作。后续消息可修正它，重叠的已完成操作无需重复。"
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
    def __init__(self, session_id, events, projector, transport):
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
        if self.is_reader:
            data = self.seed[1]
            self.request = load_document(
                projector.gateway, data["source"], data["inherited"]
            )
            restore_messages(self.request["messages"])
        self.refresh(events)

    @property
    def is_reader(self):
        return self.seed is not None

    def refresh(self, events):
        self.window = window_fact(events)
        self.prefix = []
        self.tail_sequences = ()
        if self.window is not None:
            document = load_document(self.projector.gateway, self.session_id, self.window["context"])
            self.prefix = restore_messages(document["messages"])
            self.tail_sequences = document.get("tail_sequences", ())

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
            return deepcopy([FIND_HISTORY_SCHEMA, READ_CONTENT_SCHEMA])
        return [deepcopy(FIND_HISTORY_SCHEMA)]

    def visible(self, events, state):
        # 按 sequence 硬切不会把一个回合切成两半：cutover 取自 snapshot 时的
        # journal_position，而 snapshot 在还有命令未终局时直接拒绝，所以截断点
        # 之前的每个 Step 连同它的全部命令事件都已落盘。
        self.refresh(events)
        cutoff = 0 if self.window is None else self.window["cutover"]
        if not cutoff and not any(
            isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type in (WINDOW, CREATED)
            for e in events
        ):
            return state
        stopped_at = last_stop(events)
        allowed = {
            e.event_id
            for e in events
            if (e.sequence > cutoff or e.sequence == stopped_at)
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
        if self.is_reader:
            data = self.seed[1]
            if upto is not None and upto != data["upto"]:
                raise HistoryPositionError(f"当前可读历史固定截至 {data['upto']}，请用 end_sequence 筛选更早范围")
            if self._history is None:
                bundle = load_document(
                    self.projector.gateway, data["source"], data["bundle"]
                )
                for messages in bundle["raw"].values():
                    restore_messages(messages)
                # Reader lookups belong to the source so the recipient can use
                # their references. Recover only this reader's own issued links.
                bundle["artifacts"] = set(bundle["artifacts"]) | {data["inherited"], data["bundle"]}
                for event in await self.runtime.snapshot(self.session_id):
                    if isinstance(event.payload, CommandOutcomeReceived):
                        result = event.payload.outcome.value
                        if result["code"] == "HISTORY_FOUND":
                            bundle["artifacts"].update(r["reference"] for r in result["data"]["records"])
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
        own = self.projector.translate(events, state, self.session_id)[1:]
        messages = deepcopy(self.request["messages"])
        purpose = PURPOSE + f"\n当前可检索的历史截至消息序号 {self.seed[1]['upto']}。"
        if is_dream(self.seed[1]["source"]):
            purpose += "接手者只能按会话和消息序号回查，保留来源与序号，不要转交临时引用。"
        messages.append({"role": "user", "content": wrap_xml("self_handoff", purpose)})
        messages.extend(item.message for item in own)
        return PreparedModelContext(
            messages=messages,
            size_externalized_command_ids=(),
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
            or conversation != "current"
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
            source, bundle, upto = await self._read_source(upto, conversation)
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
        store = self.projector.gateway.for_session(source)
        for record in page:
            record["reference"] = store.save(json.dumps(
                bundle["raw"][str(record["sequence"])], ensure_ascii=False,
            )).artifact_id
            if self.is_reader:
                bundle["artifacts"].add(record["reference"])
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
    # Only the retained suffix of an earlier window has original event identities.
    start = len(context.prefix) - len(context.tail_sequences)
    for i, sequence in enumerate(context.tail_sequences, start):
        records[i]["sequence"] = sequence
    bundle = history_bundle(projector, events, session_id)
    artifacts = set(bundle["artifacts"])
    for record in records:
        if sequence := record["sequence"]:
            payload = events[sequence - 1].payload
            if isinstance(payload, DomainFactCommitted):
                record["fact"] = payload.fact_type
        message = record["message"]
        if message["role"] == "tool":
            artifacts.update(content_references(json.loads(message["content"])))
    controls = [state.for_model() for state in project_control(events).states
                if state.phase in {"proposed", "approved", "execution_started"}]
    return {"records": records, **bundle, "artifacts": sorted(artifacts),
            "memories": memory_observations(events), "controls": controls}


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
    artifacts = set()
    for item in projector.translate(events, whole, session_id):
        if item.sequence:
            raw.setdefault(str(item.sequence), []).append(item.message)
        if item.event_reference is not None:
            artifacts.add(item.event_reference)
        if item.kind in {"tool", "late_result"}:
            artifacts.update(content_references(parse_tool_payload(item.message["content"])))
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


def window_preamble(summary, upto, catalog, assignment, memories, controls, *, tail=(), source="main"):
    """Restate observations only when the original is outside the retained suffix."""
    retained = {r["fact"] for r in tail if r["sequence"] <= upto and "fact" in r}
    before = []
    if assignment is not None and DELEGATION_FACT not in retained:
        before.append({"role": "user", "content": system_event_content(DELEGATION_FACT, assignment)})
    lookup = (
        '用 read_experience 按来源会话和序号核实自己的经历，本次会话地址是 self。'
        if is_dream(source) else "用 find_history 按消息序号核实原文，已有引用可用 read_content 读取。"
    )
    before.append({
        "role": "user",
        "content": wrap_xml(
            HANDOFF_SUMMARY_TAG,
            HANDOFF_PREFIX + lookup + f"这份交接覆盖的历史截至消息序号 {upto}。\n" + summary,
        ),
    })
    if catalog is not None and "assistant.catalog" not in retained:
        before.append({
            "role": "user",
            "content": wrap_xml(
                "capability_catalog",
                json.dumps({"fact": "assistant.catalog", "data": catalog_for_model(catalog)},
                           ensure_ascii=False),
            ),
        })
    if SOUL in memories and SOUL not in retained:
        before.append(soul_message(memories[SOUL]))
    if source in ("main", "self") and PERSONAL_MEMORY in memories and PERSONAL_MEMORY not in retained:
        before.append(memory_message(memories[PERSONAL_MEMORY]))
    if controls:
        before.append({
            "role": "user",
            "content": system_event_content("assistant.control.outstanding", controls),
        })
    return before


def message_image_count(message):
    content = message.get("content")
    if type(content) is not list:
        return 0
    return sum(1 for part in content if type(part) is dict and part.get("type") == "image")


def realtime_pressure(events):
    """Trigger background compaction when the active window accumulates heavy realtime frames or stops."""
    image_observations = 0
    last_kind = None
    for event in reversed(events):
        payload = event.payload
        if not isinstance(payload, DomainFactCommitted):
            continue
        if payload.fact_type == WINDOW:
            break
        if payload.fact_type == "workspace.observation":
            kind = payload.data.get("kind")
            if last_kind is None:
                last_kind = kind
            if any(is_image_attachment_id(ref) for ref in event.artifact_refs):
                image_observations += 1
    return (
        image_observations >= REALTIME_VISUAL_COMPACT_COUNT
        or (last_kind == "stop" and image_observations >= REALTIME_STOP_COMPACT_MIN_IMAGES)
    )


def projected_tail(records, p, q, target):
    """Keep a continuous suffix at Q, including everything not covered by P."""
    rows = [r for r in records if 0 < r["sequence"] <= q]
    # Projection order can differ from event order. Never sort it or trim past
    # the first mandatory message, even if a lower sequence follows it.
    required = next((i for i, r in enumerate(rows) if r["sequence"] > p), len(rows))
    start = len(rows)
    retained_covered_images = 0
    while start and target > 0:
        end = start
        sequence = rows[end - 1]["sequence"]
        event_images = 0
        # One event owns the timestamp and input, or the whole parallel tool batch.
        while start and rows[start - 1]["sequence"] == sequence:
            start -= 1
            message = rows[start]["message"]
            images = message_image_count(message)
            event_images += images
            target -= token_count(json.dumps(message, ensure_ascii=False, separators=(",", ":")))
            target -= images * IMAGE_TOKEN_ESTIMATE
            if target < 0:
                return rows[min(end, required):]
        if sequence <= p and event_images:
            if retained_covered_images + event_images > MAX_RETAINED_HANDOFF_IMAGES:
                return rows[min(end, required):]
            retained_covered_images += event_images
    return rows[min(start, required):]


class CompactBoundary:
    def __init__(self, runtime, decision, context, current_config, transport):
        self.runtime, self.decision, self.context = runtime, decision, context
        self.current_config, self.transport = current_config, transport
        self.scheduler = None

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
        config = self.current_config()
        return {
            "safe": True,
            "position": state.journal_position,
            "tail_target": config.compact_threshold_tokens // 10,
            "window": None
            if self.context.window is None
            else self.context.window["id"],
            "bundle": save_document(self.context.projector.gateway, sid, bundle),
            "inherited": save_document(
                self.context.projector.gateway,
                sid,
                {
                    "messages": prepared.messages,
                    "model_settings": {
                        "model_name": config.model_name,
                        "reasoning_effort": config.reasoning_effort,
                        "compact_threshold_tokens": config.compact_threshold_tokens,
                    },
                },
            ),
            "catalog": catalog,
            "assignment": next((thaw_value(e.payload.data) for e in events
                                if isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == DELEGATION_FACT), None),
        }

    async def publish(self, arguments):
        sid = self.context.session_id
        events = await self.runtime.snapshot(sid)
        current = window_fact(events)
        data = arguments["window"]
        if current is not None and current["id"] == data["id"]:
            if current != data:
                raise ValueError("conflicting context window publication")
            return True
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
        state = self.runtime.projector.project(sid, events).state
        if state.waiting_command_ids:
            return True
        used = latest_input_tokens(events)
        threshold = self.current_config().compact_threshold_tokens
        response = await self.transport(
            "compact_boundary",
            sid,
            {"pressure": used is not None and (used >= threshold or realtime_pressure(events))},
        )
        if response == "wait":
            return False
        if response != "continue":
            raise ValueError("invalid compact boundary response")
        return True
