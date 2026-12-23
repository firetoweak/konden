"""Protect unified delivery, PendingInbox atomic sealing, WakeGate, recovery, and kernel isolation."""
import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest

from konden.assistant.experience import ExperienceQuery, read_experience
from konden.assistant.host.inbox import (
    INBOX_BATCH_FACT,
    MAX_INLINE_ITEMS_PER_SOURCE,
    PendingInboxStore,
    WakeGate,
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


def test_pending_inbox_seals_deterministically_folds_plain_events_and_preserves_attachments(tmp_path):
    store = PendingInboxStore(tmp_path / "inbox.sqlite")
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

    store.enqueue(
        delivery_id="d2", target_session_id="main", source="feishu",
        fact_type="event.received", data={"source": "feishu", "fields": {"text": "noise"}},
    )
    assert store.dismiss("d2")
    assert not store.dismiss("d2")
    assert store.has_delivery("d2", source="feishu")
    assert not store.has_delivery("d2", source="other")

    # 冻结 batch 后进程若崩溃，重启时即使有新消息到达，也必须先重放原 batch_id 与原成员。
    sealed = store.seal_batch("main")
    assert sealed is not None
    assert [item.delivery_id for item in sealed.items] == ["d1"]
    assert not store.dismiss("d1")

    store.enqueue(
        delivery_id="d3", target_session_id="main", source="feishu",
        fact_type="event.received", data={"source": "feishu", "fields": {"text": "later"}},
    )
    reopened = PendingInboxStore(tmp_path / "inbox.sqlite")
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

    # 带附件/因果归属的分身来信不参与多条折叠，保留原事实与引用；纯外部事件风暴正常折叠。
    reopened.enqueue(
        delivery_id="msg-file", target_session_id="main", source="session.message:main/c1",
        fact_type="session.message",
        data={"sender": "main/c1", "text": "附上成果", "attachment": {"id": "file_1", "name": "out.txt"}},
        causation_id="cmd-origin", artifact_refs=("file_1",),
    )
    for index in range(MAX_INLINE_ITEMS_PER_SOURCE + 5):
        reopened.enqueue(
            delivery_id=f"burst-{index}", target_session_id="main", source="events",
            fact_type="event.received", data={"source": "feishu", "fields": {"text": f"msg-{index}"}},
        )
    mixed = reopened.seal_batch("main")
    assert mixed is not None
    facts = batch_to_facts(mixed)
    assert len(facts) == 2
    preserved, folded = facts
    assert preserved["fact_type"] == "session.message"
    assert preserved["delivery_id"] == "msg-file"
    assert preserved["causation_id"] == "cmd-origin"
    assert preserved["artifact_refs"] == ("file_1",)
    assert folded["fact_type"] == INBOX_BATCH_FACT
    assert folded["delivery_id"] == mixed.batch_id
    assert folded["data"]["has_external"] is True
    group, = folded["data"]["groups"]
    assert group["total"] == MAX_INLINE_ITEMS_PER_SOURCE + 5
    assert group["omitted"] == 5
    assert len(group["items"]) == MAX_INLINE_ITEMS_PER_SOURCE


def test_wake_gate_tracks_quiet_window_and_typing_deterministically():
    now = [100.0]
    gate = WakeGate(quiet_window_seconds=60.0, typing_lease_seconds=10.0, web_active_seconds=15.0, clock=lambda: now[0])
    # 无 Web 活跃连接且空闲时不延后；worker 忙时延后。
    assert not gate.should_defer("main", worker_busy=False)
    assert gate.should_defer("main", worker_busy=True)
    assert not gate.should_defer("main/child", worker_busy=True)

    gate.note_web_poll()
    gate.note_user_activity()
    assert gate.should_defer("main", worker_busy=False)
    assert gate.seconds_until_open(worker_busy=False) == pytest.approx(15.0)

    # 持续轮询但停下来超过静默窗后放行。
    now[0] = 161.0
    gate.note_web_poll()
    assert not gate.should_defer("main", worker_busy=False)

    # 打字心跳立刻重新保护主线，且不拉长早已过期的静默窗。
    gate.note_typing()
    assert gate.should_defer("main", worker_busy=False)
    now[0] = 172.0
    assert not gate.should_defer("main", worker_busy=False)


def test_main_quiet_window_defers_normal_allows_urgent_dismiss_and_external_isolation(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        urgent_seen = asyncio.Event()
        normal_sent = asyncio.Event()
        forked = False
        seen_tools: list[set[str]] = []
        seen_contexts: list[str] = []

        async def chat(messages, model, tools, **kwargs):
            nonlocal forked
            if assignment(messages):
                if not normal_sent.is_set():
                    normal_sent.set()
                    return result("send", target="main", text="常规文档已整理好")
                return action("rest")
            seen_tools.append({tool["function"]["name"] for tool in tools})
            text = str(messages)
            seen_contexts.append(text)
            if "发现致命错误" in text:
                urgent_seen.set()
                return result("send_message", recipient="user", text="已收到紧急告警")
            if not forked and "我们来讨论架构" in text:
                forked = True
                return result("fork", task="后台整理")
            return result("send_message", recipient="user", text="继续聊架构")

        llm.chat.side_effect = chat
        async with open_main_session(home, config, Mock(), enable_external_events=False) as main:

            # 模拟 Web 打开且正在讨论架构。
            main.note_web_poll()
            await main.send("我们来讨论架构", delivery_id="u1")
            await main.wait_idle()
            # 模型完全看不到外部订阅工具或目录项。
            assert all("subscribe_events" not in names for names in seen_tools)
            assert all("builtin:events" not in ctx for ctx in seen_contexts)

            await normal_sent.wait()
            for _ in range(40):
                view = await main.conversation()
                if view["inbox"]:
                    break
                await asyncio.sleep(0.05)
            view = await main.conversation()
            assert len(view["inbox"]) == 1
            normal_id = view["inbox"][0]["id"]
            assert "常规文档已整理好" in view["inbox"][0]["summary"]

            # 紧急投递直接突破静默窗唤醒主线。
            delivered = await main._host.deliver(
                "main", "session.message", {"sender": "main/urgent", "text": "发现致命错误"},
                source="session.message:main/urgent", delivery_id="urg-1", urgency="urgent",
            )
            assert delivered is True
            await urgent_seen.wait()
            await main.wait_idle()

            # 已直写后丢失回执，即使重投时进入静默窗，也不能再入箱。
            main.note_typing()
            assert await main._host.deliver(
                "main", "session.message", {"sender": "main/urgent", "text": "发现致命错误"},
                source="session.message:main/urgent", delivery_id="urg-1",
            )
            assert [item["id"] for item in (await main.conversation())["inbox"]] == [normal_id]

            # 用户直接在前端忽略那条常规消息，主线模型永远不会因它被调用。
            calls_before = llm.chat.await_count
            assert main.dismiss_inbox(normal_id) is True
            assert (await main.conversation())["inbox"] == []
            assert llm.chat.await_count == calls_before

            # 带 deadline 的条目到期自动突破静默窗交付。
            await main._host.deliver(
                "main", "automation.routine_due",
                {"routine_id": "r1", "name": "会议前核对", "intent": "核对议程",
                 "planned_at": datetime.now(UTC).isoformat(), "fired_at": datetime.now(UTC).isoformat()},
                source="automation", delivery_id="due-1", urgency="normal",
                deadline_at=datetime.now(UTC) + timedelta(milliseconds=120),
            )
            for _ in range(40):
                events, _ = await SessionStore(home.runtime_sessions_root).projected("main")
                if any(isinstance(e.payload, DomainFactCommitted)
                       and e.delivery and e.delivery.delivery_id == "due-1" for e in events):
                    break
                await asyncio.sleep(0.05)
            events, _ = await SessionStore(home.runtime_sessions_root).projected("main")
            assert any(e.delivery and e.delivery.delivery_id == "due-1" for e in events)
            assert not any(e.delivery and e.delivery.delivery_id == normal_id for e in events)

    asyncio.run(asyncio.wait_for(run(), timeout=30))


def test_plain_text_send_recovery_never_duplicates_or_resurrects_dismissed_inbox_item(tmp_path, monkeypatch):
    """P1-1: 静默窗内进入 PendingInbox 的普通文本发信在丢回执重启或被忽略后，绝不重复投递或复活。"""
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
                    return action("send", target="main", text="first-deferred")
                if child_calls == 2:
                    return result("send", target="main", text="second-dismissed")
                return action("rest")
            if not forked and "发起任务" in str(messages):
                forked = True
                return result("fork", task="测试普通文本恢复")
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
                # 第二条已经入 Inbox 后丢弃发送方回执，模拟中断。
                lost_receipt.set()
                await asyncio.Future()
            return value

        with monkeypatch.context() as patch:
            patch.setattr(SessionHost, "route", drop_second_ack)
            async with open_main_session(home, config, Mock(), enable_external_events=False) as main:
                main.note_web_poll()
                await main.send("发起任务", delivery_id="start")
                await main.wait_idle()
                await asyncio.wait_for(lost_receipt.wait(), timeout=20)
                items = main._host.inbox.list_pending("main")
                assert len(items) == 2
                second = next(i for i in items if "second-dismissed" in i.summary)
                # 用户在崩溃前已手动忽略第二条。
                assert main.dismiss_inbox(second.delivery_id) is True

        # 重启恢复（无 Web 活跃静默窗）：第一条只进 Journal 一次，被忽略的第二条绝不复活。
        async with open_main_session(home, config, Mock(), enable_external_events=False) as main:
            await main.wait_idle()
        events, _ = await SessionStore(home.runtime_sessions_root).projected("main")
        delivered_texts = [
            e.payload.data["text"] for e in events
            if isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == "session.message"
        ]
        assert delivered_texts == ["first-deferred"]

    asyncio.run(asyncio.wait_for(run(), timeout=35))


def test_main_search_includes_pending_and_omitted_events_but_excludes_dismissed(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        llm.chat.side_effect = [action("search_events", source="mail", query="contract"), action("rest")]
        async with open_main_session(home, config, Mock()) as main:
            host = main._host
            main.note_typing()

            async def deliver(source, key):
                await host.deliver("main", "event.received", {
                    "source": source, "event_id": key, "payload": {"subject": "Contract " + key},
                    "subscriptions": [],
                }, source="events", delivery_id=key)

            await deliver("mail", "early")
            for i in range(MAX_INLINE_ITEMS_PER_SOURCE):
                await deliver("github", f"ci-{i}")
            await deliver("mail", "ignored")
            assert main.dismiss_inbox("ignored")
            await main.flush_inbox()
            await main.wait_idle()
            first, second = llm.chat.await_args_list
            assert "search_events" in {s["function"]["name"] for s in first.kwargs["tools"]}
            assert "Contract early" not in str(first.args[0])
            assert "Contract early" in str(second.args[0]) and "Contract ignored" not in str(second.args[0])
            batch = next(e.payload.data["batch_id"] for e in await host.store.journal("main").snapshot("main")
                         if isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == INBOX_BATCH_FACT)

        llm.chat.side_effect = [action("rest")]
        async with open_main_session(home, config, Mock()) as main:
            host = main._host
            main.note_typing()
            await deliver("mail", "pending")
            await deliver("mail", "direct")
            await host.flush_inbox("main", delivery_ids=("direct",))
            await main.wait_idle()

            async def search(**args):
                return await host.route("search_events", "main", args)

            page = (await search(source="mail", limit=1))["data"]
            assert [item["event_id"] for item in page["items"]] == ["early"]
            assert page["next_offset"] == 1
            final = (await search(source="mail", offset=page["next_offset"]))["data"]
            assert [item["event_id"] for item in final["items"]] == ["pending", "direct"]
            assert final["next_offset"] is None
            scoped = await search(batch_id=batch, source="mail")
            assert scoped["data"]["items"] == page["items"]
            recalled = await read_experience(host.store, None, ExperienceQuery(query="contract EARLY"), inbox=host.inbox)
            assert recalled["data"]["records"][0]["kind"] == INBOX_BATCH_FACT
            assert "Contract ignored" not in str(recalled)
            assert (await search(batch_id=batch, query="no-such-subject"))["data"]["items"] == []
            assert (await search(limit=True))["code"] == "INVALID_ARGUMENT"
            assert (await host.route("search_events", "main/child", {}))["code"] == "UNKNOWN_SESSION"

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
                return action("fork", task="关注两个来源")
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
            plans = await main.settings.plans()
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
