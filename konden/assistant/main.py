"""One durable foreground Session per data root, independent of conversation views."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, aclosing, asynccontextmanager
from pathlib import Path

from konden.assistant.attachments import is_valid_attachment_id
from konden.assistant.attention import BOOKMARK, ConversationProjection
from konden.assistant.bookmark_titles import generate_titles
from konden.assistant.control import (
    pending_approval_views,
    project_control_message,
)
from konden.assistant.conversation import Page, read_page
from konden.assistant.delivery import DeliverySink
from konden.assistant.file_attachments import is_file_attachment_id
from konden.assistant.host.data_root import hold_data_root
from konden.assistant.host.dreams import DreamSettings
from konden.assistant.host.session_host import SessionHost
from konden.assistant.host.settings import SessionSettings
from konden.assistant.inputs import InputConflict
from konden.assistant.session_tools import MAIN_SESSION_ID
from konden.assistant.sessions import SessionView, session_view
from konden.config import AssistantConfig
from konden.paths import KondenHome
from konden.runtime import (
    DeliveryConflictError,
    DomainFactCommitted,
)

FIRST_VISIT = "first_visit"


class MainSession:
    """One foreground address. Polling its history never creates an execution process."""

    def __init__(self, host: SessionHost):
        self._host = host
        self.models = host.models
        self.dreams = DreamSettings(host)
        self.settings = SessionSettings(host)
        self.interactions = host.interactions
        self.attachments = host.attachments.for_session(MAIN_SESSION_ID)
        self._file_names = {}
        self._conversation = ConversationProjection()
        self._cursors = {}
        self._input_lock = asyncio.Lock()
        self._external = host.external

    async def conversation(self, *, space: str | None = None, after: int | None = None, page: Page | None = None):
        page = page or Page()
        host = self._host
        host.workers.require_open(MAIN_SESSION_ID)
        events = await host.store.journal(MAIN_SESSION_ID).snapshot(MAIN_SESSION_ID)
        worker = host.workers.live.get(MAIN_SESSION_ID)
        failure = host.failures.get(MAIN_SESSION_ID)
        interactions = await self.interactions.view(events)
        # Child answers change a forwarded card without appending another main input.
        answers = self.interactions.child_answers
        approvals = await self._external.approvals()
        status = {
            "space": events[0].event_id, "revision": len(events) + len(answers),
            "busy": worker is not None and worker.busy, "failure": failure,
            "approvals": approvals,
            "inbox": [item.for_web() for item in host.inbox.list_pending(MAIN_SESSION_ID)],
            **interactions,
        }
        if space == status["space"] and after == status["revision"]:
            return status
        if space and space != status["space"]:
            page = Page()
        self._conversation.update(events, answers)
        previous = self._cursors.get(after) if space == status["space"] else None
        if previous is not None:
            length, count = previous
            # Child answers accumulate in observation order for this host's lifetime.
            previous = length, tuple(answers)[count:] if count != len(answers) else ()
        # A disconnected client beyond this cache (or a restart) gets one fresh page.
        self._cursors[status["revision"]] = len(events), len(answers)
        if len(self._cursors) > 64:
            del self._cursors[next(iter(self._cursors))]
        view = read_page(self._conversation.history, page, previous)
        if "head" in view and not view["head"]:
            view["firstVisit"] = not any(
                isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == FIRST_VISIT for e in events
            )
        for message in view.get("messages", {}).values():
            if not message["user"] or message["sourceOnly"]:
                continue
            event = events[message["sequence"] - 1]
            if event.artifact_refs:
                items = []
                for ref in event.artifact_refs:
                    image = not is_file_attachment_id(ref)
                    if not image and ref not in self._file_names:
                        file = await asyncio.to_thread(self.attachments.files.describe, ref)
                        self._file_names[ref] = file.name
                    items.append({"id": ref, "name": "图片" if image else self._file_names[ref], "image": image})
                message["attachments"] = items
        if "head" not in view:
            return {**view, "space": status["space"], "revision": status["revision"]}
        return {**view, **status}

    def bookmark_titles(self, changed, notify):
        return generate_titles(self._host, self._conversation, changed, notify)

    async def decide_external(self, owner: str, request: str, option: str):
        if (owner, request) not in {(a["owner"], a["request"]) for a in await self._external.approvals()}:
            raise InputConflict("操作请求已处理或失效。")
        result = await self._external.decide(owner, {
            "request": request, "decision": option, "reason": "用户在操作卡片上选择。",
        }, actor="user")
        if not result["ok"]:
            raise InputConflict(result["error"])

    async def _require_message(self, key: str):
        events = await self._host.store.journal(MAIN_SESSION_ID).snapshot(MAIN_SESSION_ID)
        self._conversation.update(events, self.interactions.child_answers)
        if key not in self._conversation.history.messages:
            raise InputConflict("找不到这个对话位置，请刷新后重试。")

    async def bookmark(self, key: str, saved: bool, *, delivery_id: str):
        self._host.workers.require_open(MAIN_SESSION_ID)
        await self._require_message(key)
        try:
            await self._host.fact(
                MAIN_SESSION_ID, BOOKMARK, {"message": key, "saved": saved},
                source=BOOKMARK, delivery_id=delivery_id,
            )
        except DeliveryConflictError as error:
            raise InputConflict("书签位置或请求已改变，请刷新。") from error

    async def greet(self, space: str):
        """A first visit and the first user message compete for the same opening."""
        async with self._input_lock:
            view = await self.conversation()
            if view["space"] != space or not view.get("firstVisit"):
                return
            if self.models is not None:
                self.models.require_ready(MAIN_SESSION_ID)
            await self._host.fact(
                MAIN_SESSION_ID, FIRST_VISIT, {
                    "notice": (
                        "这是你和用户的第一次见面。你们以后会常常打交道，先认识一下眼前这个人。"
                        "如果对方已经开口，就顺着对方的话聊，不必补问候。"
                        "否则，像刚认识一个新朋友那样，简短地打个招呼，只问一个随口就能回答的小问题。"
                        "可以问怎么称呼对方，也可以从最近着迷的事、闲下来喜欢做什么，或想一起尝试的小事里挑一个切口。"
                        "用你自己的话说，不列选项，不介绍功能，也不用对方先想好要交给你什么任务。"
                        "等对方回应后，接住他们愿意分享的内容，不要逐项追问。"
                    ),
                }, source=FIRST_VISIT, delivery_id=space, requests_decision=True,
            )

    async def send(self, text: str, *, delivery_id: str, reply_to: str | None = None,
                   new_conversation: bool = False, artifact_refs: tuple[str, ...] = ()) -> SessionView:
        """Commit input and wake the main session without waiting for a reply."""
        self._host.workers.require_open(MAIN_SESSION_ID)
        if not all(is_valid_attachment_id(ref) and self.attachments.owns(ref) for ref in artifact_refs):
            raise InputConflict("附件不属于当前主线，请重新添加。")
        if reply_to is not None:
            if new_conversation:
                raise InputConflict("新对话不能同时接续指定消息。")
            await self._require_message(reply_to)
        async with self._input_lock:
            self._host.failures.pop(MAIN_SESSION_ID, None)
            self._host.wake_gate.note_user_activity()
            return await self._host.workers.request(
                MAIN_SESSION_ID, "accept_input", content=text, delivery_id=delivery_id,
                reply_to=reply_to, new_conversation=new_conversation, artifact_refs=artifact_refs,
            )

    def note_web_poll(self) -> None:
        self._host.wake_gate.note_web_poll()

    def note_typing(self) -> None:
        self._host.wake_gate.note_typing()

    async def flush_inbox(self, delivery_id: str | None = None) -> int:
        ids = (delivery_id,) if delivery_id is not None else None
        return await self._host.flush_inbox(MAIN_SESSION_ID, delivery_ids=ids)

    def dismiss_inbox(self, delivery_id: str) -> bool:
        return self._host.dismiss_inbox(delivery_id)

    def set_inbox_listener(self, callback) -> None:
        self._host.on_inbox_changed = callback

    def verify_push_token(self, token: str | None) -> bool:
        if self._host.subscriptions is None:
            return False
        return self._host.subscriptions.push_tokens.verify(token)

    async def push_external_event(self, payload: dict) -> dict[str, object]:
        if self._host.subscriptions is None:
            raise RuntimeError("外部事件接入组件未启用。")
        return await self._host.subscriptions.ingress.push(payload)

    async def retry(self):
        if self._host.failures.pop(MAIN_SESSION_ID, None) is not None:
            await self._host.wake(MAIN_SESSION_ID)

    async def wait_idle(self) -> SessionView:
        """Wait for local activity to settle. Outstanding questions may still exist."""
        await self._host.workers.wait_idle(MAIN_SESSION_ID)
        events, state = await self._host.store.projected(MAIN_SESSION_ID)
        return session_view(
            state, control_approvals=pending_approval_views(events),
            control_message=project_control_message(events),
            last_error=self._host.failures.get(MAIN_SESSION_ID),
        )


@asynccontextmanager
async def open_main_session(
    home: KondenHome, config: AssistantConfig, sink: DeliverySink, *,
    workspace: Path | None = None, enable_external_events: bool = True,
) -> AsyncIterator[MainSession]:
    """Open the sole user-facing session and resume its durable descendants."""
    with hold_data_root(home):
        # The compact task group owns its readers, not the caller's context body.
        async with aclosing(AsyncExitStack()) as resources:
            host = SessionHost(home, config, sink, resources, enable_external_events=enable_external_events)
            try:
                await host.start(workspace)
                yield MainSession(host)
            finally:
                host.ready = False
