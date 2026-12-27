"""Protect external CLI daemon supervision, namespace isolation, and push delivery."""
import asyncio
from contextlib import suppress
from datetime import UTC, datetime, timedelta
import json
import sys
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
import pytest

from konden.channels.web import create_app
from konden.config import AssistantConfig
from konden.events.ingress import EventIngress, SessionInfo
from konden.events.supervisor import AdapterSpec, ManagedCliAdapter, load_adapter_specs
from konden.events.types import SourceUnavailable, parse_external_event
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

    for invalid in ("  ", 1):
        with pytest.raises(ValueError, match="group_key"):
            parse_external_event({**valid, "group_key": invalid})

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



def test_same_event_id_from_different_sources_and_mail_github_work_as_plain_sources(tmp_path):
    """不同 source_key 共用 event_id 不丢事件；mail 与 github 可直接作为普通外部来源登记或推送。"""
    adapters_cfg = {
        "adapters": {
            "mail": {"command": [sys.executable, "-c", "pass"], "label": "个人邮箱"},
            "github": {"command": [sys.executable, "-c", "pass"], "label": "GitHub"},
        }
    }
    (tmp_path / "event_adapters.json").write_text(json.dumps(adapters_cfg), encoding="utf-8")
    specs = load_adapter_specs(tmp_path)
    assert set(specs) == {"mail", "github"}

    async def run():
        delivered = []

        async def deliver(session_id, fact):
            delivered.append((session_id, fact))

        async def describe(session_id):
            return SessionInfo("main", False) if session_id == "main" else None

        ingress = EventIngress(tmp_path, deliver, describe, cli_adapters={})
        assert (await ingress.subscribe("s-gh", "main", {
            "source": "github", "source_key": "github:org/repo", "kinds": ["opened"],
        }))["ok"]
        assert (await ingress.subscribe("s-mail", "main", {
            "source": "mail", "filters": {"sender": "@example.test"},
        }))["ok"]
        assert (await ingress.subscribe("s-crm", "main", {"source": "crm"}))["ok"]

        now = (datetime.now(UTC) + timedelta(seconds=1)).isoformat()
        gh_ack = await ingress.push({
            "source": "github", "source_key": "github:org/repo", "event_id": "pr-1",
            "kind": "opened", "occurred_at": now, "fields": {"pr": 1}, "payload": {},
        })
        mail_ack = await ingress.push({
            "source": "mail", "source_key": "mail:personal", "event_id": "m-1",
            "kind": "mail.received", "occurred_at": now,
            "fields": {"sender": "boss@example.test"}, "payload": {"subject": "hello"},
        })
        assert gh_ack["ok"] and not gh_ack["duplicate"]
        assert mail_ack["ok"] and not mail_ack["duplicate"]

        # 两个不同来源使用相同 event_id="42"，两者均必须送达且互不吞丢。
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
        assert len(delivered) == 4
        assert {fact["data"]["source_key"] for _, fact in delivered} == {
            "github:org/repo", "mail:personal", "crm:a", "crm:b",
        }
        assert len({fact["delivery_id"] for _, fact in delivered}) == 4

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

        conv = client.get("/api/conversation", headers={"x-konden": "1"})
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

        client.portal.call(app.state.main.wait_idle)
        assert llm.chat.await_count >= 1
        snap = client.get("/api/conversation", headers={"x-konden": "1"}).json()
        assert "inbox" not in snap
        assert app.state.main._host.inbox.list_pending("main") == []
        assert client.post("/api/inbox/dismiss", json={"delivery_id": "x"}, headers={"x-konden": "1"}).status_code == 405
        assert client.post("/api/inbox/flush", json={}, headers={"x-konden": "1"}).status_code == 405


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


def test_cli_large_event_is_acknowledged_and_next_event_still_arrives():
    script = """
import json, sys
for ident, text in [('large', '大' * 100000), ('next', 'ok')]:
    event = dict(source='crm', source_key='crm:a', kind='message', event_id=ident,
                 occurred_at='2026-01-01T00:00:00Z', fields={str(i): i for i in range(33)},
                 group_key='分组' * 200, payload={'text': text})
    print(json.dumps(dict(type='event', event=event), ensure_ascii=False), flush=True)
    assert json.loads(input()) == {'type': 'ack', 'event_id': ident}
print(json.dumps(dict(type='status', state='ok')), flush=True)
"""
    adapter = ManagedCliAdapter(AdapterSpec("crm", (sys.executable, "-X", "utf8", "-c", script), "CRM"))
    received = AsyncMock()
    statuses = []
    with pytest.raises(SourceUnavailable) as error:
        asyncio.run(asyncio.wait_for(adapter.stream(received, lambda state, _: statuses.append(state)), 10))
    assert error.value.kind == "connection" and error.value.retry  # normal child exit
    large, following = [call.args[0] for call in received.await_args_list]
    assert large.group_key == "分组" * 200
    assert large.fields["32"] == 32 and large.payload["text"] == "大" * 100000
    assert following.event_id == "next" and statuses == ["ok"]


def test_cli_exit_keeps_last_error_after_noisy_stderr():
    script = "import sys; print('x' * 9000, file=sys.stderr); sys.exit('连接已断开')"
    adapter = ManagedCliAdapter(AdapterSpec("crm", (sys.executable, "-X", "utf8", "-c", script), "CRM"))
    with pytest.raises(SourceUnavailable) as error:
        asyncio.run(asyncio.wait_for(adapter.stream(AsyncMock()), 10))
    detail = str(error.value)
    assert "…" in detail and detail.endswith("连接已断开")
    assert len(detail.split("…")[-1]) == 240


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


@pytest.mark.process
def test_cli_adapter_cancel_closes_process_and_descendant(tmp_path):
    """保护进程边界：取消受托管的 CLI 适配器时，连同其子孙进程一并终止，不留孤儿进程。"""
    heartbeat = tmp_path / "heartbeat"
    script = tmp_path / "watch.py"
    child = (
        f"import time; from pathlib import Path; p = Path({str(heartbeat)!r})\n"
        "while True: p.write_text(str(time.time())); time.sleep(0.05)"
    )
    event = {
        "type": "event",
        "event": {
            "source": "mail",
            "source_key": "mail:personal",
            "event_id": "m-proc",
            "kind": "mail.received",
            "occurred_at": "2026-12-10T10:00:01+00:00",
            "fields": {"sender": "sender@example.test"},
            "payload": {"body": "hello"},
        },
    }
    script.write_text(
        "import json, subprocess, sys, time\n"
        f"subprocess.Popen([sys.executable, '-u', '-c', {child!r}])\n"
        f"print({json.dumps(event)!r}, flush=True)\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )

    async def scenario():
        adapter = ManagedCliAdapter(AdapterSpec("mail", (sys.executable, "-u", str(script)), "Mail"))
        observed = asyncio.Event()

        async def on_event(ev):
            assert ev.event_id == "m-proc"
            observed.set()

        task = asyncio.create_task(adapter.stream(on_event))
        try:
            async with asyncio.timeout(15):
                await observed.wait()
                while not heartbeat.exists():
                    await asyncio.sleep(0.02)
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        value = heartbeat.read_text(encoding="utf-8")
        await asyncio.sleep(0.25)
        assert heartbeat.read_text(encoding="utf-8") == value

    asyncio.run(scenario())
