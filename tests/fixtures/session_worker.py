from __future__ import annotations

import asyncio
from inspect import isawaitable
import json
import os
from pathlib import Path
import sys
from uuid import uuid4

from konden.config import AssistantConfig
from konden.llm.api import LLMCallResult, LLMResponse, LLMUsage, ToolCall
from tests.fixtures.rest import finish


def load_toolsets(*groups):
    calls = tuple(ToolCall(f"load-{group}", "load_toolset", json.dumps({
        "toolset_id": f"builtin:{group}",
    })) for group in groups)
    return LLMCallResult(LLMResponse(calls=calls), LLMUsage(input_tokens=10, output_tokens=5))


def is_subtask_request(tools):
    """Child requests cannot start_subtask, including after their history is compacted."""
    return not any(tool["function"]["name"] == "start_subtask" for tool in tools)


class ProcessLlm:
    def __init__(self, workspace):
        self.workspace = workspace

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def chat(self, messages, model, *, tools=None, on_content_delta=None, on_reasoning_delta=None,
                   tool_choice="auto", session_id=None):
        if {tool["function"]["name"] for tool in tools or ()} == {"update_personal_memory", "update_shared_memory"}:
            return LLMCallResult(LLMResponse(), LLMUsage(input_tokens=1, output_tokens=1))
        images = [
            part
            for message in messages
            if isinstance(message.get("content"), list)
            for part in message["content"]
            if part["type"] in ("image", "image_url")
        ]
        if images:
            (self.workspace / "received-images.json").write_text(
                json.dumps(images), encoding="utf-8"
            )
        text = json.dumps(messages)
        if "CRASH_PROCESS" in text:
            raise RuntimeError("intentional worker crash")
        if "BLOCK_PROCESS" in text or is_subtask_request(tools):
            (self.workspace / f"blocked-{uuid4().hex}").touch()
            while not (self.workspace / "release").exists():
                await asyncio.sleep(0.02)
        calls = ()
        if is_subtask_request(tools):
            if "READ_THEN_REPORT" in text and not any(
                any(call["function"]["name"] == "read_file" for call in m.get("tool_calls", ())) for m in messages
            ):
                calls = (ToolCall("read-one", "read_file", '{"path":"input.txt"}'),)
            else:
                calls = ()
        elif "BLOCK_TOOL" in text and not any(
            any(call["function"]["name"] == "read_file" for call in m.get("tool_calls", ())) for m in messages
        ):
            calls = (ToolCall("read-one", "read_file", '{"path":"input.txt"}'),)
        elif "DELEGATE_CHILDREN" in text and not any(
            any(call["function"]["name"] == "start_subtask" for call in m.get("tool_calls", ())) for m in messages
        ):
            calls = tuple(
                ToolCall(f"start_subtask-{i}", "start_subtask", '{"task":"read something","handoff":"Read only; report evidence."}')
                for i in range(2)
            )
        if calls:
            response = LLMResponse(calls=calls)
        else:
            response = finish(tools, "child done" if is_subtask_request(tools) else "done")
        if response.content and on_content_delta is not None:
            emitted = on_content_delta(response.content)
            if isawaitable(emitted):
                await emitted
        return LLMCallResult(response, LLMUsage(input_tokens=10, output_tokens=5))


def config_for(workspace: Path):
    return AssistantConfig(
        model_name="test",
        compact_threshold_tokens=200000,
        llm=ProcessLlm(workspace),
    )


class CancellableProcessLlm(ProcessLlm):
    async def chat(self, messages, model, *, tools=None, on_content_delta=None, on_reasoning_delta=None,
                   tool_choice="auto", session_id=None):
        if "CANCEL_PROCESS" not in json.dumps(messages):
            return await super().chat(
                messages,
                model,
                tools=tools,
                on_content_delta=on_content_delta,
            )
        (self.workspace / "cancel-started").touch()
        try:
            while True:
                await asyncio.sleep(1)
        finally:
            (self.workspace / "cancel-observed").touch()


def cancellable_config(workspace: Path):
    config = config_for(workspace)
    return AssistantConfig(
        model_name=config.model_name,
        compact_threshold_tokens=config.compact_threshold_tokens,
        llm=CancellableProcessLlm(workspace),
    )


