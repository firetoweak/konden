"""Protect external CLI daemon supervision, namespace isolation, event workers, and dream archiving."""
import asyncio
from datetime import UTC, datetime, timedelta
import json
import sys
import threading
from unittest.mock import AsyncMock, Mock

from fastapi.testclient import TestClient
import pytest

from konden.assistant.attachments import AttachmentStore
from konden.assistant.experience import ExperienceQuery, completed, read_experience
from konden.assistant.host.event_workers import (
    EventWorkerCapacityError,
    EventWorkerStore,
    is_event_worker,
)
from konden.assistant.host.session_store import SessionStore
from konden.assistant.main import open_main_session
from konden.assistant.personal_memory import personal_memory_store
from konden.channels.web import create_app
from konden.config import AssistantConfig
from konden.events.ingress import EventIngress, SessionInfo
from konden.events.supervisor import AdapterSpec, ManagedCliAdapter, load_adapter_specs
from konden.events.types import PollResult, SourceUnavailable, parse_external_event
from konden.paths import KondenHome
from tests.assistant.test_fork import assignment, result
from tests.assistant.test_session_commands_process import action


def test_parse_external_event_enforces_namespace_and_rejects_privilege_fields():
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

    # P1-3: 禁止跨来源伪造 source_key 或使用通配符。
    for bad_source_key in ("github:owner/repo", "mail:agently", "crm:", "crm:*", "crm:prod*"):
        with pytest.raises(ValueError):
            parse_external_event({**valid, "source_key": bad_source_key})

    # 禁止携带调度或抢占字段。
    for bad_key, bad_val in (("target", "main"), ("urgent", True), ("preempt", True)):
        with pytest.raises(ValueError):
            parse_external_event({**valid, bad_key: bad_val})
        with pytest.raises(ValueError):
            parse_external_event({**valid, "fields": {**valid["fields"], bad_key: bad_val}})

    # P2-1: 只有直属 main/evt-* 才是冷启动事件分身，其下级子分身不是。
    assert is_event_worker("main/evt-abc123")
    assert not is_event_worker("main/evt-")
    assert not is_event_worker("main/evt-abc123/cmd_child")
    assert not is_event_worker("main/cmd_normal")


def test_same_event_id_from_different_sources_and_builtin_cursor_isolation(tmp_path):
    """P1-2 & P1-3: 不同 source_key 共用 event_id 不丢事件；Push 禁止冒充内置源且绝不污染游标。"""
    async def run():
        delivered = []

        async def deliver(session_id, fact):
            delivered.append((session_id, fact))

        async def describe(session_id):
            return SessionInfo("main", False) if session_id == "main" else None

        github_mock = Mock()
        github_mock.readiness = AsyncMock(return_value={"source": "github", "ready": True, "status": "ready", "message": None})
        github_mock.poll = AsyncMock(return_value=PollResult((), {"responses": {"pulls": "etag-1"}}))

        ingress = EventIngress(tmp_path, deliver, describe, github=github_mock)
        assert (await ingress.subscribe("s-gh", "main", {"source": "github", "repo": "org/repo"}))["ok"]
        assert (await ingress.subscribe("s-crm", "main", {"source": "crm"}))["ok"]

        # Push 禁止冒充内置 github/mail 来源。
        for builtin_source, builtin_key in (("github", "github:org/repo"), ("mail", "mail:agently")):
            with pytest.raises(ValueError):
                await ingress.push({
                    "source": builtin_source, "source_key": builtin_key, "event_id": "forged",
                    "kind": "opened", "occurred_at": (datetime.now(UTC) + timedelta(seconds=1)).isoformat(),
                    "fields": {}, "payload": {},
                })

        # 两个不同来源使用相同 event_id="42"，两者均必须送达且互不吞丢。
        now = (datetime.now(UTC) + timedelta(seconds=1)).isoformat()
        ack_a = await ingress.push({
            "source": "crm", "source_key": "crm:a", "event_id": "42",
            "kind": "deal.updated", "occurred_at": now, "fields": {"org": "a"}, "payload": {},
        })
        ack_b = await ingress.push({
            "source": "crm", "source_key": "crm:b", "event_id": "42",
            "kind": "deal.updated", "occurred_at": now, "fields": {"org": "b"}, "payload": {},
        })
        assert ack_a["ok"] and not ack_a["duplicate"]
        assert ack_b["ok"] and not ack_b["duplicate"]
        assert len(delivered) == 2
        assert {fact["data"]["source_key"] for _, fact in delivered} == {"crm:a", "crm:b"}
        assert len({fact["delivery_id"] for _, fact in delivered}) == 2

        # 通用外部事件接纳绝不写 source_cursors，GitHub 原有轮询游标完整不受影响。
        assert ingress.store.cursor("crm:a") is None
        assert ingress.store.poll_cursor("github:org/repo") == {"responses": {"pulls": "etag-1"}}

    asyncio.run(run())


