import asyncio
from base64 import b64encode
from hashlib import sha256
import json
import sys
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image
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
from konden.runtime import (
    AttemptOrphaned,
    CommandOutcomeReceived,
    DispatchAttemptStarted,
    DomainFactCommitted,
)
from tests.assistant.test_fork import assignment

pytestmark = [pytest.mark.process, pytest.mark.usefixtures("manual_self")]

WAIT = ("while (!(Test-Path release)) { Start-Sleep -Milliseconds 100 }; echo finished"
        if sys.platform == "win32" else "while [ ! -f release ]; do sleep .1; done; echo finished")


def action(name, /, **arguments):
    return LLMCallResult(LLMResponse(calls=(ToolCall("act", name, json.dumps(arguments)),)),
                         LLMUsage(input_tokens=100, output_tokens=20))


def _worker_with_cancelled_tool(*args):
    from konden.assistant.host.worker import worker_main

    with patch("konden.assistant.toolsets.ToolSurface.load", side_effect=asyncio.CancelledError):
        worker_main(*args)


def test_cancelled_tool_allows_retry_without_repeating_the_attempt(tmp_path, monkeypatch):
    monkeypatch.setattr("konden.assistant.host.supervisor.worker_main", _worker_with_cancelled_tool)

    async def run():
        llm = AsyncMock()
        llm.chat.side_effect = [
            action("load_toolset", toolset_id="builtin:commands"), action("rest"),
        ]
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        async with open_main_session(KondenHome(tmp_path), config, None) as main:
            await main.send("load", delivery_id="once")
            with pytest.raises(WorkerExited):
                await main.wait_idle()
            assert (await main.conversation())["failure"]
            await main.retry()
            await main.wait_idle()
            assert not (await main.conversation())["failure"]
            events = await main._host.store.journal("main").snapshot("main")
            lost, = (e.payload for e in events if isinstance(e.payload, AttemptOrphaned))
            assert [
                e.payload.attempt_id for e in events
                if isinstance(e.payload, DispatchAttemptStarted) and e.payload.command_id == lost.command_id
            ] == [lost.attempt_id]

    asyncio.run(asyncio.wait_for(run(), 40))


