from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from functools import partial
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import unquote

from fastapi.testclient import TestClient
from PIL import Image

from konden.assistant.agents import AgentCreated, AgentRecord, GroupCreated
from konden.assistant.attachments import AttachmentGateway
from konden.assistant.conversations import (
    AgentProjectView,
    AgentRosterEntry,
    ControlInboxItem,
    ConversationView,
    UserItem,
    project_agent_status,
)
from konden.assistant.host.agent_groups import (
    GroupNameTaken,
    GroupNotFound,
    GroupRecord,
)
from konden.assistant.host.agent_projects import ProjectLinkRefused
from konden.assistant.host.agent_roster import AgentNameTaken, AgentNotFound
from konden.assistant.host.ipc import ProcessFailure, WorkerFailed
from konden.assistant.host.supervisor import HostSupervisor
from konden.assistant.inputs import InputConflict
from konden.assistant.personal_memory import UpdatePersonalMemory, personal_memory_store
from konden.assistant.runner import SessionNotFoundError
from konden.assistant.sessions import SessionView
from konden.assistant.shared_memory import SharedMemoryStore, UpdateSharedMemory
from konden.automation.routines import RoutineClock, RoutineStore
from konden.channels.web import app as web_app
from konden.channels.web.app import create_web_app, report_worker_failures
from konden.channels.web.avatars import AvatarStore
from konden.channels.web.channel import WebChannel
from konden.channels.web.directory_picker import DirectoryPickerUnavailable
from konden.channels.web.hub import WebEventHub
from konden.config import write_json
from konden.filesystem.registry import WorkspaceRegistry
from konden.llm.api import (
    LLMAuthenticationError,
    LLMCallResult,
    LLMResponse,
    LLMTransientError,
    LLMUsage,
)
from konden.model_settings import ModelSettings
from konden.paths import KondenHome

MODEL_CONFIG = {"model": {"default": "deepseek/test-model", "candidates": [
    {"model": "deepseek/test-model", "compact_threshold_tokens": 64000},
]}}


def test_static_resources_are_explicit(tmp_path):
    assets = tmp_path / "dist"
    (assets / "assets").mkdir(parents=True)
    (assets / "index.html").write_text("frontend", encoding="utf-8")
    (assets / "assets/app.js").write_text("script", encoding="utf-8")
    for directory in (None, assets):
        app = create_web_app(channel=SimpleNamespace(), static_dir=directory)
        with TestClient(app) as client:
            if directory is None:
                assert client.get("/").status_code == 404
                assert client.get("/assets/app.js").status_code == 404
            else:
                assert client.get("/conversation").text == "frontend"
                assert client.get("/assets/app.js").text == "script"
                missing_api = client.get("/api/missing")
                assert missing_api.status_code == 404
                assert missing_api.json() == {"detail": "Not Found"}


def test_frontend_entry_revalidates_after_deployment(tmp_path):
    """旧入口须验证再复用，部署更新后不能继续引用旧版前端资源。"""
    assets = tmp_path / "dist"
    (assets / "assets").mkdir(parents=True)
    entry = assets / "index.html"
    entry.write_text("frontend v1", encoding="utf-8")
    app = create_web_app(channel=SimpleNamespace(), static_dir=assets)

    with TestClient(app) as client:
        paths = ("/", "/index.html", "/sessions/example")
        cached = {path: client.get(path) for path in paths}
        for path, response in cached.items():
            assert response.status_code == 200
            assert response.text == "frontend v1"
            assert response.headers["cache-control"] == "no-cache"
            unchanged = client.get(path, headers={"If-None-Match": response.headers["etag"]})
            assert unchanged.status_code == 304
            assert unchanged.headers["cache-control"] == "no-cache"

        entry.write_text("frontend version 2", encoding="utf-8")
        for path, response in cached.items():
            updated = client.get(path, headers={"If-None-Match": response.headers["etag"]})
            assert updated.status_code == 200
            assert updated.text == "frontend version 2"
            assert updated.headers["cache-control"] == "no-cache"


def test_frontend_files_stay_inside_static_dir(tmp_path):
    assets = tmp_path / "dist"
    (assets / "assets").mkdir(parents=True)
    (assets / "index.html").write_text("frontend", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")
    app = create_web_app(channel=SimpleNamespace(), static_dir=assets)

    async def get(target: str) -> bytes:
        # 按 uvicorn 的做法从原始请求目标得到 scope，不经过 HTTP 客户端的路径规范化。
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": unquote(target),
            "raw_path": target.encode("ascii"),
            "root_path": "",
            "query_string": b"",
            "headers": [(b"host", b"127.0.0.1")],
            "client": ("127.0.0.1", 1),
            "server": ("127.0.0.1", 80),
        }
        body = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            if message["type"] == "http.response.body":
                body.append(message.get("body", b""))

        await app(scope, receive, send)
        return b"".join(body)

    for target in ("/../secret.txt", "/..%2fsecret.txt", "/%2e%2e/secret.txt", "/..%5csecret.txt"):
        assert asyncio.run(get(target)) == b"frontend", target


class _Sessions:
    def __init__(self, queries):
        self.queries = queries
        self.calls = []
        self.control_message = None

    def model_selection(self, session_id):
        return self.models.selection(session_id)

    def set_model(self, session_id, model, reasoning_effort=None):
        return self.models.select(session_id, model, reasoning_effort)

    async def create_agent(self, *, name, path, model):
        workspace_id = None if path is None else "workspace-old"
        self.calls.append(("create_agent", name, path, model))
        if name == "taken":
            raise AgentNameTaken(f"项目内已有 Agent：{name}")
        if name == "nogit":
            raise ProjectLinkRefused("PROJECT_UNUSABLE", "项目必须是 Git 仓库，请先初始化并创建首个提交。")
        self.queries.created = (name, workspace_id)
        return AgentRecord(
            "agent-new",
            AgentCreated(name=name, directory=str((Path.cwd() / "agent-worktree").resolve())),
        )

    async def select(self, owner, session_id):
        self.calls.append(("select", owner, session_id))
        if session_id == "session-missing":
            raise SessionNotFoundError(session_id)
        return SessionView("waiting", ("external_fact",), False)

    async def accept_input(self, session_id, content, **kwargs):
        self.calls.append(("accept_input", session_id, content, kwargs))
        self.queries.record(session_id, content)
        return SessionView("waiting", ("external_fact",), False)

    async def cancel_turn(self, session_id):
        self.calls.append(("cancel_turn", session_id))
        return SessionView("waiting", ("external_fact",), False)

    async def retry(self, session_id):
        self.calls.append(("retry", session_id))
        return SessionView("runnable", (), True)

    async def release(self, owner):
        self.calls.append(("release", owner))

    def note_web_connected(self):
        return None

    def note_web_disconnected(self):
        return None

    async def answer_absence(self, session_id, action):
        self.calls.append(("answer_absence", session_id, action))

    async def view(self, session_id):
        self.calls.append(("view", session_id))
        return SessionView(
            "waiting",
            ("external_fact",),
            (),
            False,
            control_message=self.control_message,
        )

    async def resolve_control(self, session_id, request_id, *, approved):
        self.calls.append(("resolve_control", session_id, request_id, approved))
        self.control_message = "MCP Server `demo` 安装、测试并启用成功。能力目录已更新，load_toolset 之后工具从下一个 Step 可见。"
        return self.control_message