def test_managed_cli_adapter_lifecycle_stderr_drain_ack_and_unauthorized_block(tmp_path):
    """覆盖外挂 CLI 守护协议、大流量 stderr 不阻塞死锁（P2-3）、先落库后 ACK 与授权失效阻断。"""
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

# 连续向 stderr 输出超过 160KB 日志，验证不会填满 OS 管道阻塞事件和 ACK。
for _ in range(160):
    sys.stderr.write("x" * 1024 + "\\n")
sys.stderr.flush()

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
            for _ in range(40):
                if ack_file.exists() and "om_1001" in ack_file.read_text(encoding="utf-8"):
                    break
                await asyncio.sleep(0.05)
            assert "om_1001" in ack_file.read_text(encoding="utf-8")
            assert len(delivered) == 1
            assert delivered[0][1]["data"]["payload"]["text"] == "hello from feishu cli"

            unsub = await ingress.unsubscribe("main", sub["data"]["subscription_id"], command_id="c2")
            assert unsub["ok"]
            for _ in range(40):
                if shutdown_file.exists():
                    break
                await asyncio.sleep(0.05)
            assert shutdown_file.exists()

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
        sub = asyncio.run(app.state.main._host.subscriptions.ingress.create_by_user("main", {
            "source": "crm", "kinds": ["lead.created"], "filters": {"tier": "enterprise"},
            "note": "关注大客户线索",
        }))
        assert sub["ok"], sub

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
        assert client.post("/api/internal/events", json=event_body).status_code == 403
        assert client.post(
            "/api/internal/events", json=event_body, headers={"Authorization": "Bearer wrong"},
        ).status_code == 403

        token = (home.state_root / "event_push_token").read_text(encoding="utf-8").strip()
        pushed = client.post(
            "/api/internal/events", json=event_body, headers={"Authorization": f"Bearer {token}"},
        )
        assert pushed.status_code == 200 and pushed.json()["ack"] == "lead-900"

        assert llm.chat.await_count == 0
        snap = client.get("/api/conversation", headers={"x-konden": "1"}).json()
        assert len(snap["inbox"]) == 1
        item_id = snap["inbox"][0]["id"]

        dismissed = client.post("/api/inbox/dismiss", json={"delivery_id": item_id}, headers={"x-konden": "1"})
        assert dismissed.status_code == 200 and dismissed.json()["dismissed"] is True
        assert client.get("/api/conversation", headers={"x-konden": "1"}).json()["inbox"] == []
        assert llm.chat.await_count == 0

        event_body2 = {**event_body, "event_id": "lead-901"}
        assert client.post(
            "/api/internal/events", json=event_body2, headers={"Authorization": f"Bearer {token}"},
        ).status_code == 200
        snap2 = client.get("/api/conversation", headers={"x-konden": "1"}).json()
        assert len(snap2["inbox"]) == 1
        flushed = client.post("/api/inbox/flush", json={}, headers={"x-konden": "1"})
        assert flushed.status_code == 200 and flushed.json()["released"] == 1


def test_event_worker_creation_interruption_reuses_reserved_identity(tmp_path):
    """P1-4: 路由预占后建 Session 前中断，或建 Session 后投递重试，均沿原分身身份幂等收口。"""
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        llm.chat.return_value = action("rest")
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        async with open_main_session(home, config, Mock()) as main:
            host = main._host
            # 方向 1：已预占 worker_routes 但 Session 尚未创建时中断，重试必须沿用同一 session_id。
            reserved_id, created = host.event_workers.reserve_or_get(
                route_key="sub-1:acct:7", subscription_id="sub-1", group_key="acct:7", max_active=4,
            )
            assert created and not host.store.path(reserved_id).parent.exists()
            actual_id = await host.deliver_to_event_worker(
                "sub-1", "acct:7", task="评估", cwd=None,
                fact_type="event.received", data={"source": "crm", "fields": {"id": 7}},
                source="events", delivery_id="evd-7",
            )
            assert actual_id == reserved_id
            assert host.store.path(reserved_id).parent.is_dir()

            # 方向 2：Session 已创建并提交首条事件，若投递回执丢失后重放同一 delivery_id，仍沿用原分身不重复建。
            replayed_id = await host.deliver_to_event_worker(
                "sub-1", "acct:7", task="评估", cwd=None,
                fact_type="event.received", data={"source": "crm", "fields": {"id": 7}},
                source="events", delivery_id="evd-7",
            )
            assert replayed_id == reserved_id
            assert len(host.event_workers.active_workers()) == 1
            await host.workers.wait_idle(reserved_id)

        # 验证整个数据根下只创建了一个事件分身，没有幽灵副本。
        identities = await SessionStore(home.runtime_sessions_root).identities()
        assert [s for s in identities if is_event_worker(s)] == [reserved_id]

    asyncio.run(asyncio.wait_for(run(), timeout=30))


