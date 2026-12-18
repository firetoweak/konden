"""Protect external CLI daemon supervision, localhost push, event workers, and dream archiving."""
import asyncio
from datetime import UTC, datetime, timedelta
import json
import sys
from unittest.mock import AsyncMock, Mock

from fastapi.testclient import TestClient
import pytest

from konden.assistant.experience import completed
from konden.assistant.host.event_workers import (
    EventWorkerCapacityError,
    is_event_worker,
)
from konden.assistant.host.session_store import SessionStore
from konden.assistant.main import open_main_session
from konden.channels.web import create_app
from konden.config import AssistantConfig
from konden.events.ingress import EventIngress, SessionInfo
from konden.events.supervisor import AdapterSpec, ManagedCliAdapter, load_adapter_specs
from konden.events.types import parse_external_event
from konden.paths import KondenHome
from tests.assistant.test_fork import assignment, result
from tests.assistant.test_session_commands_process import action


def test_parse_external_event_rejects_scheduling_and_privilege_fields():
    valid = {
        "source": "crm",
        "source_key": "crm:prod",
        "event_id": "deal-42",
        "kind": "deal.won",
        "occurred_at": datetime.now(UTC).isoformat(),
        "group_key": "deal:42",
        "fields": {"stage": "closed_won", "owner": "alice"},
        "payload": {"amount": 9900},
    }
    parsed = parse_external_event(valid)
    assert parsed.source == "crm" and parsed.group_key == "deal:42"

    for bad_key, bad_val in (("target", "main"), ("urgent", True), ("preempt", True)):
        with pytest.raises(ValueError):
            parse_external_event({**valid, bad_key: bad_val})
        with pytest.raises(ValueError):
            parse_external_event({**valid, "fields": {**valid["fields"], bad_key: bad_val}})


def test_managed_cli_adapter_lifecycle_ack_and_unauthorized_block(tmp_path):
    script = tmp_path / "mock_feishu_cli.py"
    ack_file = tmp_path / "acks.jsonl"
    shutdown_file = tmp_path / "shutdown.flag"
    mode_file = tmp_path / "mode.txt"
    mode_file.write_text("normal", encoding="utf-8")
    script.write_text(
        """
import json, pathlib, sys
from datetime import UTC, datetime, timedelta

mode = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8").strip()
ack_file = pathlib.Path(sys.argv[2])
shutdown_file = pathlib.Path(sys.argv[3])

print(json.dumps({"type": "ready", "source": "feishu", "filter_fields": ["chat_id"]}), flush=True)
if mode == "unauthorized":
    print(json.dumps({"type": "status", "state": "unauthorized", "message": "飞书登录已过期"}), flush=True)
    sys.exit(0)

event = {
    "source": "feishu",
    "source_key": "feishu:bot1",
    "event_id": "om_1001",
    "kind": "message.received",
    "occurred_at": (datetime.now(UTC) + timedelta(seconds=1)).isoformat(),
    "group_key": "chat:oc_9",
    "fields": {"chat_id": "oc_9", "sender": "bob"},
    "payload": {"text": "hello from feishu cli"},
}
print(json.dumps({"type": "event", "event": event}), flush=True)
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("type") == "ack":
        with ack_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(msg) + "\\n")
    elif msg.get("type") == "shutdown":
        shutdown_file.write_text("ok", encoding="utf-8")
        break
""",
        encoding="utf-8",
    )

    adapters_cfg = {
        "adapters": {
            "feishu": {
                "command": [sys.executable, str(script), str(mode_file), str(ack_file), str(shutdown_file)],
                "label": "飞书外挂 CLI",
                "filter_fields": ["chat_id"],
            }
        }
    }
    (tmp_path / "event_adapters.json").write_text(json.dumps(adapters_cfg), encoding="utf-8")
    specs = load_adapter_specs(tmp_path)
    assert "feishu" in specs and isinstance(specs["feishu"], AdapterSpec)

    async def run():
        delivered = []
        got = asyncio.Event()

        async def deliver(session_id, fact):
            delivered.append((session_id, fact))
            got.set()

        async def describe(session_id):
            return SessionInfo("main", False) if session_id == "main" else None

        ingress = EventIngress(
            tmp_path, deliver, describe,
            cli_adapters={"feishu": ManagedCliAdapter(specs["feishu"])},
        )
        runner = asyncio.create_task(ingress.run())
        try:
            sub = await ingress.subscribe("c1", "main", {
                "source": "feishu", "filters": {"chat_id": "oc_9"}, "note": "关注飞书群",
            })
            assert sub["ok"], sub
            await asyncio.wait_for(got.wait(), timeout=15)
            # 确认子进程收到持久化后的 ack。
            for _ in range(40):
                if ack_file.exists() and "om_1001" in ack_file.read_text(encoding="utf-8"):
                    break
                await asyncio.sleep(0.05)
            assert "om_1001" in ack_file.read_text(encoding="utf-8")
            assert len(delivered) == 1
            assert delivered[0][1]["data"]["payload"]["text"] == "hello from feishu cli"

            # 取消订阅后，守护进程收到 shutdown 并退出。
            unsub = await ingress.unsubscribe("main", sub["data"]["subscription_id"], command_id="c2")
            assert unsub["ok"]
            for _ in range(40):
                if shutdown_file.exists():
                    break
                await asyncio.sleep(0.05)
            assert shutdown_file.exists()

            # 模拟授权失效：适配器报告 unauthorized，停止重启并在状态中可见。
            mode_file.write_text("unauthorized", encoding="utf-8")
            sub2 = await ingress.subscribe("c3", "main", {"source": "feishu", "note": "再次监听"})
            assert sub2["ok"]
            for _ in range(40):
                state = ingress.store.source_state("feishu:*")
                if state.get("error_kind") == "unauthorized":
                    break
                await asyncio.sleep(0.05)
            assert ingress.store.source_state("feishu:*")["error_kind"] == "unauthorized"
            assert "cli:feishu" in ingress._blocked
        finally:
            runner.cancel()
            with pytest.raises(asyncio.CancelledError):
                await runner

    asyncio.run(asyncio.wait_for(run(), timeout=30))


