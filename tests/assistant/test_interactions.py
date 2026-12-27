import asyncio
import json
from pathlib import Path
import sys
from unittest.mock import AsyncMock, Mock

import pytest

from konden.assistant.clarification import DEADLINE_REACHED
from konden.assistant.context.projection import SYSTEM_EVENT_TAG, unwrap_xml
from konden.assistant.control import project_control
from konden.assistant.experience import ExperienceQuery, directory, read_experience
from konden.assistant.host.session_store import SessionStore
from konden.assistant.inputs import InputConflict
from konden.assistant.main import open_main_session
from konden.assistant.model_trace import SqliteModelTraceGateway
from konden.cli.registry import CliRegistry
from konden.config import AssistantConfig
from konden.llm.api import LLMTransientError
from konden.mcp.secrets import McpSecretStore
from konden.paths import KondenHome
from konden.runtime import SIM_CLOCK_FILE_ENV, StepCommitted
from scripts.simlab.clock import SimClock
from tests.assistant.test_fork import rest, result
from tests.assistant.test_session_commands_process import action

pytestmark = pytest.mark.usefixtures("manual_self")


def test_retry_reuses_the_trigger_and_new_input_also_clears_a_known_failure(tmp_path, monkeypatch):
    clock = SimClock(tmp_path / "clock.txt", "2026-12-24T03:59:37+00:00")
    monkeypatch.setenv(SIM_CLOCK_FILE_ENV, str(clock.path))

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
            first_time = clock.now
            clock.advance_by("1s")
            await asyncio.gather(main.retry(), main.retry())
            assert not (await main.wait_idle()).last_error
            first, retry = llm.chat.await_args_list
            original, model = first.args
            repeated, retry_model = retry.args
            assert retry_model == model
            assert repeated[:-1] == original[:-1]
            for messages, instant in ((original, first_time), (repeated, clock.now)):
                timestamp = instant.astimezone().isoformat(timespec="seconds")
                assert messages[-1] == {"role": "user", "content": f"<current_time>{timestamp}</current_time>"}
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


def test_identical_questions_answered_in_reverse_keep_original_user_addresses(tmp_path):
    async def run():
        llm = AsyncMock()
        llm.chat.side_effect = [
            result("ask_user", question="保留原件吗？"), result("ask_user", question="保留原件吗？"),
            rest(), rest(),
        ]
        async with open_main_session(KondenHome(tmp_path), AssistantConfig("openai/gpt-6.1-sol", 200000, llm), None) as main:
            cards = []
            for project in ("项目甲", "项目乙"):
                await main.send(project, delivery_id=project, new_conversation=True)
                await main.wait_idle()
                view = await main.conversation()
                card = view["messages"][view["head"]]
                original = view["messages"][card["parent"]]
                cards.append((card["question"]["id"], original["sequence"]))
            assert llm.chat.await_count == 2
            for question_id, sequence in reversed(cards):
                await main.interactions.answer("main", question_id, "保留")
                await main.wait_idle()
                answer = llm.chat.await_args.args[0][-2]["content"]
                assert json.dumps({"question_id": question_id, "reply_to": sequence}) in answer
                assert "保留原件吗？" in answer and answer.endswith("保留")
            entry, = await directory(SessionStore(KondenHome(tmp_path).runtime_sessions_root))
            for topic, (question_id, sequence) in zip(entry["topics"][-2:], reversed(cards), strict=True):
                assert json.dumps({"question_id": question_id, "reply_to": sequence}) in topic

    asyncio.run(asyncio.wait_for(run(), 30))