class _Queries:
    def __init__(self):
        self.accepted: list[tuple[str, str]] = []
        self.created: tuple[str, str] | None = None

    def record(self, session_id, content):
        self.accepted.append((session_id, content))

    async def list_agents(self):
        return ()

    async def agent_entry(self, session_id):
        name, workspace_id = self.created
        projects = () if workspace_id is None else (AgentProjectView("old", workspace_id, "C:/bots/old"),)
        return AgentRosterEntry(session_id, projects, name, "idle", "waiting")

    async def list_inbox(self):
        return (
            ControlInboxItem(
                "control", "session-old", "workspace-old", "验证熊猫",
                "req-1", "删除工作区", "high",
            ),
        )

    async def conversation(self, session_id, *, view=None):
        items = tuple(
            UserItem(
                "user",
                f"user-{index}",
                text,
                datetime(2026, 9, 15, tzinfo=UTC),
            )
            for index, (item_session, text) in enumerate(self.accepted)
            if item_session == session_id
        )
        return ConversationView(
            session_id,
            "workspace-old",
            len(items),
            items,
            view or SessionView("waiting", ("external_fact",), False),
        )


class WebFirstSliceTest(unittest.TestCase):
    def setUp(self):
        self._directory = TemporaryDirectory()
        self.queries = _Queries()
        self.sessions = _Sessions(self.queries)
        home = KondenHome(Path(self._directory.name))
        self.sessions.home = home
        write_json(home.config_path, MODEL_CONFIG)
        self.models = ModelSettings(home, home.runtime_sessions_root, path=home.config_path)
        self.models.initialize_session("session-old")
        self.sessions.models = self.models
        self.shared_memory = SharedMemoryStore(home.state_root / "shared_memory.sqlite")
        self.avatars_path = home.state_root / "web_avatars"
        self.avatars = AvatarStore(self.avatars_path)
        self.sessions.agents = SimpleNamespace(by_session=AsyncMock(return_value=SimpleNamespace(deleted=False)))
        self.channel = WebChannel(
            self.sessions,
            self.queries,
            AttachmentGateway(Path(self._directory.name)),
        )
        self.hub = WebEventHub()
        self.connection = self.channel.connect()
        self.model_llm = SimpleNamespace(chat=AsyncMock(return_value=LLMCallResult(
            LLMResponse(content="OK"), LLMUsage(input_tokens=8, output_tokens=1),
        )))
        self.workspaces = WorkspaceRegistry.load(
            Path(self._directory.name) / "workspaces.json"
        )
        self.client = TestClient(
            create_web_app(self.channel, self.hub, workspaces=self.workspaces,
                           models=self.models, model_llm=self.model_llm, shared_memory=self.shared_memory,
                           avatars=self.avatars)
        )
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self._directory.cleanup()

    def test_avatar_choice_and_reset_survive_store_recreation_and_notify_pages(self):
        queue = self.hub.subscribe()
        body = {"connection_id": self.connection.connection_id, "seed": "chosen-shape"}
        self.assertEqual(self.client.get("/api/avatars").json(), {})
        response = self.client.put("/api/agents/session-old/avatar", json=body)
        self.assertEqual(response.status_code, 200)
        selection = {"kind": "generated", "seed": "chosen-shape"}
        self.assertEqual(response.json(), selection)
        self.assertEqual(self.client.get("/api/avatars").json(), {"session-old": selection})
        self.assertEqual(AvatarStore(self.avatars_path).read()["session-old"].model_dump(), selection)
        event = queue.get_nowait()
        self.assertEqual((event.name, event.data), ("avatars_changed", {}))
        restored = self.client.put("/api/agents/session-old/avatar", json={**body, "seed": None})
        self.assertEqual(restored.status_code, 200)
        self.assertIsNone(restored.json())
        self.assertEqual(AvatarStore(self.avatars_path).read(), {})
        self.assertEqual(queue.get_nowait().name, "avatars_changed")
        self.assertEqual(self.sessions.calls, [])
        self.hub.unsubscribe(queue)

    def test_avatar_image_survives_restart_and_is_not_a_conversation_attachment(self):
        uploaded = self.client.post("/api/agents/session-old/avatar/image",
                                    data={"connection_id": self.connection.connection_id},
                                    files={"file": ("avatar.png", _png_bytes(), "image/png")})
        self.assertEqual(uploaded.status_code, 201)
        selection = uploaded.json()
        self.assertEqual(selection["kind"], "image")
        restored = AvatarStore(self.avatars_path)
        self.assertEqual(restored.read()["session-old"].model_dump(), selection)
        self.assertEqual(restored.image_file(selection["attachment_id"])[0].read_bytes(), _png_bytes())
        image = self.client.get(f"/api/avatars/images/{selection['attachment_id']}")
        self.assertEqual((image.status_code, image.headers["content-type"], image.content),
                         (200, "image/png", _png_bytes()))
        self.client.put("/api/agents/session-old/avatar", json={
            "connection_id": self.connection.connection_id, "seed": None,
        })
        self.assertEqual(self.client.get(f"/api/avatars/images/{selection['attachment_id']}").content, _png_bytes())
        sent = self.client.post("/api/sessions/session-old/inputs", json={
            "connection_id": self.connection.connection_id, "delivery_id": "avatar-is-not-input",
            "text": "test", "artifact_refs": [selection["attachment_id"]],
        })
        self.assertEqual(sent.status_code, 400)
        self.assertEqual(self.sessions.calls, [])
        self.assertEqual(self.queries.accepted, [])
        missing = self.client.get(f"/api/avatars/images/sha256:{'0' * 64}")
        self.assertEqual(missing.status_code, 404)

    def test_avatar_rejects_invalid_images_without_changing_the_saved_choice(self):
        body = {"connection_id": self.connection.connection_id, "seed": "keep-this"}
        self.client.put("/api/agents/session-old/avatar", json=body)
        queue = self.hub.subscribe()
        for name, data, mime in (("bad.png", b"not an image", "image/png"),
                                 ("wrong.jpg", _png_bytes(), "image/jpeg"),
                                 ("vector.svg", b"<svg/>", "image/svg+xml")):
            with self.subTest(name=name):
                response = self.client.post("/api/agents/session-old/avatar/image",
                                            data={"connection_id": self.connection.connection_id},
                                            files={"file": (name, data, mime)})
                self.assertEqual(response.status_code, 400)
                self.assertEqual(self.client.get("/api/avatars").json(), {
                    "session-old": {"kind": "generated", "seed": "keep-this"},
                })
        self.assertTrue(queue.empty())
        self.hub.unsubscribe(queue)

    def test_avatar_edits_require_an_active_connection_and_an_existing_live_bot(self):
        for session_id, connection_id, agent, status in (
            ("session-old", "expired", SimpleNamespace(deleted=False), 409),
            ("missing", self.connection.connection_id, None, 404),
            ("deleted", self.connection.connection_id, SimpleNamespace(deleted=True), 410),
        ):
            with self.subTest(session_id=session_id):
                self.sessions.agents.by_session.return_value = agent
                response = self.client.put(f"/api/agents/{session_id}/avatar",
                                           json={"connection_id": connection_id, "seed": "new"})
                self.assertEqual(response.status_code, status)
                uploaded = self.client.post(f"/api/agents/{session_id}/avatar/image",
                                            data={"connection_id": connection_id},
                                            files={"file": ("avatar.png", _png_bytes(), "image/png")})
                self.assertEqual(uploaded.status_code, status)
        self.assertFalse(self.avatars_path.exists())

    def test_avatar_selection_write_failure_keeps_the_previous_choice(self):
        body = {"connection_id": self.connection.connection_id, "seed": "previous"}
        self.client.put("/api/agents/session-old/avatar", json=body)
        queue = self.hub.subscribe()
        with patch("konden.channels.web.avatars.write_json", side_effect=OSError("disk unavailable")):
            with self.assertRaisesRegex(OSError, "disk unavailable"):
                self.client.post("/api/agents/session-old/avatar/image",
                                 data={"connection_id": self.connection.connection_id},
                                 files={"file": ("avatar.png", _png_bytes(), "image/png")})
        self.assertEqual(AvatarStore(self.avatars_path).read()["session-old"].model_dump(),
                         {"kind": "generated", "seed": "previous"})
        self.assertTrue(queue.empty())
        self.hub.unsubscribe(queue)

    def test_user_and_bots_edit_the_same_memory_with_revision_conflicts(self):
        self.assertEqual(self.client.get("/api/shared-memory").json()["content"], "")
        body = {"connection_id": self.connection.connection_id, "delivery_id": "user-save",
                "version": 0, "content": "交接附验证依据。"}
        saved = self.client.put("/api/shared-memory", json=body)
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json()["updated_by"], "用户")
        self.assertEqual(self.client.put("/api/shared-memory", json=body).json(), saved.json())
        bot = self.shared_memory.update(UpdateSharedMemory(version=1, content="共享资源先协调。"),
                                        author="Ada", source="bot:ada", operation_id="bot-save")
        self.assertEqual(self.client.get("/api/shared-memory").json(), bot["data"])
        stale = self.client.put("/api/shared-memory", json={**body, "delivery_id": "stale", "version": 1})
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json()["current"], bot["data"])
        self.assertEqual(self.shared_memory.read().content, "共享资源先协调。")

    def test_memory_web_boundary_enforces_length_and_active_connection(self):
        body = {"connection_id": self.connection.connection_id, "delivery_id": "limit", "version": 0,
                "content": "🐼" * 500}
        self.assertEqual(self.client.put("/api/shared-memory", json=body).status_code, 200)
        too_long = self.client.put("/api/shared-memory", json={**body, "delivery_id": "long", "content": "字" * 501})
        self.assertEqual(too_long.status_code, 422)
        inactive = self.client.put("/api/shared-memory", json={**body, "connection_id": "gone", "content": ""})
        self.assertEqual(inactive.status_code, 409)
        self.assertEqual(self.shared_memory.read().version, 1)

    def test_personal_memory_web_edits_are_scoped_and_preserve_unread_bot_updates(self):
        home = self.sessions.home
        ada = SimpleNamespace(directory=home.agent_directories_root / "ada", deleted=False)
        lin = SimpleNamespace(directory=home.agent_directories_root / "lin", deleted=False)
        self.sessions.agents.by_session.side_effect = lambda sid: {"ada": ada, "lin": lin}.get(sid)
        url = "/api/agents/ada/memory"
        self.assertEqual(self.client.get(url).json()["content"], "")
        body = {"connection_id": self.connection.connection_id, "delivery_id": "personal-save",
                "version": 0, "content": "先给判断，再解释取舍。"}
        saved = self.client.put(url, json=body)
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json()["updated_by"], "用户")
        self.assertEqual(self.client.put(url, json=body).json(), saved.json())
        bot = personal_memory_store(home, ada).update(
            UpdatePersonalMemory(version=1, content="先给判断，再给一个具体例子。"),
            author="Ada", source="bot:ada", operation_id="bot-update",
        )
        stale = self.client.put(url, json={**body, "delivery_id": "stale", "version": 1})
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json()["current"], bot["data"])
        self.assertEqual(self.client.get("/api/agents/lin/memory").json()["content"], "")
        self.assertEqual(self.client.get("/api/shared-memory").json()["content"], "")
        self.assertEqual(self.client.get(url).json(), bot["data"])
        cleared = self.client.put(url, json={**body, "delivery_id": "clear", "version": 2, "content": ""})
        self.assertEqual(cleared.json()["content"], "")

    def test_proactive_correction_wakes_bot_and_stale_edit_preserves_new_file(self):
        from konden.assistant.proactive_records import ProactiveRecords, RecordUpdate
        directory = self.sessions.home.agent_directories_root / "ada"
        self.sessions.agents.by_session.return_value.directory = directory
        records = ProactiveRecords(directory)
        records.initialize()
        url = "/api/agents/ada/proactive"
        current = self.client.get(url).json()
        body = {"connection_id": self.connection.connection_id, "delivery_id": "role-correction",
                "record": "role", "version": current["role"]["version"], "content": "用户确认的职责"}
        saved = self.client.put(url, json=body)
        self.assertEqual(saved.status_code, 200)
        self.assertIn("职责", self.queries.accepted[-1][1])
        correction = self.queries.accepted[-1][1]
        self.assertIn("用户确认的职责", correction)
        self.assertNotIn(str(directory), correction)
        accepted = len(self.queries.accepted)
        bot = records.update(RecordUpdate(record="role", version=saved.json()["version"], content="后续协作修改"))
        stale = self.client.put(url, json={**body, "delivery_id": "stale"})
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json()["current"], bot["data"])
        self.assertEqual(len(self.queries.accepted), accepted)
        self.assertEqual(self.queries.accepted[-1][1], correction)
        self.assertEqual(self.client.put(url, json={**body, "record": "../other"}).status_code, 422)

    def test_personal_memory_boundary_checks_bot_length_and_connection(self):
        self.sessions.agents.by_session.return_value.directory = self.sessions.home.agent_directories_root / "ada"
        url = "/api/agents/ada/memory"
        body = {"connection_id": self.connection.connection_id, "delivery_id": "personal-limit",
                "version": 0, "content": "🐼" * 200}
        self.assertEqual(self.client.put(url, json=body).status_code, 200)
        self.assertEqual(self.client.put(url, json={**body, "content": "字" * 201}).status_code, 422)
        self.assertEqual(self.client.put(url, json={**body, "connection_id": "gone"}).status_code, 409)
        self.assertEqual(self.client.get(url).json()["version"], 1)
        self.sessions.agents.by_session.return_value = None
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.put(url, json=body).status_code, 404)

    def test_event_subscription_routes_preserve_scope_and_report_source_errors(self):
        """Web 不能绕过 Bot 与连接边界；来源未就绪必须给可操作错误。"""
        subscription = {"subscription_id": "mail-one", "status": "active"}
        listing = {"subscriptions": [subscription], "recent_deliveries": [], "sources": []}
        events = self.sessions.events = SimpleNamespace(
            web_state=AsyncMock(return_value=listing),
            create_by_user=AsyncMock(return_value={"ok": True, "data": subscription}),
            set_state_by_user=AsyncMock(return_value={"ok": False, "error": "本 Bot 没有这条订阅。"}),
        )
        url = "/api/sessions/session-old/events"
        body = {"connection_id": self.connection.connection_id, "source": "mail", "note": "关注测试"}
        self.assertEqual(self.client.get(url).json(), listing)
        events.web_state.assert_awaited_once_with("session-old", refresh=False)
        self.assertEqual(self.client.get(url, params={"refresh": "true"}).json(), listing)
        events.web_state.assert_awaited_with("session-old", refresh=True)
        self.assertEqual(self.client.get(url, params={"refresh": "invalid"}).status_code, 422)
        self.assertEqual(self.client.post(url, json=body).json(), subscription)
        events.create_by_user.assert_awaited_once_with("session-old", {
            "source": "mail", "note": "关注测试",
        })
        foreign = self.client.post(url + "/other-bot-sub/state", json={
            "connection_id": self.connection.connection_id, "action": "cancel",
        })
        self.assertEqual((foreign.status_code, foreign.json()), (422, {"detail": "本 Bot 没有这条订阅。"}))
        events.set_state_by_user.assert_awaited_once_with("session-old", "other-bot-sub", "cancel")
        events.create_by_user.return_value = {"ok": False, "error": "请在本机运行 agently-cli auth login。"}
        unauthorized = self.client.post(url, json=body)
        self.assertEqual(unauthorized.status_code, 422)
        self.assertIn("agently-cli auth login", unauthorized.json()["detail"])
        events.create_by_user.reset_mock()
        self.assertEqual(self.client.post(url, json={**body, "connection_id": "gone"}).status_code, 409)
        self.assertEqual(self.client.post(url, json={**body, "source": "github"}).status_code, 422)
        self.assertEqual(self.client.post(url, json={**body, "bot_session_id": "other"}).status_code, 422)
        events.create_by_user.assert_not_awaited()
        self.sessions.agents.by_session.return_value = None
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(url, json=body).status_code, 404)

    def test_github_subscription_request_keeps_source_fields_and_strict_input_types(self):
        """GitHub 订阅不得夹带邮箱字段，PR 编号必须保持正整数边界。"""
        subscription = {"subscription_id": "github-one", "status": "active"}
        events = self.sessions.events = SimpleNamespace(
            create_by_user=AsyncMock(return_value={"ok": True, "data": subscription}),
        )
        url = "/api/sessions/session-old/events"
        body = {"connection_id": self.connection.connection_id, "source": "github", "repo": "owner/repo"}
        self.assertEqual(self.client.post(url, json=body).json(), subscription)
        events.create_by_user.assert_awaited_once_with("session-old", {
            "source": "github", "repo": "owner/repo",
        })
        self.assertEqual(self.client.post(url, json={
            **body, "pr": 12, "kinds": ["checks_finished", "merged"], "author": "owner", "note": "关注 CI",
        }).status_code, 200)
        events.create_by_user.assert_awaited_with("session-old", {
            "source": "github", "repo": "owner/repo", "pr": 12,
            "kinds": ["checks_finished", "merged"], "author": "owner", "note": "关注 CI",
        })
        events.create_by_user.reset_mock()
        for invalid in ({"sender": "@example.test"}, {"pr": None}, {"pr": 0}, {"pr": "12"}, {"pr": True}, {"kinds": "merged"}):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.client.post(url, json={**body, **invalid}).status_code, 422)
        self.assertEqual(self.client.post(url, json={**body, "source": "mail"}).status_code, 422)
        events.create_by_user.assert_not_awaited()
        events.create_by_user.return_value = {"ok": False, "error": "请在本机运行 gh auth login。"}
        unauthorized = self.client.post(url, json=body)
        self.assertEqual(unauthorized.status_code, 422)
        self.assertIn("gh auth login", unauthorized.json()["detail"])

    def test_model_connection_reports_known_failure_without_echoing_credentials(self):
        self.model_llm.chat.side_effect = LLMAuthenticationError("private-test-key")
        response = self.client.post("/api/model-settings/test", json={
            "connection_id": self.connection.connection_id,
            "model": self.models.config().default_model,
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["ok"])
        self.assertIn("模型认证失败", response.json()["message"])
        self.assertNotIn("private-test-key", response.text)

    def test_model_connection_can_test_a_draft_without_saving_it(self):
        before = self.models.path.read_bytes()
        response = self.client.post("/api/model-settings/test", json={
            "connection_id": self.connection.connection_id, "model": "ollama/unsaved",
        })
        self.assertEqual(response.status_code, 200)
        self.model_llm.chat.assert_awaited_once()
        self.assertEqual(self.models.path.read_bytes(), before)

    def test_model_connection_does_not_downgrade_internal_failure(self):
        self.model_llm.chat.side_effect = RuntimeError("internal failure")
        with self.assertRaisesRegex(RuntimeError, "internal failure"):
            self.client.post("/api/model-settings/test", json={
                "connection_id": self.connection.connection_id,
                "model": self.models.config().default_model,
            })

    def test_internal_failure_returns_a_readable_500_without_exposing_traceback(self):
        self.model_llm.chat.side_effect = RuntimeError("private internal failure")
        with TestClient(self.client.app, raise_server_exceptions=False) as client:
            response = client.post("/api/model-settings/test", json={
                "connection_id": self.connection.connection_id,
                "model": self.models.config().default_model,
            })
        self.assertEqual(response.status_code, 500)
        self.assertIn("服务处理请求", response.json()["detail"])
        self.assertNotIn("private internal failure", response.text)

    def test_cancelling_the_event_stream_finishes_and_releases_the_connection(self):
        async def scenario():
            app = self.client.app
            app.state.channel = self.channel
            app.state.hub = self.hub
            endpoint = next(route.endpoint for route in app.routes if getattr(route, "path", None) == "/api/events")
            request = SimpleNamespace(app=app, is_disconnected=AsyncMock(return_value=False))
            stream = endpoint(request)
            connected = await anext(stream)
            connection_id = connected.data["connection_id"]
            pending = asyncio.create_task(anext(stream))
            await asyncio.sleep(0)
            pending.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await pending
            with self.assertRaises(web_app.WebConnectionInactive):
                self.channel._require_connection(connection_id)
            self.assertEqual(self.hub._queues, set())
        asyncio.run(scenario())

    def test_model_settings_does_not_downgrade_corrupt_persisted_config(self):
        self.models.path.write_text("{", encoding="utf-8")
        with self.assertRaises(json.JSONDecodeError):
            self.client.get("/api/model-settings")
        self.model_llm.chat.assert_not_awaited()

    def test_events_assigns_connection_identity_and_releases_on_disconnect(self):
        body = bytearray()
        headers = {}
        released = []

        async def release(owner):
            # A real release awaits IPC; disconnect cancellation must not skip it.
            import anyio

            await anyio.lowlevel.checkpoint()
            released.append(owner)

        self.sessions.release = release

        async def exercise():
            first = asyncio.Event()

            async def receive():
                await first.wait()
                return {"type": "http.disconnect"}

            async def send(message):
                if message["type"] == "http.response.start":
                    headers.update(
                        (key.decode(), value.decode())
                        for key, value in message.get("headers", [])
                    )
                elif message["type"] == "http.response.body":
                    chunk = message.get("body") or b""
                    body.extend(chunk)
                    if chunk:
                        first.set()

            async with asyncio.timeout(2):
                await self.client.app(
                    {
                        "type": "http",
                        "asgi": {"version": "3.0", "spec_version": "2.3"},
                        "http_version": "1.1",
                        "method": "GET",
                        "scheme": "http",
                        "path": "/api/events",
                        "raw_path": b"/api/events",
                        "root_path": "",
                        "query_string": b"",
                        "headers": [],
                        "client": ("testclient", 50000),
                        "server": ("testserver", 80),
                    },
                    receive,
                    send,
                )

        self.client.portal.call(exercise)

        self.assertIn("text/event-stream", headers["content-type"])
        event = None
        payload = None
        for line in body.decode().splitlines():
            if line.startswith("event:"):
                event = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                payload = json.loads(line.split(":", 1)[1])
        self.assertEqual(event, "connected")
        connection_id = payload["connection_id"]
        self.assertNotIn(connection_id, self.channel._connections)
        self.assertEqual(released, [f"web:{connection_id}"])

    def test_events_sends_keepalive_comments_while_idle(self):
        body = bytearray()
        saw_comment = asyncio.Event()

        async def exercise():
            async def receive():
                await saw_comment.wait()
                return {"type": "http.disconnect"}

            async def send(message):
                if message["type"] == "http.response.body":
                    chunk = message.get("body") or b""
                    body.extend(chunk)
                    if b"keep-alive" in chunk:
                        saw_comment.set()

            with patch.object(web_app, "SSE_KEEPALIVE_SECONDS", 0.05):
                async with asyncio.timeout(2):
                    await self.client.app(
                        {
                            "type": "http",
                            "asgi": {"version": "3.0", "spec_version": "2.3"},
                            "http_version": "1.1",
                            "method": "GET",
                            "scheme": "http",
                            "path": "/api/events",
                            "raw_path": b"/api/events",
                            "root_path": "",
                            "query_string": b"",
                            "headers": [],
                            "client": ("testclient", 50000),
                            "server": ("testserver", 80),
                        },
                        receive,
                        send,
                    )

        self.client.portal.call(exercise)
        self.assertIn(b"keep-alive", body)
        self.assertTrue(
            any(call[0] == "release" for call in self.sessions.calls),
        )

    def test_model_settings_never_exposes_credentials(self):
        connections = json.loads(self.models.connections_path.read_text(encoding="utf-8"))
        connections["deepseek"]["api_key"] = "secret-for-test"
        write_json(self.models.connections_path, connections)
        response = self.client.get("/api/model-settings")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["config"], MODEL_CONFIG)
        self.assertNotIn("secret-for-test", response.text)
        status = next(item for item in response.json()["providers"] if item["provider"] == "deepseek")
        self.assertTrue(status["configured"])

    def test_codex_catalog_uses_current_connection_without_saving_settings(self):
        before = self.models.connections_path.read_bytes()
        catalog = [{"slug": "actual-id", "display_name": "Actual model", "context_window": 500000,
                    "supported_reasoning_levels": [{"effort": "high"}], "default_reasoning_level": "high"}]
        with patch("konden.model_settings.list_models", new=AsyncMock(return_value=catalog)) as lookup:
            response = self.client.get("/api/model-settings/catalog/openai-chatgpt")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), catalog)
        lookup.assert_awaited_once_with("openai-chatgpt", json.loads(before)["openai-chatgpt"])
        self.assertEqual(self.models.connections_path.read_bytes(), before)

    def test_codex_catalog_reports_known_failures_and_exposes_unknown_errors(self):
        for error in [LLMAuthenticationError("请重新授权"), LLMTransientError("请重试")]:
            with self.subTest(error=error), patch("konden.model_settings.list_models", new=AsyncMock(side_effect=error)), \
                    self.assertLogs("uvicorn.error", level="WARNING") as logged:
                response = self.client.get("/api/model-settings/catalog/openai-chatgpt")
                self.assertEqual(response.status_code, 502)
                self.assertEqual(response.json(), {"detail": str(error)})
            self.assertIn("/api/model-settings/catalog/openai-chatgpt", logged.output[0])
            self.assertIn("konden HTTP 502", logged.output[0])
            self.assertIn(str(error), logged.output[0])
        with patch("konden.model_settings.list_models", new=AsyncMock(side_effect=LookupError("unknown"))):
            with self.assertRaisesRegex(LookupError, "unknown"):
                self.client.get("/api/model-settings/catalog/openai-chatgpt")

    def test_session_model_selection_and_invalid_model_boundary(self):
        response = self.client.get("/api/sessions/session-old/model")
        self.assertEqual(response.json()["selected"]["model"], MODEL_CONFIG["model"]["default"])
        response = self.client.put("/api/sessions/session-old/model", json={
            "connection_id": self.connection.connection_id, "model": "unknown/no-model",
        })
        self.assertEqual(response.status_code, 400)

    def test_native_effort_is_checked_before_testing_and_stays_with_the_session(self):
        connections = json.loads(self.models.connections_path.read_text(encoding="utf-8"))
        connections["deepseek"]["api_key"] = "test"
        write_json(self.models.connections_path, connections)
        catalog = [{"model": "deepseek/test-model", "name": "Test model", "context_window": None,
                    "reasoning_levels": ["low", "max"], "default_reasoning_effort": "low", "web_search": False}]
        before = self.models.path.read_bytes()
        with patch("konden.model_settings.list_models", new=AsyncMock(return_value=catalog)):
            rejected = self.client.post("/api/model-settings/test", json={
                "connection_id": self.connection.connection_id, "model": "deepseek/test-model", "reasoning_effort": "medium"})
            self.assertEqual(rejected.status_code, 400)
            self.model_llm.chat.assert_not_awaited()
            selected = self.client.put("/api/sessions/session-old/model", json={
                "connection_id": self.connection.connection_id, "model": "deepseek/test-model", "reasoning_effort": "max"})
            self.assertEqual(selected.json()["selected"]["reasoning_effort"], "max")
            tested = self.client.post("/api/model-settings/test", json={
                "connection_id": self.connection.connection_id, "model": "deepseek/test-model", "reasoning_effort": "low"})
            self.assertTrue(tested.json()["ok"])
        self.assertEqual(self.model_llm.chat.call_args.kwargs["reasoning_effort"], "low")
        self.assertEqual(self.models.path.read_bytes(), before)
        self.assertEqual(self.models.selection("session-old")["selected"]["reasoning_effort"], "max")

    def test_search_config_uses_the_existing_connection_without_changing_chat_settings(self):
        connections = json.loads(self.models.connections_path.read_text(encoding="utf-8"))
        connections["openai"]["api_key"] = "private-existing-key"
        write_json(self.models.connections_path, connections)
        before = self.models.path.read_bytes(), self.models.connections_path.read_bytes()
        config = {"enabled": True, "provider": "openai", "openai_model": "openai/gpt-6.1-terra"}
        saved = self.client.put("/api/model-settings/search", json={"connection_id": self.connection.connection_id, "config": config})
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(self.client.get("/api/model-settings/search").json(), config)
        self.assertNotIn("private-existing-key", saved.text)
        self.assertEqual(before, (self.models.path.read_bytes(), self.models.connections_path.read_bytes()))
        rejected = self.client.put("/api/model-settings/search", json={
            "connection_id": self.connection.connection_id, "config": {**config, "mode": "research"}})
        self.assertEqual(rejected.status_code, 422)
        self.assertEqual(self.client.get("/api/model-settings/search").json(), config)

    def test_image_settings_require_connection_and_preserve_chat_and_credentials(self):
        from konden.media.openai_images import ImageProviderError
        connections = json.loads(self.models.connections_path.read_text(encoding="utf-8"))
        connections["openai"]["api_key"] = "private-existing-key"
        write_json(self.models.connections_path, connections)
        before = self.models.path.read_bytes(), self.models.connections_path.read_bytes()
        config = {"enabled":True, "model":"openai/gpt-image-1.5"}
        rejected = self.client.put("/api/model-settings/images", json={"connection_id":"missing", "config":config})
        self.assertEqual(rejected.status_code, 409)
        saved = self.client.put("/api/model-settings/images", json={"connection_id":self.connection.connection_id, "config":config})
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(self.client.get("/api/model-settings/images").json(), config)
        self.assertEqual(before, (self.models.path.read_bytes(), self.models.connections_path.read_bytes()))
        self.assertNotIn("private-existing-key", saved.text)
        with patch("konden.media.images.list_image_models", new=AsyncMock(side_effect=ImageProviderError("目录不可用"))), \
                self.assertLogs("uvicorn.error", level="WARNING") as logged:
            self.assertEqual(self.client.get("/api/model-settings/images/catalog").status_code, 502)
        self.assertIn("/api/model-settings/images/catalog", logged.output[0])
        self.assertIn("目录不可用", logged.output[0])
        with patch("konden.media.images.list_image_models", new=AsyncMock(side_effect=LookupError("internal"))):
            with self.assertRaises(LookupError):
                self.client.get("/api/model-settings/images/catalog")

    def test_model_settings_allows_removal_and_restoring_a_referenced_model(self):
        response = self.client.put("/api/model-settings", json={
            "connection_id": self.connection.connection_id,
            "config": {"model": {"default": None, "candidates": []}},
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get("/api/model-settings").json()["config"],
                         {"model": {"default": None, "candidates": []}})
        selection = self.client.get("/api/sessions/session-old/model")
        self.assertEqual(selection.status_code, 200)
        self.assertIsNone(selection.json()["selected"])
        restored = self.client.put("/api/model-settings", json={
            "connection_id": self.connection.connection_id, "config": MODEL_CONFIG,
        })
        self.assertEqual(restored.status_code, 200)
        self.assertEqual(self.client.get("/api/sessions/session-old/model").json()["selected"],
                         MODEL_CONFIG["model"]["candidates"][0])

    def test_selecting_unknown_session_is_a_client_error(self):
        response = self.client.post(
            "/api/sessions/session-missing/select",
            json={"connection_id": self.connection.connection_id},
        )

        self.assertEqual(response.status_code, 404)

    def test_accept_input_returns_user_message_and_does_not_wait_for_model(self):
        response = self.client.post(
            "/api/sessions/session-old/inputs",
            json={
                "connection_id": self.connection.connection_id,
                "delivery_id": "delivery-1",
                "text": "  你好  ",
                "interrupt": True,
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["items"][0]["text"], "你好")
        self.assertEqual(response.json()["items"][0]["kind"], "user")
        self.assertEqual(
            self.sessions.calls,
            [
                (
                    "accept_input",
                    "session-old",
                    "你好",
                    {"delivery_id": "delivery-1", "source": "web", "interrupt": True},
                )
            ],
        )

    def test_upload_and_send_image_forwards_session_refs(self):
        uploaded = self.client.post(
            "/api/sessions/session-old/attachments",
            data={"connection_id": self.connection.connection_id},
            files={"file": ("shot.png", _png_bytes(), "image/png")},
        )

        self.assertEqual(uploaded.status_code, 201)
        attachment_id = uploaded.json()["attachment_id"]
        self.assertEqual(uploaded.json()["mime"], "image/png")
        downloaded = self.client.get(
            f"/api/sessions/session-old/attachments/{attachment_id}"
        )
        self.assertEqual(downloaded.status_code, 200)
        self.assertEqual(downloaded.headers["content-type"], "image/png")
        self.assertEqual(downloaded.content, _png_bytes())

        sent = self.client.post(
            "/api/sessions/session-old/inputs",
            json={
                "connection_id": self.connection.connection_id,
                "delivery_id": "delivery-image",
                "text": "[Image #1]",
                "artifact_refs": [attachment_id],
            },
        )

        self.assertEqual(sent.status_code, 200)
        self.assertEqual(
            self.sessions.calls[-1],
            (
                "accept_input",
                "session-old",
                "[Image #1]",
                {
                    "delivery_id": "delivery-image",
                    "source": "web",
                    "interrupt": False,
                    "artifact_refs": (attachment_id,),
                },
            ),
        )

    def test_delete_endpoints_require_a_live_human_connection(self):
        self.sessions.delete_agent = AsyncMock()
        self.sessions.dissolve_group = AsyncMock()
        for path in ("/api/agents/Ada", "/api/groups/team"):
            self.assertEqual(self.client.request("DELETE", path, json={"connection_id": "gone"}).status_code, 409)
        self.sessions.delete_agent.assert_not_awaited()
        self.sessions.dissolve_group.assert_not_awaited()
        body = {"connection_id": self.connection.connection_id}
        self.assertEqual(self.client.request("DELETE", "/api/agents/Ada", json=body).status_code, 204)
        self.assertEqual(self.client.request("DELETE", "/api/groups/team", json=body).status_code, 204)
        self.sessions.delete_agent.assert_awaited_once_with("Ada")
        self.sessions.dissolve_group.assert_awaited_once_with("team")

    def test_group_endpoints_check_human_input_and_map_known_failures(self):
        activity = datetime.now(UTC)
        record = GroupRecord("group-1", GroupCreated(group="开发组", members=["Ada", "Lin"]), {"Ada": "a", "Lin": "b"}, activity, False)

        async def create(*, name, members, favorite):
            if name == "taken":
                raise GroupNameTaken(f"项目内已有群：{name}")
            if "Nobody" in members:
                raise AgentNotFound("Nobody")
            return record

        async def get(group_id):
            if group_id != "group-1":
                raise GroupNotFound(group_id)
            return record

        groups = self.sessions.agent_groups = SimpleNamespace(
            list=AsyncMock(return_value=(record,)), create=AsyncMock(side_effect=create),
            member_names=AsyncMock(return_value=["Ada", "Lin"]),
            get=AsyncMock(side_effect=get), post=AsyncMock(), stop=AsyncMock(),
            view=AsyncMock(return_value={"group_id": "group-1", "messages": []}))
        connection = self.connection.connection_id
        self.assertEqual(self.client.get("/api/groups").json(), [{
            "group_id": "group-1", "name": "开发组", "members": ["Ada", "Lin"],
            "last_activity": activity.isoformat(), "favorite": False}])
        create_body = {"connection_id": connection, "name": "开发组"}
        self.assertEqual(self.client.post("/api/groups", json={**create_body, "members": ["Ada", "Lin"]}).status_code, 201)
        for members in (["Ada"], ["Ada", "Ada"], [f"m{index}" for index in range(7)]):
            self.assertEqual(self.client.post("/api/groups", json={**create_body, "members": members}).status_code, 422)
        self.assertEqual(self.client.post("/api/groups", json={
            **create_body, "name": "taken", "members": ["Ada", "Lin"]}).status_code, 409)
        self.assertEqual(self.client.post("/api/groups", json={
            **create_body, "members": ["Ada", "Nobody"]}).status_code, 404)

        def post(group_id="group-1", **body):
            return self.client.post(
                    f"/api/groups/{group_id}/messages", json={"connection_id": connection, "text": "大家好",
                                                               "delivery_id": "human-message", **body})
        self.assertEqual(post(mention=["Lin"]).status_code, 200)
        groups.post.assert_awaited_once_with("group-1", "大家好", ["Lin"], delivery_id="human-message")
        self.assertEqual(post(mention=["Elsewhere"]).status_code, 422)
        self.assertEqual(post(text="  ").status_code, 422)
        self.assertEqual(post("missing").status_code, 404)
        self.assertEqual(post(connection_id="gone").status_code, 409)
        self.assertEqual(groups.post.await_count, 1)

    def test_routine_fires_are_newest_first_and_point_at_the_delivered_fact(self):
        from konden.assistant.conversations import AssistantQueries
        from konden.assistant.host.session_store import SessionStore
        from konden.automation.once import SOURCE as AUTOMATION_SOURCE
        from konden.automation.routines import ROUTINE_DUE
        from konden.runtime import DomainFactCommitted, SqliteJournal
        from konden.runtime.events import DeliveryIdentity, EventDraft

        clock = RoutineClock(RoutineStore(Path(self._directory.name) / "routines.sqlite"))
        host = SimpleNamespace(routines=clock)
        self.sessions.routine_fires = partial(HostSupervisor.routine_fires, host)
        saved = clock.store.save(
            "cmd-routine", "session-old", routine_id=None, name="检查 PR",
            intent="看看有没有新评审。", schedule="@every 10m",
        )
        routine_id = saved["data"]["routine_id"]
        with patch("konden.automation.routines.datetime") as frozen:
            frozen.fromisoformat = datetime.fromisoformat
            frozen.now.return_value = datetime(2026, 10, 20, 10, 0, tzinfo=UTC)
            first = clock.store.fire(clock.store.list("session-old")[0])
            clock.store.delivered(first.fire_id)
            frozen.now.return_value = datetime(2026, 10, 20, 10, 10, tzinfo=UTC)
            second = clock.store.fire(clock.store.list("session-old")[0])

        async def record():
            store = SessionStore(Path(self._directory.name) / "sessions")
            await store.create("session-old")
            await SqliteJournal(store.require("session-old")).accept_delivery(EventDraft(
                event_id="routine-due-1",
                session_id="session-old",
                payload=DomainFactCommitted(ROUTINE_DUE, {
                    "routine_id": routine_id,
                    "name": "检查 PR",
                    "intent": "看看有没有新评审。",
                    "planned_at": first.planned_at.isoformat(),
                    "fired_at": first.fired_at.isoformat(),
                }, True),
                occurred_at=datetime(2026, 10, 20, 10, 0, tzinfo=UTC),
                delivery=DeliveryIdentity(AUTOMATION_SOURCE, first.fire_id),
            ))
            return store

        store = asyncio.run(record())
        channel = WebChannel(self.sessions, AssistantQueries(store, self.sessions),
                             AttachmentGateway(Path(self._directory.name)))
        with TestClient(create_web_app(
            channel, self.hub, workspaces=self.workspaces, models=self.models, model_llm=self.model_llm,
        )) as client:
            body = client.get(f"/api/sessions/session-old/routines/{routine_id}/fires").json()
            missing = client.get("/api/sessions/session-old/routines/missing/fires")
            other = client.get(f"/api/sessions/elsewhere/routines/{routine_id}/fires")
        self.assertEqual([item["fire_id"] for item in body], [second.fire_id, first.fire_id])
        self.assertGreater(body[0]["fired_at"], body[1]["fired_at"])
        self.assertIsNone(body[0]["delivered_at"])
        self.assertIsNone(body[0]["output_id"])
        self.assertEqual(body[1]["output_id"], "routine-due-1")
        self.assertIsNotNone(body[1]["delivered_at"])
        self.assertEqual(body[1]["planned_at"], first.planned_at.isoformat())
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(other.status_code, 404)

    def test_a_person_pauses_resumes_and_cancels_an_agents_routine_over_http(self):
        host = SimpleNamespace(routines=RoutineClock(RoutineStore(Path(self._directory.name) / "routines.sqlite")),
                               lifecycle=SimpleNamespace(is_deleted=AsyncMock(return_value=False)),
                               _emit_schedule_changed=AsyncMock())
        self.sessions.list_routines = partial(HostSupervisor.list_routines, host)
        self.sessions.set_routine_state_by_user = partial(HostSupervisor.set_routine_state_by_user, host)
        routine_id = host.routines.store.save("cmd-routine", "session-old", routine_id=None, name="检查 PR",
                                              intent="看看有没有新评审。", schedule="@every 10m")["data"]["routine_id"]
        url = f"/api/sessions/session-old/routines/{routine_id}/state"
        def put(state, connection_id=self.connection.connection_id):
            return self.client.put(
                    url, json={"connection_id": connection_id, "state": state})

        listed, = self.client.get("/api/sessions/session-old/routines").json()
        self.assertEqual((listed["name"], listed["schedule"], listed["state"]), ("检查 PR", "@every 10m", "active"))
        self.assertIsNotNone(listed["next_run"])
        paused, = put("paused_by_user").json()
        self.assertEqual((paused["state"], paused["next_run"]), ("paused_by_user", None))
        host._emit_schedule_changed.assert_awaited_with("session-old")
        self.assertEqual(put("active").json()[0]["state"], "active")
        self.assertEqual(put("paused").status_code, 422)
        self.assertEqual(put("deleted", connection_id="gone").status_code, 409)
        self.assertEqual(put("deleted").json(), [])
        self.assertEqual(put("active").status_code, 404)
        self.assertEqual(self.client.get("/api/sessions/session-old/routines").json(), [])

    def test_agent_roster_accepts_a_name_and_project_only(self):
        self.assertEqual(self.client.get("/api/agents").json(), [])
        created = self.client.post("/api/agents", json={
            "connection_id": self.connection.connection_id,
            "path": "C:/project",
            "name": "konden",
        })
        self.assertEqual(created.status_code, 201)
        body = created.json()
        self.assertEqual(body["name"], "konden")
        self.assertEqual(body["projects"], [{"name": "old", "workspace_id": "workspace-old", "directory": "C:/bots/old"}])
        self.assertEqual(body["status"], "waiting")
        self.assertNotIn("worktree", body)
        self.assertNotIn("branch", body)
        self.assertEqual(self.sessions.calls[0], ("create_agent", "konden", "C:/project", None))
        self.assertEqual(self.sessions.calls[1][0], "select")

        chosen = self.client.post("/api/agents", json={
            "connection_id": self.connection.connection_id,
            "name": "资料助手",
            "model": "vllm/research",
        })
        self.assertEqual(chosen.status_code, 201)
        self.assertIn(("create_agent", "资料助手", None, "vllm/research"), self.sessions.calls)

        self.assertEqual(self.client.post("/api/agents", json={
            "connection_id": self.connection.connection_id,
            "path": "C:/project",
            "name": "konden",
            "worktree": r"C:\nope",
        }).status_code, 422)
        padded = self.client.post("/api/agents", json={
            "connection_id": self.connection.connection_id,
            "path": "C:/project",
            "name": " konden",
        })
        self.assertEqual(padded.status_code, 422)
        self.assertIn("空白", json.dumps(padded.json(), ensure_ascii=False))
        taken = self.client.post("/api/agents", json={
            "connection_id": self.connection.connection_id,
            "path": "C:/project",
            "name": "taken",
        })
        self.assertEqual(taken.status_code, 409)
        self.assertIn("已有 Agent", taken.json()["detail"])
        missing_git = self.client.post("/api/agents", json={
            "connection_id": self.connection.connection_id,
            "path": "C:/project",
            "name": "nogit",
        })
        self.assertEqual(missing_git.status_code, 409)
        self.assertIn("Git", missing_git.json()["detail"])

    def test_roster_status_uses_existing_worker_and_wait_facts(self):
        def status(**overrides):
            facts = {"activity": "idle",
                         "control_approval": False, "waiting_for": (), "last_error": None}
            facts.update(overrides)
            return project_agent_status(**facts)

        self.assertEqual(status(activity="running"), "working")
        self.assertEqual(status(activity="running", control_approval=True), "working")
        self.assertEqual(status(control_approval=True), "control")
        self.assertEqual(status(waiting_for=("external_fact",)), "waiting")
        self.assertEqual(status(last_error="失败"), "waiting")
        self.assertEqual(status(), "idle")

    def test_rejected_upload_is_a_client_error(self):
        response = self.client.post(
            "/api/sessions/session-old/attachments",
            data={"connection_id": self.connection.connection_id},
            files={"file": ("shot.png", b"not an image", "image/png")},
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("detail", response.json())

    def test_directory_selection_only_returns_a_choice_without_registering_workspace(self):
        selected = Path(self._directory.name)
        for choice in (selected, None):
            with self.subTest(choice=choice), patch.object(
                web_app, "select_directory", return_value=choice
            ):
                response = self.client.post("/api/workspaces/select-directory")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                response.json(),
                {"directory": None if choice is None else {
                    "path": str(selected), "name": selected.name,
                }},
            )
            self.assertEqual(self.workspaces.workspaces, ())

    def test_invalid_inputs_and_expired_connections_return_client_errors(self):
        body = {"connection_id": self.connection.connection_id, "delivery_id": "input-1", "text": " "}
        self.assertEqual(self.client.post("/api/sessions/session-old/inputs", json=body).status_code, 422)
        body.update(connection_id="expired", text="hello")
        self.assertEqual(self.client.post("/api/sessions/session-old/inputs", json=body).status_code, 409)
        with patch("konden.channels.web.channel.select_file") as picker:
            self.assertEqual(self.client.post("/api/sessions/session-old/attachments/select",
                json={"connection_id": "expired"}).status_code, 409)
            picker.assert_not_called()
    def test_conflicting_input_is_409_but_unknown_input_failure_propagates(self):
        body = {"connection_id": self.connection.connection_id, "delivery_id": "input-1", "text": "hello"}
        message = "该消息编号已用于不同内容，请重新发送消息。"
        with patch.object(self.sessions, "accept_input", side_effect=InputConflict(message)):
            response = self.client.post("/api/sessions/session-old/inputs", json=body)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json(), {"detail": message})
        with patch.object(self.sessions, "accept_input", side_effect=ValueError("broken contract")), self.assertRaisesRegex(ValueError, "broken contract"):
            self.client.post("/api/sessions/session-old/inputs", json=body)

    def test_directory_picker_only_converts_known_desktop_unavailability(self):
        with patch.object(
            web_app, "select_directory",
            side_effect=DirectoryPickerUnavailable("当前 Python 未安装 Tcl/Tk"),
        ):
            response = self.client.post("/api/workspaces/select-directory")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"detail": "当前 Python 未安装 Tcl/Tk"})

        with patch.object(
            web_app, "select_directory", side_effect=ValueError("broken protocol")
        ), self.assertRaisesRegex(ValueError, "broken protocol"):
            self.client.post("/api/workspaces/select-directory")

    def test_inbox_returns_pending_control(self):
        response = self.client.get("/api/inbox")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [
            {
                "kind": "control",
                "session_id": "session-old",
                "workspace_id": "workspace-old",
                "label": "验证熊猫",
                "request_id": "req-1",
                "summary": "删除工作区",
                "risk": "high",
            },
        ])