def test_localhost_push_crm_and_web_inbox_controls(tmp_path):
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "index.html").write_text("<!doctype html><html></html>", encoding="utf-8")
    home = KondenHome(tmp_path / "home")
    llm = AsyncMock()
    llm.chat.return_value = result("send_message", recipient="user", text="已处理")
    config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
    app = create_app(home, config, assets)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        # 注册一个完全未知的 CRM 来源订阅（零内核代码改动）。
        sub = asyncio.run(app.state.main._host.subscriptions.ingress.create_by_user("main", {
            "source": "crm", "kinds": ["lead.created"], "filters": {"tier": "enterprise"},
            "note": "关注大客户线索",
        }))
        assert sub["ok"], sub

        # 先激活 Web 静默窗并传入只读打字信号，使后续 normal 推送进入 Pending Inbox。
        conv = client.get("/api/conversation", headers={"x-konden": "1", "x-konden-typing": "1"})
        assert conv.status_code == 200

        event_body = {
            "source": "crm",
            "source_key": "crm:hubspot",
            "event_id": "lead-900",
            "kind": "lead.created",
            "occurred_at": (datetime.now(UTC) + timedelta(seconds=1)).isoformat(),
            "fields": {"tier": "enterprise", "company": "Acme"},
            "payload": {"contact": "ceo@acme.test"},
        }
        # 缺少或错误的 Bearer token 被拒绝。
        assert client.post("/api/internal/events", json=event_body).status_code == 403
        assert client.post(
            "/api/internal/events", json=event_body, headers={"Authorization": "Bearer wrong"},
        ).status_code == 403

        token = (home.state_root / "event_push_token").read_text(encoding="utf-8").strip()
        pushed = client.post(
            "/api/internal/events", json=event_body, headers={"Authorization": f"Bearer {token}"},
        )
        assert pushed.status_code == 200 and pushed.json()["ack"] == "lead-900"

        # 确认事件静静待在前端收件箱，未唤醒主线。
        assert llm.chat.await_count == 0
        snap = client.get("/api/conversation", headers={"x-konden": "1"}).json()
        assert len(snap["inbox"]) == 1
        item_id = snap["inbox"][0]["id"]

        # 前端直接忽略，零模型调用。
        dismissed = client.post("/api/inbox/dismiss", json={"delivery_id": item_id}, headers={"x-konden": "1"})
        assert dismissed.status_code == 200 and dismissed.json()["dismissed"] is True
        assert client.get("/api/conversation", headers={"x-konden": "1"}).json()["inbox"] == []
        assert llm.chat.await_count == 0

        # 再推一条并点击“交给主线”立即放行。
        event_body2 = {**event_body, "event_id": "lead-901"}
        assert client.post(
            "/api/internal/events", json=event_body2, headers={"Authorization": f"Bearer {token}"},
        ).status_code == 200
        snap2 = client.get("/api/conversation", headers={"x-konden": "1"}).json()
        assert len(snap2["inbox"]) == 1
        flushed = client.post("/api/inbox/flush", json={}, headers={"x-konden": "1"})
        assert flushed.status_code == 200 and flushed.json()["released"] == 1