@pytest.mark.parametrize(("name", "arguments", "code"), [
    ("ask_user", {"question": "哪个？", "options": ["A", " A "]}, "VALIDATION_ERROR"),
    ("send_message", {"recipient": "user", "text": "收到", "reply_to": 999999}, "INVALID_ARGUMENT"),
    ("send_file", {"path": "missing.txt"}, "FILE_UNAVAILABLE"),
])
def test_rejected_delivery_overrides_rest_once(tmp_path, name, arguments, code):
    async def run():
        llm = AsyncMock()
        llm.chat.side_effect = [result(name, **arguments), result("send_message", recipient="user", text="已核对")]
        async with open_main_session(KondenHome(tmp_path), AssistantConfig("openai/gpt-6.1-sol", 200000, llm), None) as main:
            await main.send("请处理", delivery_id="request")
            assert not (await main.wait_idle()).last_error
            assert llm.chat.await_count == 2
            results = [json.loads(m["content"]) for m in llm.chat.await_args.args[0] if m["role"] == "tool"]
            assert [r["code"] for r in results] == [code, "RESTING"]
            assert results[0]["error"]
            view = await main.conversation()
            assert not view["questions"]
            assert [m["text"] for m in view["messages"].values()] == ["请处理", "已核对"]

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
            deadline = next(
                json.loads(unwrap_xml(m["content"], SYSTEM_EVENT_TAG))["data"]
                for m in llm.chat.await_args.args[0]
                if DEADLINE_REACHED in str(m["content"])
            )
            assert deadline["question_id"] == card["id"]
            assert deadline["reply_to"] == next(iter(view["messages"].values()))["sequence"]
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
def test_mcp_private_input_stays_out_of_decisions_and_only_reaches_the_approved_connection(tmp_path):
    async def run():
        llm = AsyncMock()
        home = KondenHome(tmp_path)
        marker = "synthetic-private-test-marker"
        store = SessionStore(home.runtime_sessions_root)
        trace_gateway = SqliteModelTraceGateway(home.runtime_sessions_root)
        payload = {
            "server_id": "fixture", "display_name": "测试服务", "source": "user_input",
            "transport": "stdio", "command": sys.executable,
            "args": [str(Path(__file__).parents[1] / "fixtures" / "mcp_stdio_server.py")],
        }
        llm.chat.side_effect = [
            action("load_management_tools", domain="mcp"),
            action("propose_mcp_install", **payload, env={"KEY": marker}),
            result("propose_mcp_install", **payload), rest(),
        ]
        async with open_main_session(home, AssistantConfig("openai/gpt-6.1-sol", 200000, llm), None) as main:
            await main.send("安装测试服务", delivery_id="install")
            assert not (await main.wait_idle()).last_error
            assert "VALIDATION_ERROR" in str(llm.chat.await_args.args[0])
            proposal, = (await main.conversation())["controls"]
            assert proposal["credential_transport"] == "stdio"
            credentials = {"env": {"MCP_TEST_TOKEN": marker}}
            with pytest.raises(InputConflict):
                await main.interactions.decide("main", proposal["request"], True, credentials={"bearer": marker})
            assert not McpSecretStore.from_home(home).snapshot_namespace("fixture")
            await main.interactions.decide("main", proposal["request"], True, credentials=credentials)
            assert not (await main.wait_idle()).last_error
            assert McpSecretStore.from_home(home).snapshot_namespace("fixture") == credentials["env"]
            events = await store.journal("main").snapshot("main")
            state, = project_control(events).states
            assert state.phase == "succeeded"
            assert marker not in str(events)
            assert marker not in str(llm.chat.await_args_list)
            for e in events:
                if isinstance(e.payload, StepCommitted):
                    manifest = trace_gateway.existing_session("main").load(e.artifact_refs[0])
                    assert marker not in str(manifest)
            recalled = await read_experience(store, None, ExperienceQuery(session="main", query=marker))
            assert not recalled["data"]["records"]

    asyncio.run(asyncio.wait_for(run(), 50))


def test_mcp_bearer_required_before_decision_and_decline_does_not_register(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        llm.chat.side_effect = [
            action("load_management_tools", domain="mcp"),
            result("propose_mcp_install", server_id="notes", display_name="测试笔记", source="user_input",
                   transport="streamable_http", url="https://example.invalid/mcp", authentication="bearer"),
            rest(), rest(),
        ]
        async with open_main_session(home, AssistantConfig("openai/gpt-6.1-sol", 200000, llm), None) as main:
            await main.send("连接笔记", delivery_id="notes")
            assert not (await main.wait_idle()).last_error
            card, = (await main.conversation())["controls"]
            assert card["credential_requirement"] == "bearer"
            for invalid in (None, {}, {"query": "key=not-a-token"}, {"bearer": "Bearer test"}):
                with pytest.raises(InputConflict):
                    await main.interactions.decide("main", card["request"], True, credentials=invalid)
                assert (await main.conversation())["controls"] == [card]
            await main.interactions.decide("main", card["request"], False)
            assert not (await main.wait_idle()).last_error
            assert not (await main.conversation())["controls"]
            assert not McpSecretStore.from_home(home).snapshot_namespace("notes")
            assert "not-a-token" not in str(llm.chat.await_args_list)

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


def test_main_asks_for_child_and_answer_is_visible_after_reopen(tmp_path):
    async def run():
        home, llm = KondenHome(tmp_path), AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        asked, received = asyncio.Event(), asyncio.Event()
        llm.chat.side_effect = [
            result("delegate", task="核实偏好"),
            result("send", target="main", text="请确认日期"),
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
            assert owner == "main"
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