def test_event_worker_cold_start_reuse_cap_dream_archive_restart_and_experience_lookup(tmp_path, monkeypatch):
    """完整验证冷启动、group_key 复用、并发上限、内我建议主线归档、重启跳过扫描、归档拒信与 read_experience 回查。"""
    monkeypatch.setenv("KONDEN_MAX_EVENT_WORKERS", "1")

    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        worker_prompts: list[str] = []
        worker_turns = asyncio.Event()
        second_turn = asyncio.Event()
        third_turn = asyncio.Event()
        dream_archived = asyncio.Event()

        async def chat(messages, model, tools, **kwargs):
            text = str(messages)
            if '{"fact": "dream.review"' in text:
                review = next(
                    json.loads(m["content"])["data"] for m in messages
                    if isinstance(m.get("content"), str) and m["content"].startswith('{"fact": "dream.review"')
                )
                evt = next(s["session"] for s in review["sessions"] if s.get("event_worker"))
                if "MESSAGE_ACCEPTED" not in text:
                    return action("send", target="main", text=f"建议归档 {evt}")
                dream_archived.set()
                return action("rest")
            if assignment(messages):
                worker_prompts.append(text)
                if len(worker_prompts) == 1:
                    worker_turns.set()
                elif len(worker_prompts) == 2:
                    second_turn.set()
                elif len(worker_prompts) == 3:
                    third_turn.set()
                return action("rest")
            if "建议归档" in text:
                if "SESSION_ARCHIVED" not in text:
                    return action("archive_session", session=worker_id, reason="线索评估已完结")
                return action("rest")
            return result("send_message", recipient="user", text="架构讨论回复")

        llm.chat.side_effect = chat
        async with open_main_session(home, config, Mock()) as main:
            await main.send("主线机密架构代号-OMEGA", delivery_id="m1")
            await main.wait_idle()

            sub = await main._host.subscriptions.ingress.create_by_user("main", {
                "source": "crm", "target": "worker", "note": "独立评估新线索",
            })
            assert sub["ok"]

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

            await main.push_external_event({
                "source": "crm", "source_key": "crm:prod", "event_id": "ev-2",
                "kind": "lead.updated", "occurred_at": (datetime.now(UTC) + timedelta(seconds=2)).isoformat(),
                "group_key": "account:42", "fields": {"company": "Alpha"}, "payload": {"note": "second"},
            })
            await asyncio.wait_for(second_turn.wait(), timeout=20)
            assert len(main._host.event_workers.active_workers()) == 1

            with pytest.raises(EventWorkerCapacityError):
                await main._host.deliver_to_event_worker(
                    sub["data"]["subscription_id"], "account:99",
                    task="overflow", cwd=None, fact_type="event.received",
                    data={"source": "crm"}, source="events", delivery_id="ev-overflow",
                )

            await main._host.workers.wait_idle(worker_id)
            await main.dreams.request("dream-clean")
            await asyncio.wait_for(dream_archived.wait(), timeout=20)
            for sid in list(main._host.workers.live):
                if sid == "self":
                    await main._host.workers.wait_idle(sid)

            await main.wait_idle()
            assert main._host.event_workers.is_archived(worker_id)
            assert main._host.event_workers.active_workers() == []
            # P2-2: 归档后 address() 不再允许普通 send 唤醒该分身。
            assert not main._host.address(worker_id)

        # 真正重启 Host：已归档分身不被恢复唤醒；原 Journal 可通过 read_experience 回查；
        # 同 group_key 新事件会派生全新分身。
        async with open_main_session(home, config, Mock()) as main:
            await main.wait_idle()
            assert worker_id not in main._host.workers.live
            assert main._host.is_archived(worker_id)

            store = SessionStore(home.runtime_sessions_root)
            history = await read_experience(
                store, personal_memory_store(home), ExperienceQuery(session=worker_id, query="Alpha"),
            )
            assert history["ok"] and history["data"]["records"]
            assert any("Alpha" in rec["text"] for rec in history["data"]["records"])

            await main.push_external_event({
                "source": "crm", "source_key": "crm:prod", "event_id": "ev-3",
                "kind": "lead.reopened", "occurred_at": (datetime.now(UTC) + timedelta(seconds=3)).isoformat(),
                "group_key": "account:42", "fields": {"company": "Alpha-v2"}, "payload": {"note": "reopened"},
            })
            await asyncio.wait_for(third_turn.wait(), timeout=20)
            new_active = main._host.event_workers.active_workers()
            assert len(new_active) == 1
            new_worker_id = new_active[0]["session_id"]
            assert new_worker_id != worker_id
            assert "first" not in worker_prompts[2] and "Alpha-v2" in worker_prompts[2]
            await main._host.workers.wait_idle(new_worker_id)

        store = SessionStore(home.runtime_sessions_root)
        dreams = [s for s in await store.identities() if s == "self"]
        assert dreams and completed(await store.journal(dreams[0]).snapshot(dreams[0]))
        assert EventWorkerStore(home.state_root / "event_workers.sqlite").is_archived(worker_id)

    asyncio.run(asyncio.wait_for(run(), timeout=50))


