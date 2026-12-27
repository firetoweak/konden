import asyncio
import json
import sys
from unittest.mock import AsyncMock, Mock

import pytest

from konden.assistant.commands import COMMAND_FINISHED, background_commands
from konden.assistant.context.projection import SYSTEM_EVENT_TAG, unwrap_xml
from konden.assistant.conversation import Page
from konden.assistant.host.session_store import SessionStore
from konden.assistant.host.supervisor import WorkerExited
from konden.assistant.main import open_main_session
from konden.config import AssistantConfig
from konden.llm.api import LLMCallResult, LLMResponse, LLMUsage, ToolCall
from konden.paths import KondenHome
from konden.runtime import CommandOutcomeReceived, DomainFactCommitted
from tests.assistant.test_fork import assignment

pytestmark = [pytest.mark.process, pytest.mark.usefixtures("manual_self")]

WAIT = ("while (!(Test-Path release)) { Start-Sleep -Milliseconds 100 }; echo finished"
        if sys.platform == "win32" else "while [ ! -f release ]; do sleep .1; done; echo finished")


def action(name, /, **arguments):
    return LLMCallResult(LLMResponse(calls=(ToolCall("act", name, json.dumps(arguments)),)),
                         LLMUsage(input_tokens=100, output_tokens=20))


