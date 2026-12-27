"""Protect external-event PendingInbox sealing/folding, immediate internal collaboration, recovery, and session isolation."""
import asyncio
from datetime import UTC, datetime
import sqlite3
from unittest.mock import AsyncMock, Mock

import pytest

from konden.assistant.experience import ExperienceQuery, read_experience
from konden.assistant.host.inbox import (
    INBOX_BATCH_FACT,
    INBOX_SOURCE,
    PendingInboxStore,
    batch_to_facts,
)
from konden.assistant.host.session_host import SessionHost
from konden.assistant.host.session_store import SessionStore
from konden.assistant.main import open_main_session
from konden.config import AssistantConfig
from konden.paths import KondenHome
from konden.runtime import DeliveryConflictError, DomainFactCommitted
from tests.assistant.test_fork import assignment, result
from tests.assistant.test_session_commands_process import action

pytestmark = pytest.mark.usefixtures("manual_self")


def test_pending_inbox_seals_deterministically_folds_plain_events_and_migrates_v1_schema(tmp_path):
    db_path = tmp_path / "inbox.sqlite"
    # 验证已有 v1 表（含废弃 deadline_at 列）能够无损升级到 v2。
    with sqlite3.connect(db_path) as db:
        db.execute(
            """
            CREATE TABLE inbox_items (
                delivery_id TEXT PRIMARY KEY,
                target_session_id TEXT NOT NULL,
                source TEXT NOT NULL,
                fact_type TEXT NOT NULL,
                data_json TEXT NOT NULL,
                causation_id TEXT,
                artifact_refs_json TEXT NOT NULL,
                summary TEXT NOT NULL,
                deadline_at TEXT,
                status TEXT NOT NULL CHECK (status IN ('pending', 'sealed', 'delivered')),
                batch_id TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        db.execute("PRAGMA user_version = 1")

    store = PendingInboxStore(db_path)
    with sqlite3.connect(db_path) as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(inbox_items)")}
        assert "deadline_at" not in columns
        assert db.execute("PRAGMA user_version").fetchone()[0] == 2

    # 防止重复投递与内容冲突被悄悄覆盖。
    assert store.enqueue(
        delivery_id="d1", target_session_id="main", source="feishu",
        fact_type="event.received", data={"source": "feishu", "fields": {"text": "hi"}},
    )
    assert not store.enqueue(
        delivery_id="d1", target_session_id="main", source="feishu",
        fact_type="event.received", data={"source": "feishu", "fields": {"text": "hi"}},
    )
    with pytest.raises(DeliveryConflictError):
        store.enqueue(
            delivery_id="d1", target_session_id="main", source="feishu",
            fact_type="event.received", data={"source": "feishu", "fields": {"text": "tampered"}},
        )

    # 冻结 batch 后进程若崩溃，重启时即使有新消息到达，也必须先重放原 batch_id 与原成员。
    sealed = store.seal_batch("main")
    assert sealed is not None
    assert [item.delivery_id for item in sealed.items] == ["d1"]
    assert store.has_delivery("d1", source="feishu")
    assert not store.has_delivery("d1", source="other")
    assert store.pending_targets() == ["main"]

    store.enqueue(
        delivery_id="d3", target_session_id="main", source="feishu",
        fact_type="event.received", data={"source": "feishu", "fields": {"text": "later"}},
    )
    reopened = PendingInboxStore(db_path)
    replayed = reopened.seal_batch("main")
    assert replayed is not None
    assert replayed.batch_id == sealed.batch_id
    assert [item.delivery_id for item in replayed.items] == ["d1"]

    reopened.mark_delivered(replayed.batch_id)
    next_batch = reopened.seal_batch("main")
    assert next_batch is not None
    assert [item.delivery_id for item in next_batch.items] == ["d3"]
    single_fact, = batch_to_facts(next_batch)
    assert single_fact["delivery_id"] == "d3"
    reopened.mark_delivered(next_batch.batch_id)

    # 本人账号发言不参与折叠，纯外部事件风暴正常按来源折叠并保留全部内容。
    reopened.enqueue(
        delivery_id="user-msg", target_session_id="main", source="events",
        fact_type="event.received",
        data={"source": "feishu", "delivery": "user", "fields": {"text": "我是本人"}},
    )
    for index in range(13):
        reopened.enqueue(
            delivery_id=f"burst-{index}", target_session_id="main", source="events",
            fact_type="event.received", data={"source": "feishu", "fields": {"text": f"msg-{index}"}},
        )
    mixed = reopened.seal_batch("main")
    assert mixed is not None
    facts = batch_to_facts(mixed)
    assert len(facts) == 2
    preserved, folded = facts
    assert preserved["delivery_id"] == "user-msg"
    assert folded["fact_type"] == INBOX_BATCH_FACT
    assert folded["delivery_id"] == mixed.batch_id
    assert folded["data"]["has_external"] is True
    group, = folded["data"]["groups"]
    assert group["total"] == 13
    assert [(item["delivery_id"], item["data"]["fields"]["text"]) for item in group["items"]] == [
        (f"burst-{i}", f"msg-{i}") for i in range(13)
    ]


def test_internal_collaboration_wakes_idle_main_immediately_and_batches_while_busy(tmp_path):
    """分身回报不经静默窗直接进 Journal：空闲立刻唤醒，忙碌时不抢占并在下一帧一次性合批可见。"""
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        main_busy = asyncio.Event()
        release_main = asyncio.Event()
        both_seen = asyncio.Event()
        child_sent = asyncio.Event()
        report_seen = asyncio.Event()
        forked = False
        seen_tools: list[set[str]] = []
        seen_contexts: list[str] = []

        async def chat(messages, model, tools, **kwargs):
            nonlocal forked
            if assignment(messages):
                if not child_sent.is_set():
                    child_sent.set()
                    return result("send", target="main", text="常规文档已整理好")
                return action("rest")
            seen_tools.append({tool["function"]["name"] for tool in tools})
            text = str(messages)
            seen_contexts.append(text)
            if "常规文档已整理好" in text and not report_seen.is_set():
                report_seen.set()
                return result("send_message", recipient="user", text="收到分身汇报")
            if "报告一" in text and "报告二" in text and not both_seen.is_set():
                both_seen.set()
                return result("send_message", recipient="user", text="两条都看到了")
            if "忙碌中" in text and not release_main.is_set():
                main_busy.set()
                await release_main.wait()
                return result("send_message", recipient="user", text="先答完当前问题")
            if not forked and "我们来讨论架构" in text:
                forked = True
                return result("delegate", task="后台整理")
            return action("rest")

        llm.chat.side_effect = chat
        sink = Mock()
        async with open_main_session(home, config, sink, enable_external_events=False) as main:
            await main.send("我们来讨论架构", delivery_id="u1")
            await child_sent.wait()
            await report_seen.wait()
            await main.wait_idle()
            # 无静默窗阻塞，分身汇报直接进入主线并已回应；不经过 PendingInboxStore。
            assert any(call.args[2] == "收到分身汇报" for call in sink.call_args_list)
            assert main._host.inbox.list_pending("main") == []
            assert "inbox" not in await main.conversation()
            assert all("subscribe_events" not in names for names in seen_tools)
            assert all("builtin:events" not in ctx for ctx in seen_contexts)

            # 主线忙碌期间连到两条内部消息：不抢占当前步，结束后同帧合批进入下一轮。
            await main.send("忙碌中", delivery_id="u2")
            await main_busy.wait()
            await main._host.fact(
                "main", "session.message", {"sender": "main/a", "text": "报告一"},
                source="session.message:main/a", delivery_id="r1", requests_decision=True,
            )
            await main._host.fact(
                "main", "session.message", {"sender": "main/b", "text": "报告二"},
                source="session.message:main/b", delivery_id="r2", requests_decision=True,
            )
            release_main.set()
            await both_seen.wait()
            await main.wait_idle()
            assert [call.args[2] for call in sink.call_args_list][-2:] == ["先答完当前问题", "两条都看到了"]
            assert main._host.inbox.list_pending("main") == []

            # send 工具不再接受 urgent 参数。
            rejected = await main._host.route("deliver", "main", {
                "command_id": "bad-urgent", "name": "send",
                "arguments": {"target": "self", "text": "hi", "urgent": True},
            })
            assert rejected["ok"] is True  # Host route only receives validated SessionTools payloads.
            from konden.assistant.session_tools import SessionTools
            bad = await SessionTools("main", AsyncMock()).execute(
                "send", "bad-urgent-tool", {"target": "self", "text": "hi", "urgent": True},
            )
            assert bad["ok"] is False and bad["code"] == "INVALID_ARGUMENT"

    asyncio.run(asyncio.wait_for(run(), timeout=30))


def test_plain_text_send_recovery_never_duplicates_journal_delivery(tmp_path, monkeypatch):
    """普通文本发信在写目标 Journal 后丢失发送方回执并重启恢复时，绝不重复投递。"""
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        child_calls = 0
        forked = False

        async def chat(messages, model, tools, **kwargs):
            nonlocal child_calls, forked
            if assignment(messages):
                child_calls += 1
                if child_calls == 1:
                    return action("send", target="main", text="first-direct")
                if child_calls == 2:
                    return result("send", target="main", text="second-lost-ack")
                return action("rest")
            if not forked and "发起任务" in str(messages):
                forked = True
                return result("delegate", task="测试普通文本恢复")
            return result("send_message", recipient="user", text="主线已收到")

        llm.chat.side_effect = chat
        lost_receipt = asyncio.Event()
        real_route = SessionHost.route
        first_seen = False

        async def drop_second_ack(host, operation, owner, arguments):
            nonlocal first_seen
            value = await real_route(host, operation, owner, arguments)
            if operation == "deliver" and value.get("code") == "MESSAGE_ACCEPTED":
                if not first_seen:
                    first_seen = True
                    return value
                # 第二条已经提交主线 Journal 后丢弃发送方回执，模拟中断。
                lost_receipt.set()
                await asyncio.Future()
            return value

        with monkeypatch.context() as patch:
            patch.setattr(SessionHost, "route", drop_second_ack)
            async with open_main_session(home, config, Mock(), enable_external_events=False) as main:
                await main.send("发起任务", delivery_id="start")
                await asyncio.wait_for(lost_receipt.wait(), timeout=20)

        # 重启恢复：两条各自只进主线 Journal 一次，不重复投递。
        async with open_main_session(home, config, Mock(), enable_external_events=False) as main:
            await main.wait_idle()
        events, _ = await SessionStore(home.runtime_sessions_root).projected("main")
        delivered_texts = [
            e.payload.data["text"] for e in events
            if isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == "session.message"
        ]
        assert delivered_texts == ["first-direct", "second-lost-ack"]

    asyncio.run(asyncio.wait_for(run(), timeout=35))


def test_recover_published_batch_after_notification_format_changed(tmp_path):
    """已写入旧版通知后中断，重启只补确认，避免同一批次重交不同内容。"""
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        llm.chat.return_value = action("rest")
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        async with open_main_session(home, config, Mock()) as main:
            host = main._host
            async with host._inbox_flush_lock:
                for i in range(9):
                    host.inbox.enqueue(delivery_id=str(i), target_session_id="main", source="events",
                                       fact_type="event.received", data={"source": "mail", "event_id": str(i)})
                batch = host.inbox.seal_batch("main")
                previous = batch_to_facts(batch)[0]["data"]
                group, = previous["groups"]
                group["items"].pop(0)
                group["omitted"] = 1
                await host.fact("main", INBOX_BATCH_FACT, previous, source=INBOX_SOURCE,
                                delivery_id=batch.batch_id, requests_decision=True, wake=False)

        async with open_main_session(home, config, Mock()) as main:
            host = main._host
            await main.wait_idle()
            assert not host.inbox.list_pending("main")
            events = await host.store.journal("main").snapshot("main")
            notification, = [e for e in events if e.delivery and e.delivery.delivery_id == batch.batch_id]
            assert notification.payload.data["groups"][0]["omitted"] == 1

    asyncio.run(asyncio.wait_for(run(), timeout=35))


def test_main_search_includes_pending_and_batched_events(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        thinking = asyncio.Event()
        release = asyncio.Event()
        batch_seen = asyncio.Event()
        search_called = False

        async def chat(messages, model, tools, **kwargs):
            nonlocal search_called
            text = str(messages)
            if "先忙一下" in text and not release.is_set():
                thinking.set()
                await release.wait()
                return action("rest")
            if INBOX_BATCH_FACT in text and not search_called:
                search_called = True
                batch_seen.set()
                return action("search_events", source="mail", query="contract")
            return action("rest")

        llm.chat.side_effect = chat
        async with open_main_session(home, config, Mock()) as main:
            host = main._host
            await main.send("先忙一下", delivery_id="busy-1")
            await thinking.wait()

            async def deliver(source, key):
                await host.deliver_event("main", {
                    "source": source, "event_id": key, "payload": {"subject": "Contract " + key},
                    "subscriptions": [],
                }, source="events", delivery_id=key)

            # 主线忙碌期间到达的外部事件自动入箱折叠，忙完后立刻 flush。
            await deliver("mail", "early")
            for i in range(25):
                await deliver("github", f"ci-{i}")
            assert len(host.inbox.list_pending("main")) == 26
            release.set()
            await batch_seen.wait()
            await main.wait_idle()
            batch_call = llm.chat.await_args_list[-2]
            after_search = llm.chat.await_args_list[-1]
            assert "search_events" in {s["function"]["name"] for s in batch_call.kwargs["tools"]}
            assert "Contract early" in str(batch_call.args[0])
            assert "Contract early" in str(after_search.args[0][len(batch_call.args[0]):])
            batch = next(e.payload.data["batch_id"] for e in await host.store.journal("main").snapshot("main")
                         if isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == INBOX_BATCH_FACT)

        # 验证尚未 flush 的 pending 外部事件与已 flush 事件都可被 search_events 查到。
        thinking.clear()
        release.clear()

        async def busy_chat(messages, *args, **kwargs):
            if "再忙一下" in str(messages) and not release.is_set():
                thinking.set()
                await release.wait()
            return action("rest")

        llm.chat.side_effect = busy_chat
        async with open_main_session(home, config, Mock()) as main:
            host = main._host
            await main.send("再忙一下", delivery_id="busy-2")
            await thinking.wait()
            await deliver("mail", "pending")
            await deliver("mail", "direct")

            async def search(**args):
                return await host.route("search_events", "main", args)

            matches = (await search(batch_id=batch, source="github", query="CONTRACT"))["data"]
            assert [item["event_id"] for item in matches["items"]] == [f"ci-{i}" for i in range(25)]
            assert "next_offset" not in matches
            mail = (await search(source="mail"))["data"]["items"]
            assert [item["event_id"] for item in mail] == ["early", "pending", "direct"]
            scoped = await search(batch_id=batch, source="mail")
            assert scoped["data"]["items"] == mail[:1]
            recalled = await read_experience(host.store, None, ExperienceQuery(query="contract EARLY"), inbox=host.inbox)
            assert recalled["data"]["records"][0]["kind"] == INBOX_BATCH_FACT
            assert (await search(batch_id=batch, query="no-such-subject"))["data"]["items"] == []
            assert (await search(limit=1))["code"] == "INVALID_ARGUMENT"
            assert (await search(offset=0))["code"] == "INVALID_ARGUMENT"
            assert (await host.route("search_events", "main/child", {}))["code"] == "UNKNOWN_SESSION"
            release.set()
            await main.wait_idle()

    asyncio.run(asyncio.wait_for(run(), timeout=60))


def test_fork_owns_multiple_subscriptions_and_search_is_session_scoped(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        created = asyncio.Event()
        release = asyncio.Event()
        received = asyncio.Event()

        async def chat(messages, *args, **kwargs):
            if assignment(messages):
                if created.is_set():
                    received.set()
                else:
                    created.set()
                    await release.wait()
            elif llm.chat.await_count == 1:
                return action("delegate", task="关注两个来源")
            return action("rest")

        llm.chat.side_effect = chat
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        async with open_main_session(home, config, Mock()) as main:
            host = main._host
            await main.send("订阅", delivery_id="go")
            await created.wait()
            child, = [sid for sid in await host.store.identities() if sid.startswith("main/")]
            for source in ("crm", "tickets"):
                saved = await host.route("subscribe_events", child, {"source": source, "command_id": source})
                assert saved["ok"], saved
                await main.push_external_event({
                    "source": source, "source_key": source + ":prod", "event_id": "new",
                    "kind": "change", "occurred_at": datetime.now(UTC).isoformat(),
                    "fields": {}, "payload": {"text": "待核实"},
                })
            store = host.subscriptions.ingress.store
            store.error("crm:*", "连接中断", "connection")
            plans = await main.settings.plans()
            assert {s["source"]: s["source_updated_at"] for s in plans["subscriptions"]} == {
                source: store.source_state(f"{source}:*")["updated_at"] for source in ("crm", "tickets")
            }
            assert [s["owner_session_id"] for s in plans["subscriptions"]] == [child, child]
            sid = saved["data"]["subscription_id"]
            await main.settings.change("subscription", sid, "pause")
            assert host.subscriptions.ingress.store.get(sid)["status"] == "paused_by_user"
            await main.settings.change("subscription", sid, "resume")
            assert host.subscriptions.ingress.store.get(sid)["status"] == "active"
            pending = await host.route("search_events", child, {"query": "待核实"})
            assert len(pending["data"]["items"]) == 2
            assert not received.is_set()
            assert (await host.route("search_events", "main", {}))["data"]["items"] == []
            assert len(host.inbox.list_pending(child)) == 2
            assert not host.inbox.list_pending("main")
            release.set()
            await received.wait()
            await host.workers.wait_idle(child)
            events = await host.store.journal(child).snapshot(child)
            assert sum(isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == INBOX_BATCH_FACT
                       for e in events) == 1
            found = await host.route("search_events", child, {"query": "待核实"})
            assert {item["source"] for item in found["data"]["items"]} == {"crm", "tickets"}
            assert (await host.route("search_events", "main", {}))["data"]["items"] == []

    asyncio.run(asyncio.wait_for(run(), timeout=40))