def test_concurrent_push_does_not_redeliver_while_waiting_for_receipt(tmp_path):
    async def run():
        received = []
        entered = asyncio.Event()
        resume = asyncio.Event()

        async def deliver(target, fact):
            received.append(fact["data"]["event_id"])
            if len(received) == 1:
                entered.set()
                await resume.wait()

        ingress = EventIngress(tmp_path, deliver, AsyncMock(return_value=SessionInfo("main", False)))
        assert (await ingress.subscribe("s", "main", {"source": "crm"}))["ok"]
        event = {"source": "crm", "source_key": "crm:a", "kind": "update", "occurred_at": "2099-01-01T00:00:00Z"}
        first = asyncio.create_task(ingress.push(dict(event, event_id="one")))
        await entered.wait()
        second = asyncio.create_task(ingress.push(dict(event, event_id="two")))
        await asyncio.sleep(0)
        resume.set()
        await asyncio.gather(first, second)
        assert received == ["one", "two"]

    asyncio.run(asyncio.wait_for(run(), timeout=5))


@pytest.mark.parametrize("pairs", [
    [("crm:a", "b:c"), ("crm:a:b", "c")],
    [("crm:a", "42"), ("crm:b", "42")],
])
def test_distinct_events_keep_separate_pending_batches_and_worker_groups(tmp_path, pairs):
    async def run():
        deliver = AsyncMock()
        ingress = EventIngress(tmp_path, deliver, AsyncMock(return_value=SessionInfo("main", False)))
        assert (await ingress.subscribe("s", "main", {
            "source": "crm", "target": "worker", "group_mode": "per_event",
        }))["ok"]
        for key, identity in pairs:
            event = parse_external_event({
                "source": "crm", "source_key": key, "event_id": identity,
                "kind": "update", "occurred_at": "2099-01-01T00:00:00Z",
            })
            assert await ingress.accept(event)
            assert not await ingress.accept(event)
        await ingress.deliver_pending()
        assert len({call.args[1]["group_key"] for call in deliver.await_args_list}) == 2

    asyncio.run(run())


def test_cli_oversized_line_is_a_source_protocol_error():
    adapter = ManagedCliAdapter(AdapterSpec("crm", (sys.executable, "-c", "print('x' * 70000)"), "CRM"))
    with pytest.raises(SourceUnavailable) as error:
        asyncio.run(adapter.stream(AsyncMock()))
    assert error.value.kind == "protocol" and not error.value.retry


def test_archive_rejects_inflight_send_but_preserves_prior_receipt(tmp_path, monkeypatch):
    async def run():
        llm = AsyncMock()
        llm.chat.return_value = action("rest")
        home = KondenHome(tmp_path)
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        async with open_main_session(home, config, Mock(), workspace=tmp_path) as main:
            host = main._host
            target = await host.deliver_to_event_worker(
                "sub", "lead", task="review", cwd=None, fact_type="event.received",
                data={"source": "crm"}, source="events", delivery_id="lead-1",
            )
            await host.workers.wait_idle(target)
            args = {"target": target, "text": "report"}
            assert (await host._deliver("main", "sent", "send", args))["ok"]
            await host.workers.wait_idle(target)

            (tmp_path / "file.txt").write_text("report")
            loop = asyncio.get_running_loop()
            copied = asyncio.Event()
            resume = threading.Event()
            snapshot = AttachmentStore.snapshot_output

            def pause_after_copy(store, root, path):
                result = snapshot(store, root, path)
                loop.call_soon_threadsafe(copied.set)
                assert resume.wait(10)
                return result

            monkeypatch.setattr(AttachmentStore, "snapshot_output", pause_after_copy)
            late = asyncio.create_task(host._deliver("main", "late", "send", dict(args, path="file.txt")))
            try:
                await asyncio.wait_for(copied.wait(), timeout=5)
                assert (await host.archive_session(target, reason="done", actor="main"))["ok"]
            finally:
                resume.set()
            assert (await late)["code"] == "INVALID_TARGET"
            assert (await host._deliver("main", "sent", "send", args, recovering=True))["ok"]
            events = await host.store.journal(target).snapshot(target)
            assert all(not e.delivery or e.delivery.delivery_id != "late" for e in events)

    asyncio.run(asyncio.wait_for(run(), timeout=30))
