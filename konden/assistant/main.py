"""One durable foreground Session per data root, independent of conversation views."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, aclosing, asynccontextmanager
from pathlib import Path

from konden.assistant import realtime
from konden.assistant.attachments import is_valid_attachment_id
from konden.assistant.attention import ConversationProjection
from konden.assistant.control import (
    pending_approval_views,
    project_control_message,
)
from konden.assistant.conversation import (
    Page,
    TopicPinStore,
    TopicTitleStore,
    read_directory,
    read_page,
)
from konden.assistant.delivery import DeliverySink
from konden.assistant.external_execution import source_task
from konden.assistant.file_attachments import is_file_attachment_id
from konden.assistant.host.data_root import hold_data_root
from konden.assistant.host.dreams import DreamSettings
from konden.assistant.host.session_host import SessionHost
from konden.assistant.host.settings import SessionSettings
from konden.assistant.inputs import InputConflict
from konden.assistant.session_tools import FIRST_VISIT, MAIN_SESSION_ID
from konden.assistant.sessions import SessionView, session_view
from konden.config import AssistantConfig
from konden.paths import KondenHome
from konden.runtime import (
    DomainFactCommitted,
)

FIRST_VISIT_NOTICE = (
    "这是你和用户的第一次见面。自然地打个招呼，轻松了解他平时在忙什么或最近想推进的事，"
    "也可以直接开始做事；不用一次问太多，发完后休息等他回应。"
)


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
        self._titles = TopicTitleStore(host.home.state_root / "topic_titles.json")
        self._pins = TopicPinStore(host.home.state_root / "topic_pins.json")
        self._directory_lock = asyncio.Lock()
        self._cursors = {}
        self._input_lock = asyncio.Lock()
        self._external = host.external

    @property
    def _directory_version(self) -> int:
        return self._titles.version + self._pins.version

    async def conversation(self, *, space: str | None = None, after: int | None = None,
                           page: Page | None = None, directory_version: int | None = None):
        page = page or Page()
        host = self._host
        host.workers.require_open(MAIN_SESSION_ID)
        events = await host.store.journal(MAIN_SESSION_ID).snapshot(MAIN_SESSION_ID)
        worker = host.workers.live.get(MAIN_SESSION_ID)
        failure = host.failures.get(MAIN_SESSION_ID)
        interactions = await self.interactions.view(events)
        approvals = await self._external.approvals()
        status = {
            "space": events[0].event_id, "revision": len(events),
            "directoryVersion": self._directory_version,
            "busy": worker is not None and worker.busy, "failure": failure,
            "approvals": approvals,
            **interactions,
        }
        if space == status["space"] and after == status["revision"]:
            if directory_version is None or directory_version == self._directory_version:
                return status
            self._conversation.update(events)
            return {**status, **read_directory(self._conversation.history, self._titles, self._pins)}
        if space and space != status["space"]:
            page = Page()
        self._conversation.update(events)
        previous = self._cursors.get(after) if space == status["space"] else None
        # A disconnected client beyond this cache (or a restart) gets one fresh page.
        self._cursors[status["revision"]] = len(events)
        if len(self._cursors) > 64:
            del self._cursors[next(iter(self._cursors))]
        history = self._conversation.history
        if page.index == "history" and page.author != "agent":
            for key, refs in tuple(history.uploads.items()):
                items = await self._attachments(refs)
                history.messages[key]["attachments"] = items
                history.uploads.pop(key, None)
        view = read_page(history, page, previous, titles=self._titles, pins=self._pins)
        if "head" in view and not view["head"]:
            view["firstVisit"] = not any(
                isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == FIRST_VISIT for e in events
            )
        for message in view.get("messages", {}).values():
            if not message["user"]:
                continue
            event = events[message["sequence"] - 1]
            if event.artifact_refs and not message["attachments"]:
                message["attachments"] = await self._attachments(event.artifact_refs)
        if "head" not in view:
            return {**view, "space": status["space"], "revision": status["revision"]}
        return {**view, **status}

    async def rename_topic(self, topic_id: str, title: str) -> str | None:
        self._host.workers.require_open(MAIN_SESSION_ID)
        async with self._directory_lock:
            events = await self._host.store.journal(MAIN_SESSION_ID).snapshot(MAIN_SESSION_ID)
            self._conversation.update(events)
            if topic_id not in self._conversation.history.by_topic:
                raise InputConflict("找不到这个话题。")
            return await asyncio.to_thread(self._titles.set, topic_id, title)

    async def pin_topic(self, topic_id: str, pinned: bool) -> dict:
        self._host.workers.require_open(MAIN_SESSION_ID)
        async with self._directory_lock:
            events = await self._host.store.journal(MAIN_SESSION_ID).snapshot(MAIN_SESSION_ID)
            self._conversation.update(events)
            history = self._conversation.history
            if topic_id not in history.by_topic:
                raise InputConflict("找不到这个话题。")
            saved = await asyncio.to_thread(self._pins.set, topic_id, pinned, valid=set(history.by_topic))
            return {
                "id": topic_id,
                "pinned": saved,
                "directoryVersion": self._directory_version,
                **read_directory(history, self._titles, self._pins),
            }

    async def _attachments(self, refs):
        items = []
        for ref in refs:
            image = not is_file_attachment_id(ref)
            if not image and ref not in self._file_names:
                file = await asyncio.to_thread(self.attachments.files.describe, ref)
                self._file_names[ref] = file.name
            items.append({"id": ref, "name": "图片" if image else self._file_names[ref], "image": image})
        return items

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
        self._conversation.update(events)
        if key not in self._conversation.history.messages:
            raise InputConflict("找不到这个对话位置，请刷新后重试。")

    async def observe_workspace(self, delivery_id: str, kind: str, scene: dict, *, artifact_refs: tuple[str, ...] = ()):
        """Desktop observations belong to the main session, never to the user's messages."""
        self._host.workers.require_open(MAIN_SESSION_ID)
        async with self._input_lock:
            if kind != "start":
                events = await self._host.store.journal(MAIN_SESSION_ID).snapshot(MAIN_SESSION_ID)
                previous = realtime.latest(events)
                if previous == "stop" or (previous == "pause" and kind != "stop"):
                    return
            await realtime.publish(self._host, MAIN_SESSION_ID, delivery_id, kind, scene, artifact_refs)
        if kind == "stop":
            await self._host.wake(MAIN_SESSION_ID)

    async def greet(self, space: str):
        """A first visit and the first user message compete for the same opening."""
        async with self._input_lock:
            view = await self.conversation()
            if view["space"] != space or not view.get("firstVisit"):
                return
            if self.models is not None:
                self.models.require_ready()
            await self._host.fact(
                MAIN_SESSION_ID, FIRST_VISIT, {
                    "notice": FIRST_VISIT_NOTICE,
                }, source=FIRST_VISIT, delivery_id=space, requests_decision=True,
            )

    async def send(self, text: str, *, delivery_id: str, reply_to: str | None = None,
                   new_conversation: bool = False, artifact_refs: tuple[str, ...] = ()) -> SessionView:
        """Commit input and wake the main session without waiting for a reply."""
        self._host.workers.require_open(MAIN_SESSION_ID)
        if not all(is_valid_attachment_id(ref) and self.attachments.owns(ref) for ref in artifact_refs):
            raise InputConflict("附件不属于当前主线，请重新添加。")
        if reply_to is not None:
            await self._require_message(reply_to)
        async with self._input_lock:
            self._host.resume(MAIN_SESSION_ID)
            return await self._host.workers.request(
                MAIN_SESSION_ID, "accept_input", content=text, delivery_id=delivery_id,
                reply_to=reply_to, new_conversation=new_conversation, artifact_refs=artifact_refs,
            )

    def verify_push_token(self, token: str | None) -> bool:
        if self._host.subscriptions is None:
            return False
        return self._host.subscriptions.push_tokens.verify(token)

    async def push_external_event(self, payload: dict) -> dict[str, object]:
        if self._host.subscriptions is None:
            raise RuntimeError("外部事件接入组件未启用。")
        return await self._host.subscriptions.ingress.push(payload)

    async def retry(self):
        if MAIN_SESSION_ID in self._host.failures:
            await self._host.wake(MAIN_SESSION_ID)

    async def workspace_directory(self) -> Path:
        events = await self._host.store.journal(MAIN_SESSION_ID).snapshot(MAIN_SESSION_ID)
        directory = await self._host.store.bound_directory(events)
        if directory is None:
            raise RuntimeError("主线尚未绑定工作目录。")
        return directory.resolve()

    async def workspace_source(self, path: str, version: str) -> str | None:
        events = await self._host.store.journal(MAIN_SESSION_ID).snapshot(MAIN_SESSION_ID)
        return source_task(events, path, version)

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