def test_event_worker_cold_start_reuse_cap_and_dream_archive(tmp_path, monkeypatch):
    monkeypatch.setenv("KONDEN_MAX_EVENT_WORKERS", "1")

    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        worker_prompts: list[str] = []
        worker_turns = asyncio.Event()
        second_turn = asyncio.Event()
        dream_archived = asyncio.Event()

        async def chat(messages, model, tools, **kwargs):
            text = str(messages)
            if '{"fact": "dream.review"' in text:
                review = next(
                    json.loads(m["content"])["data"] for m in messages
                    if isinstance(m.get("content"), str) and m["content"].startswith('{"fact": "dream.review"')
                )
                evt = next(s["session"] for s in review["sessions"] if s.get("event_worker"))
                if "SESSION_ARCHIVED" not in text:
                    return action("archive_session", session=evt, reason="PR 评审已完结")
                dream_archived.set()
                return action("rest")
            if assignment(messages):
                worker_prompts.append(text)
                if len(worker_prompts) == 1:
                    worker_turns.set()
                elif len(worker_prompts) == 2:
                    second_turn.set()
                return action("rest")
            if "现在梦游" in text:
                return result("start_dream")
            return result("send_message", recipient="user", text="架构讨论回复")

        llm.chat.side_effect = chat
        async with open_main_session(home, config, Mock()) as main:
            # 先在主线聊一段秘密架构关键词，验证事件分身冷启动不会看到它。
            await main.send("主线机密架构代号-OMEGA", delivery_id="m1")
            await main.wait_idle()

            sub = await main._host.subscriptions.ingress.create_by_user("main", {
                "source": "crm", "target": "worker", "note": "独立评估新线索",
            })
            assert sub["ok"]

            # 第 1 条事件：创建干净的 main/evt-* 分身。
            await main.push_external_event({
                "source": "crm", "source_key": "crm:prod", "event_id": "ev-1",
                "kind": "lead.created", "occurred_at": (datetime.now(UTC) + timedelta(seconds=1)).isoformat(),
                "group_key": "account:42", "fields": {"company": "Alpha"}, "payload": {"note": "first"},
            })
            await asyncio.wait_for(worker_turns.wait(), timeout=20)

            active = main._host.event_workers.active_workers()
            assert len(active) == 1
            worker_id = active[0]["session_id"]
            assert is_event_worker(worker_id)
            assert "主线机密架构代号-OMEGA" not in worker_prompts[0]
            assert "Alpha" in worker_prompts[0]

            # 第 2 条同 group_key 事件：复用同一分身。
            await main.push_external_event({
                "source": "crm", "source_key": "crm:prod", "event_id": "ev-2",
                "kind": "lead.updated", "occurred_at": (datetime.now(UTC) + timedelta(seconds=2)).isoformat(),
                "group_key": "account:42", "fields": {"company": "Alpha"}, "payload": {"note": "second"},
            })
            await asyncio.wait_for(second_turn.wait(), timeout=20)
            assert len(main._host.event_workers.active_workers()) == 1

            # 超过并发上限（KONDEN_MAX_EVENT_WORKERS=1）时拒绝新建第二个分身。
            with pytest.raises(EventWorkerCapacityError):
                await main._host.deliver_to_event_worker(
                    sub["data"]["subscription_id"], "account:99",
                    task="overflow", cwd=None, fact_type="event.received",
                    data={"source": "crm"}, source="events", delivery_id="ev-overflow",
                )

            # 等待事件分身空闲后发起梦游，由梦游调用 archive_session 归档它。
            await main._host.workers.wait_idle(worker_id)
            await main.dreams.request("dream-clean")
            await asyncio.wait_for(dream_archived.wait(), timeout=20)
            for sid in list(main._host.workers.live):
                if sid.startswith("dream/"):
                    await main._host.workers.wait_idle(sid)

            assert main._host.event_workers.is_archived(worker_id)
            assert main._host.event_workers.active_workers() == []

        # 重启 Host：已归档的事件分身不再被恢复唤醒，但原 Journal 仍在且可回查。
        store = SessionStore(home.runtime_sessions_root)
        assert store.path(worker_id).is_file()
        dreams = [s for s in await store.identities() if s.startswith("dream/")]
        assert dreams and completed(await store.journal(dreams[0]).snapshot(dreams[0]))

    asyncio.run(asyncio.wait_for(run(), timeout=45))
