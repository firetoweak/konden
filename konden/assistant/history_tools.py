"""On-demand reads of the same exchanges and observable actions as the main session."""
from bisect import bisect_left, bisect_right
import json

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, ValidationError

from konden.assistant.attention import ConversationProjection, conversation_id
from konden.assistant.builtin_tools import current_command_id
from konden.assistant.clarification import ANSWER_SOURCE
from konden.assistant.commands import COMMAND_FINISHED
from konden.assistant.context.projection import (
    outcome_text,
    shown_arguments,
    visible_fact,
)
from konden.assistant.delivery import command_cutoff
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
    conversation_id: str | None = Field(default=None, pattern=r"^C[1-9][0-9]*$", description="省略时查最近一次用户发言所在对话。查其他对话可填检索结果中的对话 ID。")


class Search(Page):
    query: str = Field(min_length=1, pattern=r"\S")


class Trace(Page):
    message: PositiveInt


def _page(keys, q, render):
    size = q.limit
    if q.after:
        start = bisect_right(keys, q.after)
    elif q.before:
        end = bisect_left(keys, q.before)
        start = max(0, end - size)
        size = end - start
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
    item = {"message": number, "conversation_id": conversation_id(h.messages[row["topic"]]["sequence"]),
            "role": "user" if row["user"] else "assistant",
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
    current = isinstance(q, Conversation) and q.conversation_id is None
    if current:
        events = events[:command_cutoff(events, current_command_id())]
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
        if current:
            topic = next((r["topic"] for r in reversed(h.rows.values()) if r["user"]), None)
            keys = h.by_topic.get(topic)
        else:
            keys = next((rows for topic, rows in h.by_topic.items()
                         if conversation_id(h.messages[topic]["sequence"]) == q.conversation_id), None)
        if keys is None:
            return _invalid("找不到该对话，请使用 search_history 返回的对话 ID。")
        data = _page(keys, q, render)
        # Keep the source separate from this conversation, even on a short first page.
        if data["items"] and "before" not in data and (parent := h.rows[keys[0]]["parent"]):
            data["origin"] = render(h.messages[parent]["sequence"])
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
        tool("read_conversation", "默认查最近一次用户发言所在对话的交流。最早一页若有来源消息，另列为 origin，可用其对话 ID 和消息编号 before 查更早背景。message 为消息编号，用户发言编号可用于 reply_to。", Conversation),
        tool("search_history", "用非空关键词跨全部对话查正文和提问答复，不区分大小写。", Search),
        tool("read_trace", "按用户发言或助手回复编号查关联请求、工具调用与结果、后台完成、分身来信及回复。按请求归集，关联不代表成功，空结果表示尚无记录。省略历史查询和休息。", Trace),
    )