def test_large_foreground_output_can_be_read_without_rerunning_command(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        command = (
            '[Console]::Out.Write("a"*20000 + "OUT_MIDDLE" + "b"*20000); '
            '[Console]::Error.Write("c"*20000 + "ERR_MIDDLE" + "d"*20000); exit 7'
            if sys.platform == "win32" else
            "printf '%020000dOUT_MIDDLE%020000d' 1 2; printf '%020000dERR_MIDDLE%020000d' 3 4 >&2; exit 7"
        )
        llm.chat.side_effect = [
            action("load_toolset", toolset_id="builtin:commands"),
            action("execute_command", command=command, wait_seconds=30),
            action("rest"),
        ]
        async with open_main_session(home, config, None) as main:
            await main.send("run", delivery_id="run")
            await main.wait_idle()
            journal = await main._host.store.journal("main").snapshot("main")
            outcome, = (e.payload.outcome.value for e in journal if isinstance(e.payload, CommandOutcomeReceived)
                        and e.payload.outcome.value.get("code") == "COMMAND_EXIT_NONZERO")
            assert outcome["data"]["externalized"]
            ref = outcome["data"]["reference"]
            assert ref in str(llm.chat.await_args.args[0])
        llm.chat.side_effect = [action("read_content", reference=ref, query="_MIDDLE"), action("rest")]
        async with open_main_session(home, config, None) as main:
            await main.send("read", delivery_id="read")
            await main.wait_idle()
            page = next(json.loads(m["content"]) for m in reversed(llm.chat.await_args.args[0])
                        if m["role"] == "tool")
            assert [s in str(page["data"]["fragments"]) for s in ("OUT_MIDDLE", "ERR_MIDDLE")] == [True, True]

    asyncio.run(asyncio.wait_for(run(), 40))


def test_late_command_returns_to_original_message_once_across_restart(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        sink = Mock()
        llm.chat.side_effect = [
            action("load_toolset", toolset_id="builtin:commands"),
            action("execute_command", command=WAIT, wait_seconds=0),
            action("rest"),
            action("send_message", recipient="user", text="new topic"),
            action("rest"),
            action("rest"),
            action("send_file", path="release", text="old result"),
            action("rest"),
            action("rest"),
            action("rest"),
        ]
        async with open_main_session(home, config, sink) as main:
            await main.send("run", delivery_id="old")
            await main.wait_idle()
            assert "COMMAND_BACKGROUND" in str(llm.chat.await_args.args[0])
            # Handoff ended foreground waiting. It must not have stopped the process.
            running, = await main._host.commands.manager.list("main")
            assert running["state"] == "running"
            anchor = (await main.conversation())["head"]
            await main.send("change topic", delivery_id="new", new_conversation=True)
            await main.wait_idle()
            second = (await main.conversation())["active"]
            await main.send("before completion", delivery_id="early", reply_to=anchor)
            await main.wait_idle()
            assert "已切换对话" in str(llm.chat.await_args.args[0][-3])
            assert "run" in llm.chat.await_args.args[0][-2]["content"]
            (tmp_path / "workspace" / "release").touch()
            while sink.call_count < 2:
                await asyncio.sleep(.05)
            await main.wait_idle()
            completion, = (
                json.loads(unwrap_xml(m["content"], SYSTEM_EVENT_TAG))["data"]
                for m in llm.chat.await_args.args[0]
                if m["role"] == "user" and COMMAND_FINISHED in str(m["content"])
            )
            assert completion["state"] == "completed" and completion["stdout"]["content"].strip() == "finished"
        async with open_main_session(home, config, sink) as main:
            await main.wait_idle()
            original, early, update = (await main.conversation())["messages"].values()
            newer, reply = (await main.conversation(page=Page(topic=second)))["messages"].values()
            assert early["parent"] == anchor
            assert update["parent"] == original["id"] and update["keepTail"]
            assert update["text"] == "old result"
            assert update["attachments"][0]["name"] == "release"
            assert not reply["attachments"]
            assert newer["text"] == "change topic"
            assert reply["text"] == "new topic"
            assert llm.chat.await_count == 8
            await main.send("after completion", delivery_id="late", reply_to=anchor)
            await main.wait_idle()
            assert "已切换对话" not in str(llm.chat.await_args.args[0][-3])
            assert llm.chat.await_args.args[0][-2]["content"] == "after completion"
            # An explicit continuation and a bookmark must address the actual delivery.
            await main.bookmark(update["id"], True, delivery_id="save-result")
            await main.send("inspect file", delivery_id="inspect", reply_to=update["id"])
            await main.wait_idle()
            view = await main.conversation()
            assert view["marks"][0] == update["id"]
            assert view["messages"][view["head"]]["parent"] == update["id"]
            assert "已切换对话" in str(llm.chat.await_args.args[0][-3])
            assert llm.chat.await_args.args[0][-2]["content"] == "inspect file"

    asyncio.run(asyncio.wait_for(run(), 40))


def test_parent_stop_terminates_background_without_reviving_child(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        store = SessionStore(home.runtime_sessions_root)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        child = asyncio.Future()
        parent_actions = iter([action("delegate", task="run"), action("rest")])
        worker_actions = iter([action("load_toolset", toolset_id="builtin:commands"),
                               action("execute_command", command=WAIT, wait_seconds=0), action("rest")])

        async def chat(messages, model, **kwargs):
            origin = assignment(messages)
            if origin is None:
                return next(parent_actions)
            if not child.done():
                child.set_result(origin["address"])
            return next(worker_actions)

        llm.chat.side_effect = chat
        async with open_main_session(home, config, Mock()) as main:
            await main.send("start", delivery_id="start")
            await main.wait_idle()
            identity = await child
            journal = store.journal(identity)
            while not list(background_commands(await journal.snapshot(identity))):
                await asyncio.sleep(.05)
            parent_actions = iter([action("rest", target=identity, reason="stop"), action("rest")])
            await main.send("stop", delivery_id="stop")
            await main.wait_idle()
            while True:
                facts = [e.payload for e in await journal.snapshot(identity)
                         if isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == COMMAND_FINISHED]
                if facts:
                    break
                await asyncio.sleep(.05)
            assert facts[0].data["state"] == "stopped"
            assert not facts[0].requests_decision

            # Closing the old work must not permanently disable the session's shell.
            parent_actions = iter([action("send", target=identity, text="fresh work"), action("rest")])
            worker_actions = iter([action("execute_command", command="echo fresh"), action("rest")])
            await main.send("resume", delivery_id="resume")
            await main.wait_idle()
            while not any(isinstance(e.payload, CommandOutcomeReceived)
                          and "COMMAND_COMPLETED" in str(e.payload.outcome.value)
                          for e in await journal.snapshot(identity)):
                await asyncio.sleep(.05)

    asyncio.run(asyncio.wait_for(run(), 40))


def test_worker_loss_recovers_inflight_command_without_starting_it_twice(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        marker = tmp_path / "workspace" / "started"
        command = ("Add-Content started once; " if sys.platform == "win32" else "echo once >> started; ") + WAIT
        llm.chat.side_effect = [
            action("load_toolset", toolset_id="builtin:commands"),
            action("execute_command", command=command, wait_seconds=30),
            action("rest"),
            action("rest"),
        ]
        async with open_main_session(home, config, None) as main:
            await main.send("run once", delivery_id="once")
            while not marker.exists():
                await asyncio.sleep(.02)
            original = main._host.workers.live["main"].process
            pid = original.pid
            original.kill()
            with pytest.raises(WorkerExited):
                await main.wait_idle()
            assert (await main.conversation())["failure"]
            await main.retry()
            await main.wait_idle()
            assert main._host.workers.live["main"].process.pid != pid
            assert "COMMAND_BACKGROUND" in str(llm.chat.await_args.args[0])
            (marker.parent / "release").touch()
            while llm.chat.await_count < 4:
                await asyncio.sleep(.02)
            await main.wait_idle()
            assert COMMAND_FINISHED in str(llm.chat.await_args.args[0])
            assert marker.read_text().splitlines() == ["once"]
            assert len((await main.conversation())["messages"]) == 1
            assert not (await main.conversation())["failure"]

    asyncio.run(asyncio.wait_for(run(), 40))
