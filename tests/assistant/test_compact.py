import asyncio
from unittest.mock import AsyncMock, Mock

from konden.assistant.artifacts import FileArtifactGateway
from konden.assistant.compact.core import (
    PURPOSE,
    load_document,
    window_fact,
)
from konden.assistant.compact.store import CompactStore
from konden.assistant.host.session_store import SessionStore
from konden.assistant.host.supervisor import SessionWorkers
from konden.assistant.main import open_main_session
from konden.config import AssistantConfig
from konden.llm.api import LLMCallResult, LLMResponse, LLMUsage
from konden.paths import KondenHome
from tests.assistant.test_fork import assignment, result
from tests.assistant.test_session_commands_process import action


def test_handoff_keeps_main_responsive_and_replays_tail_once_after_restart(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm, sink = AsyncMock(), Mock()
        config = AssistantConfig("openai/gpt-6.1-sol", 100, llm)
        started, release = asyncio.Event(), asyncio.Event()
        requests = []

        async def chat(messages, model, tools, **kwargs):
            if any(PURPOSE in m["content"] for m in messages if m["role"] == "user"):
                assert messages[:len(requests[0])] == requests[0]
                started.set()
                await release.wait()
                return LLMCallResult(LLMResponse(content="HANDOVER"), LLMUsage(input_tokens=120, output_tokens=8))
            requests.append(messages)
            return result("send_message", recipient="user", text=f"reply-{len(requests)}")

        llm.chat.side_effect = chat
        async with open_main_session(home, config, sink) as main:
            store = CompactStore(home.runtime_sessions_root)
            await main.send("ORIGINAL", delivery_id="a")
            await main.wait_idle()
            await started.wait()
            await main.send("TAIL_KEEP", delivery_id="b")
            await main.wait_idle()
            assert sink.call_count == 2
            release.set()
            while store.status("main").compact_count == 0:
                await asyncio.sleep(.02)
        async with open_main_session(home, AssistantConfig(config.model_name, 10000, llm), sink) as main:
            await main.send("TAIL_KEEP", delivery_id="b")
            await main.send("CONTINUE", delivery_id="c")
            await main.wait_idle()
            view = str(requests[-1])
            assert "HANDOVER" in view and "ORIGINAL" not in view
            assert view.count("TAIL_KEEP") == 1
            assert view.index("HANDOVER") < view.index("TAIL_KEEP") < view.index("CONTINUE")
            assert sink.call_count == 3

    asyncio.run(asyncio.wait_for(run(), 20))


def test_prepared_window_survives_shutdown_without_repeating_summary(tmp_path, monkeypatch):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 100, llm)
        blocked = asyncio.Event()

        request = SessionWorkers.request

        async def interrupt(self, identity, operation, **arguments):
            if operation == "compact_publish":
                blocked.set()
                await asyncio.Future()
            return await request(self, identity, operation, **arguments)

        llm.chat.side_effect = [
            action("rest"),
            LLMCallResult(LLMResponse(content="ready"), LLMUsage(input_tokens=110, output_tokens=5)),
        ]
        with monkeypatch.context() as patch:
            patch.setattr(SessionWorkers, "request", interrupt)
            async with open_main_session(home, config, None) as main:
                await main.send("preserve this", delivery_id="a")
                await blocked.wait()
        store = CompactStore(home.runtime_sessions_root)
        assert store.job("main")["prepared"]
        async with open_main_session(home, config, None) as main:
            await main.wait_idle()
            assert store.status("main").compact_count == 1
            assert llm.chat.await_count == 2

    asyncio.run(asyncio.wait_for(run(), 20))


def test_reader_cannot_send_and_failure_keeps_old_window_without_retry(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm, sink = AsyncMock(), Mock()
        config = AssistantConfig("openai/gpt-6.1-sol", 100, llm)
        llm.chat.side_effect = [action("rest"), action("send_message", recipient="user", text="forbidden"),
                                action("rest")]
        async with open_main_session(home, config, sink) as main:
            store = CompactStore(home.runtime_sessions_root)
            await main.send("KEEP_THIS", delivery_id="a")
            while store.status("main").compact_phase != "failed":
                await asyncio.sleep(.02)
        async with open_main_session(home, config, sink) as main:
            await main.send("new message", delivery_id="b")
            await main.wait_idle()
            assert "KEEP_THIS" in str(llm.chat.await_args.args[0])
            assert store.status("main").compact_count == 0
            assert llm.chat.await_count == 3
            sink.assert_not_called()

    asyncio.run(asyncio.wait_for(run(), 20))


def test_child_reader_inherits_parent_prefix_without_replaying_fork(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200, llm)
        requests = []
        inherited = []

        async def chat(messages, model, tools, **kwargs):
            if any(PURPOSE in m["content"] for m in messages if m["role"] == "user"):
                inherited.append(messages)
                return LLMCallResult(LLMResponse(content="child summary"), LLMUsage(input_tokens=301, output_tokens=5))
            if assignment(messages):
                requests.append(messages)
                return LLMCallResult(action("rest").response, LLMUsage(input_tokens=300, output_tokens=5))
            if llm.chat.await_count == 1:
                return result("fork", task="check")
            return action("rest")

        llm.chat.side_effect = chat
        async with open_main_session(home, config, None) as main:
            await main.send("PARENT_CONTEXT", delivery_id="start")
            store = CompactStore(home.runtime_sessions_root)
            sessions = SessionStore(home.runtime_sessions_root)
            while not inherited:
                await asyncio.sleep(.02)
            child = assignment(requests[0])["address"]
            while store.status(child).compact_count == 0:
                await asyncio.sleep(.02)
            window = window_fact(await sessions.journal(child).snapshot(child))
            context = load_document(FileArtifactGateway(sessions.root), child, window["context"])
            assert assignment(context["messages"]) == assignment(requests[0])
            assert len(requests) == 1
            assert inherited[0][:len(requests[0])] == requests[0]
            assert "PARENT_CONTEXT" in str(inherited[0])
            assert store.job("main") is None

    asyncio.run(asyncio.wait_for(run(), 20))
