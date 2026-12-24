import asyncio
from datetime import datetime, timedelta

import pytest

from konden.assistant.clarification import (
    ASK_USER,
    QUESTION_SENT,
    TimedQuestion,
    clarification_binding,
    questions_by_id,
    recover_clarification_attempts,
)
from konden.automation.once import OneShotSchedules
from konden.runtime import (
    AgentRuntime,
    CommandOutcomeReceived,
    InvokeTool,
    ModelDecision,
    SqliteJournal,
)
from tests.assistant.test_runner import ScriptedDecisionMaker
from tests.session_scheduler import SettlingScheduler


def test_recovery_after_timer_registration_keeps_original_deadline_and_one_receipt(tmp_path):
    asyncio.run(recover_registered_timer(tmp_path))


async def recover_registered_timer(root):
    sid = "report"
    journal = SqliteJournal(root / "journal.sqlite")
    clock = OneShotSchedules(root / "clock.sqlite")
    args = {"question": "图表放哪里？", "deadline": {"after_seconds": 30, "plan": "先放附录"}}
    decision = ModelDecision(command_requests=(InvokeTool(ASK_USER, tuple(args.items())),))
    registrations = []

    async def register(_operation, session_id, request):
        start = datetime.fromisoformat(request["started_at"])
        schedule = clock.register(request["schedule_id"], session_id, request["delay_seconds"], request["purpose"], started_at=start)
        registrations.append((schedule.schedule_id, start, schedule.due_at))
        return {"planned_at": schedule.due_at.isoformat()}

    async def interrupted(*request):
        await register(*request)
        raise RuntimeError("lost receipt")

    runtime = AgentRuntime(journal, ScriptedDecisionMaker((lambda _: decision,)),
                           {ASK_USER: clarification_binding(journal, TimedQuestion, interrupted, None)})
    scheduler = SettlingScheduler(runtime, sid)
    await runtime.create_session(sid)
    await runtime.receive_user_message(sid, "整理周报", delivery_id="start")
    try:
        await scheduler.wake(sid)
        with pytest.raises(RuntimeError, match="lost receipt"):
            await scheduler.join()
    finally:
        await scheduler.close()
    await recover_clarification_attempts(journal, sid, register, None)
    await recover_clarification_attempts(journal, sid, register, None)
    assert len(registrations) == 2 and registrations[0] == registrations[1]
    _, started, due = registrations[0]
    assert due == started + timedelta(seconds=30)
    events = await journal.snapshot(sid)
    (question_id,) = questions_by_id(events)
    (outcome,) = (e.payload for e in events if isinstance(e.payload, CommandOutcomeReceived))
    assert outcome.outcome.value["code"] == "QUESTION_SENT"
    assert question_id == outcome.command_id
    assert sum(getattr(e.payload, "fact_type", None) == QUESTION_SENT for e in events) == 1


@pytest.mark.usefixtures("manual_self")
def test_inbox_question_stays_out_of_chat_until_answered_then_starts_quoted_topic(tmp_path):
    """保护待你过目闭环：未回复前不污染聊天流，到期可正常投影，回复后以引用方式新开独立话题并允许 reply_to。"""
    from unittest.mock import AsyncMock, Mock

    from konden.assistant.clarification import DEADLINE_REACHED
    from konden.assistant.context.projection import conversation_history, visible_fact
    from konden.assistant.main import open_main_session
    from konden.config import AssistantConfig
    from konden.paths import KondenHome
    from konden.runtime import DomainFactCommitted
    from tests.assistant.test_session_commands_process import action

    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        seen_prompts = []

        async def chat(messages, model, tools, **kwargs):
            seen_prompts.append(messages)
            text = str(messages)
            if "<question_context>" in text:
                if "已经展开说明" not in text:
                    # 显式使用 reply_to 回复待你过目的答复编号，验证 check_reply 与新话题归属。
                    import re
                    seqs = [int(m) for m in re.findall(r"用户发言编号 (\d+)", text)]
                    return action("send_message", recipient="user", reply_to=seqs[-1], text="已经展开说明细节")
                return action("rest")
            if "先聊眼前的事" in text and len(seen_prompts) == 1:
                return action(
                    "ask_user",
                    in_inbox=True,
                    title="发现一处重复超时模式",
                    question="最近两次 CI 都卡在同一个慢用例，要不要我先做诊断脚本？",
                    options=["有意思，展开聊聊", "不用，这类先别提"],
                    deadline={"after_seconds": 3600, "plan": "保持现状"},
                )
            if len(seen_prompts) == 2:
                return action("send_message", recipient="user", text="好的，我们继续聊眼前的事")
            return action("rest")

        llm.chat.side_effect = chat
        async with open_main_session(home, config, Mock(), enable_external_events=False) as main:
            await main.send("先聊眼前的事", delivery_id="u1")
            await main.wait_idle()

            view = await main.conversation()
            # 聊天流里只有用户首条和主线普通回复，未回复的 in_inbox 条目不得混入聊天消息流。
            chat_texts = [m["text"] for m in view["messages"].values()]
            assert "先聊眼前的事" in chat_texts
            assert "好的，我们继续聊眼前的事" in chat_texts
            assert all("慢用例" not in t for t in chat_texts)

            # 待你过目条目通过 questions 投影，带 in_inbox=True、title 和时间戳。
            item, = view["questions"]
            assert item["in_inbox"] is True
            assert item["title"] == "发现一处重复超时模式"
            assert item["at"]
            assert item["options"] == ("有意思，展开聊聊", "不用，这类先别提")

            # 未回复时即使触发 DEADLINE_REACHED，投影也不依赖 history.rows[sequence]。
            events = await main._host.store.journal("main").snapshot("main")
            history = conversation_history(events)
            deadline_fact = DomainFactCommitted(
                DEADLINE_REACHED,
                {
                    "question_id": item["id"],
                    "plan": "保持现状",
                    "planned_at": item["at"],
                    "fired_at": item["at"],
                },
            )
            projected_deadline = visible_fact(deadline_fact, history, {})
            assert "发现一处重复超时模式" in projected_deadline["question"]

            # 用户在待你过目中表态：出桶、以引用方式新开独立话题、回流唤醒主线并接续回复。
            await main.interactions.answer("main", item["id"], "有意思，展开聊聊")
            await main.wait_idle()

            after = await main.conversation()
            assert after["questions"] == []
            msgs = list(after["messages"].values())
            answered_msg = next(m for m in msgs if m["user"] and m["text"] == "有意思，展开聊聊")
            assert answered_msg["parent"] is None
            assert answered_msg["inboxQuote"] == {
                "id": item["id"],
                "title": "发现一处重复超时模式",
                "text": "最近两次 CI 都卡在同一个慢用例，要不要我先做诊断脚本？",
            }
            # 话题标题优先采用待你过目条目的 title，而不是笼统的按钮文案。
            active_topic = next(t for t in after["topics"] if t["id"] == answered_msg["topic"])
            assert active_topic["title"] == "发现一处重复超时模式"
            # 主线显式 reply_to 后的回应落在同一新话题下，且不污染原话题。
            followup = next(m for m in msgs if not m["user"] and m["text"] == "已经展开说明细节")
            assert followup["topic"] == answered_msg["topic"]
            assert followup["parent"] == answered_msg["id"]

    asyncio.run(asyncio.wait_for(run(), timeout=30))
