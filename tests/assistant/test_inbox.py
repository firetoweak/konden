"""Protect unified delivery, PendingInbox atomic sealing, WakeGate, and kernel isolation."""
import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest

from konden.assistant.host.inbox import (
    INBOX_BATCH_FACT,
    MAX_INLINE_ITEMS_PER_SOURCE,
    PendingInboxStore,
    WakeGate,
    batch_to_fact,
)
from konden.assistant.host.session_store import SessionStore
from konden.assistant.main import open_main_session
from konden.config import AssistantConfig
from konden.paths import KondenHome
from konden.runtime import DeliveryConflictError, DomainFactCommitted
from tests.assistant.test_fork import assignment, result
from tests.assistant.test_session_commands_process import action


def test_pending_inbox_seals_deterministically_folds_bursts_and_protects_dismiss(tmp_path):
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
    assert batch_to_fact(next_batch)["delivery_id"] == "d3"
    reopened.mark_delivered(next_batch.batch_id)

    # 同一来源风暴在批量释放时折叠为有界条数并标记不可信外部来源。
    for index in range(MAX_INLINE_ITEMS_PER_SOURCE + 5):
        reopened.enqueue(
            delivery_id=f"burst-{index}", target_session_id="main", source="events",
            fact_type="event.received", data={"source": "feishu", "fields": {"text": f"msg-{index}"}},
        )
    burst = reopened.seal_batch("main")
    assert burst is not None
    fact = batch_to_fact(burst)
    assert fact["fact_type"] == INBOX_BATCH_FACT
    assert fact["delivery_id"] == burst.batch_id
    assert fact["data"]["has_external"] is True
    group, = fact["data"]["groups"]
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

    # 打字心跳立刻重新保护主线。
    gate.note_typing()
    assert gate.should_defer("main", worker_busy=False)
    now[0] = 172.0
    assert not gate.should_defer("main", worker_busy=False)


def test_main_quiet_window_defers_normal_allows_urgent_and_dismiss_saves_llm_call(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        urgent_seen = asyncio.Event()
        normal_sent = asyncio.Event()
        forked = False

        async def chat(messages, model, tools, **kwargs):
            nonlocal forked
            if assignment(messages):
                if not normal_sent.is_set():
                    normal_sent.set()
                    return result("send", target="main", text="常规文档已整理好")
                return action("rest")
            text = str(messages)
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
            await normal_sent.wait()
            # 等分身完成 send 并进入 PendingInbox。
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