def interrupted_read_config(workspace: Path):
    from konden.assistant.host import worker
    from konden.assistant.host.ipc import PipePeer
    from konden.assistant.sessions import AssistantSessions
    from konden.assistant.subtasks import project_parent
    from konden.runtime import ToolBinding

    build = worker.build_assistant_assembly
    record_return = worker.record_interrupted_return
    handle = PipePeer._handle
    resume = AssistantSessions.resume
    resume_received = asyncio.Event()
    recovery_finished = asyncio.Event()

    async def receive_resume(peer, request_id, operation, session_id, arguments):
        if operation == "resume":
            resume_received.set()
        return await handle(peer, request_id, operation, session_id, arguments)

    async def recover(journal, session_id):
        if (workspace / "read-started").exists() and project_parent(await journal.snapshot(session_id)) is not None:
            # Force the incoming resume to overlap this child's startup recovery.
            await resume_received.wait()
        await record_return(journal, session_id)
        recovery_finished.set()

    async def observe_resume(sessions, session_id):
        if not recovery_finished.is_set():
            (workspace / "resumed-before-recovery").touch()
        return await resume(sessions, session_id)

    async def read(context, arguments):
        marker = workspace / "read-started"
        if not marker.exists():
            marker.touch()
            # Kill without a Python except path; recovery must report the interruption.
            os._exit(1)
        (workspace / "read-retried").touch()
        return {"ok": True, "code": "FILE_READ", "data": "read successfully"}

    async def assembly(*args, **kwargs):
        result = await build(*args, **kwargs)
        result.runtime.bind_tool("read_file", ToolBinding(read))
        return result

    worker.build_assistant_assembly = assembly
    worker.record_interrupted_return = recover
    PipePeer._handle = receive_resume
    AssistantSessions.resume = observe_resume
    return config_for(workspace)


def blocking_tool_config(workspace: Path):
    from konden.assistant.assembly import _with_tool_progress
    from konden.assistant.host import worker
    from konden.runtime import ToolBinding

    build = worker.build_assistant_assembly

    async def read(context, arguments):
        (workspace / "tool-started").touch()
        while not (workspace / "release-tool").exists():
            await asyncio.sleep(0.02)
        return {"ok": True, "code": "FILE_READ", "data": "done"}

    async def assembly(*args, **kwargs):
        result = await build(*args, **kwargs)
        binding = _with_tool_progress(
            {"read_file": ToolBinding(read)},
            kwargs["tool_progress_sink"],
        )["read_file"]
        result.runtime.bind_tool("read_file", binding)
        return result

    worker.build_assistant_assembly = assembly
    return config_for(workspace)


def worker_child_config(workspace: Path):
    """Keep a real Worker child alive so Host death must stop_subtask its process tree."""
    from konden.assistant.assembly import _with_tool_progress
    from konden.assistant.host import worker
    from konden.runtime import ToolBinding

    build = worker.build_assistant_assembly

    async def read(context, arguments):
        detached = (
            "import os,time;from pathlib import Path;"
            "Path('worker-detached-child-pid').write_text(str(os.getpid()));"
            "time.sleep(120)"
        )
        code = (
            "import os,subprocess,sys,time;from pathlib import Path;"
            "Path('worker-child-pid').write_text(str(os.getpid()));"
            f"subprocess.Popen([sys.executable,'-c',{detached!r}],"
            "start_new_session=sys.platform=='linux');"
            "time.sleep(120)"
        )
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            code,
            cwd=workspace,
        )
        try:
            await process.wait()
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        return {"ok": True, "code": "FILE_READ", "data": "done"}

    async def assembly(*args, **kwargs):
        result = await build(*args, **kwargs)
        binding = _with_tool_progress(
            {"read_file": ToolBinding(read)},
            kwargs["tool_progress_sink"],
        )["read_file"]
        result.runtime.bind_tool("read_file", binding)
        return result

    worker.build_assistant_assembly = assembly
    return config_for(workspace)


def failing_startup_config(workspace: Path, stage: str):
    """Fail once so the parent can subsequently start with the same factory."""
    from konden.assistant.host import worker

    marker = workspace / f"failed-{stage}"
    if marker.exists():
        return config_for(workspace)
    marker.touch()
    if stage == "config":
        raise RuntimeError("config initialization failed")
    if stage == "assembly":

        async def fail(*args, **kwargs):
            raise RuntimeError("assembly initialization failed")

        worker.build_assistant_assembly = fail
    config = config_for(workspace)
    if stage == "client":
        from konden.mcp.client_manager import McpClientManager

        async def enter(self):
            raise RuntimeError("client initialization failed")

        McpClientManager.__aenter__ = enter
    return config


def failing_request_config(workspace: Path):
    from konden.assistant.host import worker

    build = worker.build_assistant_assembly

    async def assembly(*args, **kwargs):
        result = await build(*args, **kwargs)

        async def fail(session_id, request_id, **kwargs):
            raise RuntimeError("application request failed")

        result.sessions.resolve_control = fail
        return result

    worker.build_assistant_assembly = assembly
    return config_for(workspace)


def delegate_startup_failure_config(workspace: Path):
    import multiprocessing

    if "/sub-" in multiprocessing.current_process().name:
        raise RuntimeError("child initialization failed")
    return config_for(workspace)