class ReportWorkerFailuresTest(unittest.IsolatedAsyncioTestCase):
    async def test_compact_reader_failure_is_not_session_failed(self):
        host = SimpleNamespace(
            compact=SimpleNamespace(
                store=SimpleNamespace(
                    reader_job=lambda session_id: (
                        {"source": "chat"} if session_id == "compact-1" else None
                    )
                )
            )
        )
        pending = [
            WorkerFailed("compact-1", ProcessFailure("Boom", "reader died", "")),
            WorkerFailed("session-1", ProcessFailure("Dead", "worker died", "")),
        ]

        async def wait_failure():
            if pending:
                return pending.pop(0)
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

        host.wait_failure = wait_failure
        events = WebEventHub()
        queue = events.subscribe()
        task = asyncio.create_task(report_worker_failures(host, events))
        event = await asyncio.wait_for(queue.get(), timeout=1)
        self.assertEqual(event.name, "session_failed")
        self.assertEqual(event.data["session_id"], "session-1")
        self.assertIn("worker died", event.data["message"])
        self.assertTrue(queue.empty())
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        events.unsubscribe(queue)


def _png_bytes():
    buffer = BytesIO()
    Image.new("RGB", (8, 8), "red").save(buffer, format="PNG")
    return buffer.getvalue()
