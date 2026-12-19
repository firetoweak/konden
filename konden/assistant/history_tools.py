"""On-demand reads of the same exchanges and observable actions as the main session."""
from bisect import bisect_left, bisect_right
import json

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, ValidationError

from konden.assistant.attention import ConversationProjection
from konden.assistant.clarification import ANSWER_SOURCE
from konden.assistant.commands import COMMAND_FINISHED
from konden.assistant.context.projection import (
    outcome_text,
    shown_arguments,
    visible_fact,
)
from konden.assistant.conversation import conversation_sequences
from konden.assistant.external_execution import SOURCE as EXTERNAL
from konden.assistant.file_attachments import is_file_attachment_id
from konden.assistant.session_tools import MAIN_SESSION_ID
from konden.assistant.toolsets import LoadedTool
from konden.runtime import DomainFactCommitted, UserMessageReceived
from konden.runtime.model import InvokeTool
from konden.tools.spec import PydanticParameters

TOOLSET = "builtin:history"


class Page(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    before: PositiveInt | None = None
    after: PositiveInt | None = None
    limit: int = Field(default=10, ge=1, le=30)


class Conversation(Page):
    bookmark: PositiveInt | None = Field(default=None, description="对话起点编号，或作为新书签打开的消息编号。")
    message: PositiveInt | None = Field(default=None, description="定位到这条消息附近，省略 bookmark 时读取它原属的对话。")


class Search(Page):
    query: str = Field(min_length=1, pattern=r"\S")


class Trace(Page):
    message: PositiveInt


def _page(keys, q, render, around=None):
    size = q.limit
    if q.after:
        start = bisect_right(keys, q.after)
    elif q.before:
        end = bisect_left(keys, q.before)
        start = max(0, end - size)
        size = end - start
    elif around:
        start = max(0, min(bisect_left(keys, around) - size // 2, len(keys) - size))
    else:
        start = max(0, len(keys) - size)
    selected = keys[start:start + size]
    data = {"items": [render(k) for k in selected]}
    if selected and start:
        data["before"] = selected[0]
    if selected and start + size < len(keys):
        data["after"] = selected[-1]
    return data


def _message(h, events, attachments, number):
    row = h.rows[number]
    item = {"message": number, "bookmark": h.messages[row["topic"]]["sequence"],
            "saved": row["id"] in h.marks, "role": "user" if row["user"] else "assistant",
            "at": row["at"], "text": row["text"]}
    if card := row.get("question"):
        item["answer"] = card.get("answer")
    if row["attachments"]:
        item["attachments"] = row["attachments"]
    if row["user"] and (refs := events[number - 1].artifact_refs):
        item["attachments"] = [
            {"id": ref, "type": "file", "name": attachments.files.describe(ref).name}
            if is_file_attachment_id(ref) else {"id": ref, "type": "image"} for ref in refs
        ]
    return item


def _trace(h, events, state, q, render):
    owner = h.owners[h.rows[q.message]["id"]]
    if not owner:
        return {"request": None, "items": []}

    # Group parallel calls and pair each with its own outcome, including late results.
    calls = {}
    for step in state.steps:
        for command in step.commands:
            effect = command.command.effect
            if h.commands[command.command.command_id] != owner or not isinstance(effect, InvokeTool):
                continue
            if effect.name not in ("read_conversation", "search_history", "read_trace", "find_history", "rest"):
                calls.setdefault(step.sequence, []).append(command)
    keys = list(calls)
    for e in events:
        if h.owners.get(e.event_id) != owner or not isinstance(e.payload, DomainFactCommitted):
            continue
        fact = e.payload.fact_type
        if (e.sequence in h.rows or fact in ("session.message", "session.failure", COMMAND_FINISHED)
                or fact.startswith(EXTERNAL + ".")):
            keys.append(e.sequence)

    def activity(n):
        event = events[n - 1]
        item = {"at": event.occurred_at.isoformat()}
        if n in calls:
            item["calls"] = [
                {"tool": c.command.effect.name, "arguments": shown_arguments(c.command.effect),
                 "result": json.loads(outcome_text(c.outcome)) if c.outcome else None}
                for c in calls[n]
            ]
        elif n in h.rows:
            item["reply"] = render(n)
        else:
            item.update(event=event.payload.fact_type, data=visible_fact(event.payload, {}, {}))
        return item

    return {"request": render(h.messages[owner]["sequence"]), **_page(sorted(keys), q, activity)}


def _invalid(reason):
    return {"ok": False, "code": "INVALID_ARGUMENT", "error": reason}


async def _query(store, attachments, q):
    events = await store.journal(MAIN_SESSION_ID).snapshot(MAIN_SESSION_ID)
    projection = ConversationProjection()
    projection.update(events, {})
    h = projection.history
    for sender in {sender for sender, _ in h.forwarded if sender != MAIN_SESSION_ID}:
        for e in await store.journal(sender).snapshot(sender):
            if (isinstance(e.payload, UserMessageReceived) and e.delivery
                    and e.delivery.source == ANSWER_SOURCE
                    and (n := h.forwarded.get((sender, e.delivery.delivery_id)))):
                h.rows[n]["question"]["answer"] = e.payload.content

    def render(n):
        return _message(h, events, attachments, n)

    if isinstance(q, Search):
        needle = q.query.casefold()
        keys = [n for n, r in h.rows.items() if needle in r["text"].casefold()
                or needle in r.get("question", {}).get("answer", "").casefold()]
        data = _page(keys, q, render)
    elif isinstance(q, Trace):
        if q.message not in h.rows:
            return _invalid("找不到这条消息，请先用 search_history 查消息编号。")
        data = _trace(h, events, store.project(MAIN_SESSION_ID, events), q, render)
    else:
        if (q.bookmark or q.message) not in h.rows:
            return _invalid("请提供有效的对话起点 bookmark 或消息编号 message。")
        topic = h.rows[q.bookmark]["id"] if q.bookmark else h.rows[q.message]["topic"]
        keys = conversation_sequences(h, topic)
        if q.message and q.message not in keys:
            return _invalid("该消息不在指定对话中。")
        data = {"bookmark": h.messages[topic]["sequence"], **_page(keys, q, render, q.message)}
    return {"ok": True, "code": "HISTORY_READ", "data": data}



def tools(store, attachments):
    def tool(name, description, model):
        async def execute(arguments):
            try:
                q = model.model_validate(dict(arguments))
            except ValidationError as error:
                return _invalid(str(error))
            if q.before and q.after:
                return _invalid("before 和 after 只能选一个。")
            return await _query(store, attachments, q)

        return LoadedTool(name, description + " 按时间顺序返回，默认最近 10 条。续页保留条件并传返回的 before 向前或 after 向后翻。建议仅查必要范围。",
                          PydanticParameters(model).schema(), execute)

    return (
        tool("read_conversation", "按 bookmark 或 message 查对话原文。包含起点上文和本对话后续。message 为消息编号，用户发言编号可用于 reply_to。", Conversation),
        tool("search_history", "用非空关键词跨全部对话查正文和提问答复，不区分大小写，含已取消书签的消息。", Search),
        tool("read_trace", "按用户发言或助手回复编号查关联请求、工具调用与结果、后台完成、分身来信及回复。按请求归集，关联不代表成功，空结果表示尚无记录。省略历史查询和休息。", Trace),
    )
