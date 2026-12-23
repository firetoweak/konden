"""Protect external CLI daemon supervision, namespace isolation, and push delivery."""
import asyncio
from datetime import UTC, datetime, timedelta
import json
import sys
from unittest.mock import AsyncMock, Mock

from fastapi.testclient import TestClient
import pytest

from konden.channels.web import create_app
from konden.config import AssistantConfig
from konden.events.ingress import EventIngress, SessionInfo
from konden.events.supervisor import AdapterSpec, ManagedCliAdapter, load_adapter_specs
from konden.events.types import PollResult, SourceUnavailable, parse_external_event
from konden.paths import KondenHome
from tests.assistant.test_fork import result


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
        ingress.changed.clear()
        second = asyncio.create_task(ingress.push(dict(event, event_id="two")))
        # Both events must be staged before the first receipt is released.
        await ingress.changed.wait()
        assert not second.done()
        assert received == ["one"]
        resume.set()
        await asyncio.gather(first, second)
        assert received == ["one", "two"]

    asyncio.run(asyncio.wait_for(run(), timeout=30))


@pytest.mark.parametrize("pairs", [
    [("crm:a", "b:c"), ("crm:a:b", "c")],
    [("crm:a", "42"), ("crm:b", "42")],
])
def test_distinct_events_keep_separate_pending_batches(tmp_path, pairs):
    async def run():
        deliver = AsyncMock()
        ingress = EventIngress(tmp_path, deliver, AsyncMock(return_value=SessionInfo("main", False)))
        assert (await ingress.subscribe("s", "main", {
            "source": "crm",
        }))["ok"]
        for key, identity in pairs:
            event = parse_external_event({
                "source": "crm", "source_key": key, "event_id": identity,
                "kind": "update", "occurred_at": "2099-01-01T00:00:00Z",
            })
            assert await ingress.accept(event)
            assert not await ingress.accept(event)
        await ingress.deliver_pending()
        assert len({call.args[1]["delivery_id"] for call in deliver.await_args_list}) == 2

    asyncio.run(run())


def test_cli_oversized_line_is_a_source_protocol_error():
    adapter = ManagedCliAdapter(AdapterSpec("crm", (sys.executable, "-c", "print('x' * 70000)"), "CRM"))
    with pytest.raises(SourceUnavailable) as error:
        asyncio.run(adapter.stream(AsyncMock()))
    assert error.value.kind == "protocol" and not error.value.retry


def test_connector_config_takes_effect_without_restart_and_a_broken_file_never_blocks_startup(tmp_path):
    config = tmp_path / "event_adapters.json"
    script = tmp_path / "chat.py"
    script.write_text("""
import json, sys
from datetime import UTC, datetime, timedelta
print(json.dumps({"type": "ready", "source": "chat"}), flush=True)
print(json.dumps({"type": "event", "event": {
    "source": "chat", "source_key": "chat:a", "event_id": sys.argv[1], "kind": "message.received",
    "occurred_at": (datetime.now(UTC) + timedelta(seconds=1)).isoformat()}}), flush=True)
sys.stdin.read()
""", encoding="utf-8")

    def write(identity):
        config.write_text(json.dumps({"adapters": {"chat": {
            "command": [sys.executable, str(script), identity]}}}), encoding="utf-8")

    async def run():
        received = asyncio.Queue()

        async def deliver(_, fact):
            received.put_nowait(fact["data"]["event_id"])

        config.write_text("{ broken", encoding="utf-8")
        ingress = EventIngress(tmp_path, deliver, AsyncMock(return_value=SessionInfo("main", False)))
        runner = asyncio.create_task(ingress.run())
        try:
            refused = await ingress.subscribe("c1", "main", {"source": "chat"})
            assert refused["code"] == "SOURCE_UNAVAILABLE" and "接入配置无法读取" in refused["error"]
            listed = await ingress.list("main")
            assert listed["data"]["adapters_file"] == str(config) and listed["data"]["adapters_error"]

            write("first")
            assert (await ingress.subscribe("c2", "main", {"source": "chat"}))["ok"]
            assert await received.get() == "first"

            config.write_text("{ broken", encoding="utf-8")
            assert (await ingress.list("main"))["data"]["adapters_error"]
            assert not ingress._sources["cli:chat"].done()

            write("second")
            assert "adapters_error" not in (await ingress.list("main"))["data"]
            assert await received.get() == "second"
        finally:
            runner.cancel()
            with pytest.raises(asyncio.CancelledError):
                await runner

    asyncio.run(asyncio.wait_for(run(), timeout=30))
