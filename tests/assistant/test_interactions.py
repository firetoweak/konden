import asyncio
import sys
from unittest.mock import AsyncMock, Mock

import pytest

from konden.assistant.clarification import DEADLINE_REACHED
from konden.assistant.inputs import InputConflict
from konden.assistant.main import open_main_session
from konden.cli.registry import CliRegistry
from konden.config import AssistantConfig
from konden.llm.api import LLMTransientError
from konden.paths import KondenHome
from tests.assistant.test_fork import result
from tests.assistant.test_session_commands_process import action


def test_retry_reuses_the_trigger_and_new_input_also_clears_a_known_failure(tmp_path):
    async def run():
        llm, sink = AsyncMock(), Mock()
        llm.chat.side_effect = [
            LLMTransientError("provider timeout"), result("send_message", recipient="user", text="已处理"),
            LLMTransientError("provider timeout"), action("rest"),
        ]
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        async with open_main_session(KondenHome(tmp_path), config, sink) as main:
            await main.send("请核对", delivery_id="check")
            assert (await main.wait_idle()).last_error
            before = await main.conversation()
            assert before["failure"] and not before["busy"]
            sink.assert_not_called()
            await asyncio.gather(main.retry(), main.retry())
            assert not (await main.wait_idle()).last_error
            assert llm.chat.await_args_list[0].args == llm.chat.await_args_list[1].args
            await main.send("还有呢", delivery_id="more")
            assert (await main.wait_idle()).last_error
            await main.send("先做另一件事", delivery_id="next")
            await main.wait_idle()
            after = await main.conversation()
            assert not after["failure"]
            assert [m["text"] for m in after["messages"].values()] == ["请核对", "已处理", "还有呢", "先做另一件事"]
            assert llm.chat.await_count == 4
            sink.assert_called_once()

    asyncio.run(asyncio.wait_for(run(), 30))


def test_deadline_can_prompt_after_topic_change_and_answer_remains_bound_to_the_question(tmp_path):
    async def run():
        llm = AsyncMock()
        home = KondenHome(tmp_path)
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        llm.chat.side_effect = [
            result("ask_user", question="图表放哪里？", options=["摘要", "附录"],
                   deadline={"after_seconds": 1, "plan": "先放附录"}),
            result("send_message", recipient="user", text="新话题"),
            result("send_message", recipient="user", text="图表暂放附录"),
            action("rest"),
            result("ask_user", question="保留原件吗？", deadline={"after_seconds": 60, "plan": "先保留"}),
            action("rest"),
        ]
        async with open_main_session(home, config, None) as main:
            await main.send("排版", delivery_id="layout")
            await main.wait_idle()
            view = await main.conversation()
            card, = view["questions"]
            assert card["options"] == ("摘要", "附录") and not card["deadline"]["reached"]
            assert view["messages"][view["head"]]["question"]["id"] == card["id"]
            await main.send("另一件事", delivery_id="other")
            while llm.chat.await_count < 3:
                await asyncio.sleep(.02)
            await main.wait_idle()
            assert DEADLINE_REACHED in str(llm.chat.await_args.args[0])
            reached = await main.conversation()
            assert reached["questions"][0]["deadline"]["reached"]
            assert reached["messages"][reached["head"]]["text"] == "新话题"
            late = next(reversed(reached["messages"].values()))
            assert late["parent"] == view["head"] and late["text"] == "图表暂放附录"
        async with open_main_session(home, config, None) as main:
            await main.interactions.answer("main", card["id"], "放正文")
            await main.wait_idle()
            text = str(llm.chat.await_args.args[0])
            assert "针对你的提问" in text and "图表放哪里" in text and "放正文" in text
            answered = await main.conversation()
            assert not answered["questions"]
            assert answered["head"] == reached["head"]
            assert answered["messages"][view["head"]]["question"]["answer"] == "放正文"
            with pytest.raises(InputConflict):
                await main.interactions.answer("main", card["id"], "重复回答")
            await main.send("原件呢", delivery_id="original")
            await main.wait_idle()
            second, = (await main.conversation())["questions"]
            await main.interactions.answer("main", second["id"], "保留")
            await main.wait_idle()
            assert main._host.clock.schedules.next_pending() is None

    asyncio.run(asyncio.wait_for(run(), 30))


@pytest.mark.process
def test_extension_approval_survives_restart_and_chat_cannot_approve_it(tmp_path):
    async def run():
        llm = AsyncMock()
        home = KondenHome(tmp_path)
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        registry = CliRegistry(home.clis_root)
        llm.chat.side_effect = [
            action("load_management_tools", domain="cli"),
            result("propose_cli_install", name="local-probe", description="检查本地环境", locator=sys.executable),
            action("rest"), action("rest"),
        ]
        async with open_main_session(home, config, None) as main:
            await main.send("登记", delivery_id="install")
            await main.wait_idle()
            status = await main.conversation()
            assert not status["approvals"]
            proposal, = status["controls"]
            assert set(proposal) == {"owner", "request", "summary", "risk"}
            await main.send("同意", delivery_id="ordinary")
            await main.wait_idle()
            assert not registry.snapshot()
        async with open_main_session(home, config, None) as main:
            with pytest.raises(InputConflict):
                await main.interactions.decide("main/missing", proposal["request"], True)
            await main.interactions.decide("main", proposal["request"], True)
            await main.wait_idle()
            assert [entry.name for entry in registry.snapshot()] == ["local-probe"]
            assert not (await main.conversation())["controls"]
            with pytest.raises(InputConflict):
                await main.interactions.decide("main", proposal["request"], False)

    asyncio.run(asyncio.wait_for(run(), 40))


def test_child_question_routes_back_after_retirement_and_answer_is_visible_after_reopen(tmp_path):
    async def run():
        home, llm = KondenHome(tmp_path), AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        asked, received = asyncio.Event(), asyncio.Event()
        llm.chat.side_effect = [
            result("fork", task="核实偏好"),
            result("ask_user", question="选哪天？", options=["周六", "周日"]),
            result("send_message", recipient="user", text="收到"),
        ]
        sink = Mock(side_effect=lambda *_: (received if asked.is_set() else asked).set())
        async with open_main_session(home, config, sink) as main:
            await main.send("出行", delivery_id="start")
            await asked.wait()
            before = await main.conversation()
            card, = before["questions"]
            owner = card["owner"]
            while owner in main._host.workers.live:
                await asyncio.sleep(.02)
            with pytest.raises(InputConflict):
                await main.interactions.answer("main", card["id"], "周日")
            await main.interactions.answer(owner, card["id"], "周日")
            await received.wait()
            assert "针对你的提问" in str(llm.chat.await_args.args[0])
            assert sink.call_args.args[0] == owner
        async with open_main_session(home, config, sink) as main:
            view = await main.conversation(space=before["space"], after=before["revision"])
            assert view["messages"][before["head"]]["question"]["answer"] == "周日"
            assert not view["questions"]
            assert len(main._host.workers.live) == 1

    asyncio.run(asyncio.wait_for(run(), 40))