def test_large_foreground_output_can_be_read_without_rerunning_command(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        work = tmp_path / "workspace"
        work.mkdir()
        Image.new("RGB", (3, 3)).save(work / "plot.png")
        command = (
            'echo ($env:KONDEN_IMAGE + "plot.png"); '
            '[Console]::Out.Write("a"*20000 + "OUT_MIDDLE" + "b"*20000); '
            '[Console]::Error.Write("c"*20000 + "ERR_MIDDLE" + "d"*20000); exit 7'
            if sys.platform == "win32" else
            'echo "${KONDEN_IMAGE}plot.png"; '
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
            assert any(b["type"] == "image_url" for m in llm.chat.await_args.args[0]
                       if isinstance(m["content"], list) for b in m["content"])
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
            await main.send("inspect file", delivery_id="inspect", reply_to=update["id"], new_conversation=True)
            await main.wait_idle()
            view = await main.conversation()
            assert view["messages"][view["head"]]["parent"] == update["id"]
            assert "已切换对话" in str(llm.chat.await_args.args[0][-3])
            assert llm.chat.await_args.args[0][-2]["content"] == "inspect file"

    asyncio.run(asyncio.wait_for(run(), 40))


def test_retry_redelivers_background_result_without_rerunning_command(tmp_path):
    async def run():
        llm = AsyncMock()
        command = "Add-Content marker once" if sys.platform == "win32" else "echo once >> marker"
        llm.chat.side_effect = [
            action("load_toolset", toolset_id="builtin:commands"),
            action("execute_command", command=command, wait_seconds=0),
            action("rest"), action("rest"),
        ]
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        async with open_main_session(KondenHome(tmp_path), config, None) as main:
            with patch.object(main._host, "command_finished", side_effect=OSError("write failed")):
                await main.send("run once", delivery_id="once")
                await main.wait_idle()
                while not (await main.conversation())["failure"]:
                    await asyncio.sleep(.02)
            await main.retry()
            while llm.chat.await_count < 4:
                await asyncio.sleep(.02)
            await main.wait_idle()
            assert not (await main.conversation())["failure"]
            assert COMMAND_FINISHED in str(llm.chat.await_args.args[0])
            assert (tmp_path / "workspace" / "marker").read_text().splitlines() == ["once"]

    asyncio.run(asyncio.wait_for(run(), 40))


@pytest.mark.parametrize("root", ["main", "self"])
def test_parent_stop_terminates_background_without_reviving_child(tmp_path, root):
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
            async def trigger(key):
                if root == "self":
                    await main.dreams.request(key)
                else:
                    await main.send(key, delivery_id=key)
                await main._host.workers.wait_idle(root)

            await trigger("start")
            identity = await child
            journal = store.journal(identity)
            while not list(background_commands(await journal.snapshot(identity))):
                await asyncio.sleep(.05)
            parent_actions = iter([action("rest", target=identity, reason="stop"), action("rest")])
            await trigger("stop")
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
            await trigger("resume")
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


@pytest.mark.parametrize("background", [False, True])
def test_shell_images_reach_model_in_stdout_order_and_survive_restart(tmp_path, background):
    async def run():
        home = KondenHome(tmp_path)
        work = tmp_path / "workspace"
        work.mkdir()
        first, last = work / "图 1.png", work / "second.png"
        Image.new("RGB", (7, 4), "red").save(first)
        Image.new("RGB", (9, 4), "blue").save(last)
        (work / "invalid.png").write_bytes(b"not a png")
        command = (
            '''$p=$env:KONDEN_IMAGE; echo start; echo "${p}图 1.png"; '''
            + ('echo ("x"*5000); ' if background else '')
            + '''echo middle; echo "${p}invalid.png"; echo "${p}$pwd/second.png"; echo end'''
            if sys.platform == "win32" else
            '''p=$KONDEN_IMAGE; echo start; echo "${p}图 1.png"; '''
            + ("printf '%05000d\\n' 0; " if background else "")
            + '''echo middle; echo "${p}invalid.png"; echo "${p}$PWD/second.png"; echo end'''
        )
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        llm.chat.side_effect = [
            action("load_toolset", toolset_id="builtin:commands"),
            action("execute_command", command=command, wait_seconds=0 if background else 30),
            action("rest"), action("rest"),
        ]
        async with open_main_session(home, config, None) as main:
            await main.send("run", delivery_id="run")
            await main.wait_idle()
            if background:
                while llm.chat.await_count < 4:
                    await asyncio.sleep(.05)
                await main.wait_idle()
            messages = llm.chat.await_args.args[0]
            blocks, = [m["content"] for m in messages if isinstance(m["content"], list)
                       and any(b["type"] == "image_url" for b in m["content"])]
            images = [b for b in blocks if b["type"] == "image_url"]
            assert [b["image_url"]["url"] for b in images] == [
                "data:image/png;base64," + b64encode(path.read_bytes()).decode() for path in (first, last)
            ]
            before, after = (blocks.index(b) for b in images)
            assert "middle" in str(blocks[before+1:after])
            assert "invalid.png" in str(blocks[before+1:after])
            assert "end" in str(blocks[after+1:])
            if not background:
                assert "start" in str(blocks[:before])
            assert "image_offsets" not in str(messages)
        image_id = "sha256:" + sha256(first.read_bytes()).hexdigest()
        first.unlink()
        llm.chat.side_effect = [action("read_image", id=image_id), action("rest")]
        async with open_main_session(home, config, None) as main:
            await main.send("review", delivery_id="review")
            await main.wait_idle()
            assert "IMAGE_READ" in str(llm.chat.await_args.args[0])

    asyncio.run(asyncio.wait_for(run(), 45))
