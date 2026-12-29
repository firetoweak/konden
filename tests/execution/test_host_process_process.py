"""Owned process lifetime through the same Host port used by tools."""
import asyncio
import os
import shlex
import sys
from unittest.mock import patch

import pytest

from konden.execution.processes import CommandManager

pytestmark = [pytest.mark.process, pytest.mark.skipif(sys.platform not in {"win32", "linux", "darwin"}, reason="Windows, Linux or macOS owned processes")]


def shell(*args):
    if os.name != "nt":
        return shlex.join(str(arg) for arg in args)
    return "& " + " ".join("'" + str(arg).replace("'", "''") + "'" for arg in args)


async def until(predicate):
    async with asyncio.timeout(15):
        while not await predicate():
            await asyncio.sleep(.03)


def test_owned_process_output_exit_and_session_isolation(tmp_path):
    async def scenario():
        manager = CommandManager(tmp_path / "logs", os.environ)
        try:
            entry = await manager.execute("a", "writer", shell(sys.executable, "-u", "-c", "import time;print('READY');time.sleep(60)"), tmp_path, 0)
            identity = entry["command_id"]
            async def ready():
                result = await manager.read("a", identity, 0, 0)
                return "READY" in result["stdout"]["content"]
            await until(ready)
            assert (await manager.read("a", identity, 0, 0))["state"] == "running"
            assert await manager.read("b", identity, 0, 0) is None
            assert await manager.stop("b", identity) is None
            assert await manager.list("b") == []
            stopped = await manager.stop("a", identity)
            assert stopped["state"] == "stopped"
            assert (await manager.read("a", identity, 0, 0))["stdout"]["content"].strip() == "READY"
            assert await manager.stop("a", identity) == stopped
            exited = await manager.execute("a", "exit", shell(sys.executable, "-c", "import sys;print('HEAD'+'汉'*12000+'TAIL');sys.exit(23)") + ("; exit $LASTEXITCODE" if os.name == "nt" else ""), tmp_path, 0)
            async def finished():
                return (await manager.read("a", exited["command_id"], 0, 0))["state"] == "completed"
            await until(finished)
            assert (await manager.list("a"))[-1]["exit_code"] == 23
            result = await manager.wait("a", exited["command_id"])
            assert result["stdout"]["truncated"]
            assert "HEAD" not in result["stdout"]["content"]
            assert result["stdout"]["content"].rstrip().endswith("TAIL")
            page = await manager.read("a", exited["command_id"], 0, 0)
            assert page["stdout"]["has_more"]
            following = await manager.read("a", exited["command_id"], page["stdout"]["next_offset"], 0)
            assert following["stdout"]["content"].startswith("汉")
            assert "�" not in following["stdout"]["content"]
        finally:
            await manager.close()
    asyncio.run(scenario())


def test_descendant_outlives_shell_until_owner_stops_job(tmp_path):
    async def scenario():
        manager = CommandManager(tmp_path / "logs", os.environ)
        try:
            code = (
                "import subprocess,sys;subprocess.Popen([sys.executable,'-u','-c',"
                "\"import time;from pathlib import Path;Path('child-ready').touch();time.sleep(60)\"],"
                "stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)"
            )
            entry = await manager.execute("a", "tree", shell(sys.executable, "-c", code), tmp_path, 0)
            async def ready():
                if os.name == "nt":
                    from konden.execution.process_win import wait_object
                    exited = wait_object(manager._commands[entry["command_id"]].running.info.process, 0) == 0
                else:
                    owned = manager._commands[entry["command_id"]]
                    async with owned.lock:
                        exited = await asyncio.to_thread(owned.running.poll, leader_only=True) is not None
                return (tmp_path / "child-ready").exists() and exited
            await until(ready)
            assert (await manager.list("a"))[0]["state"] == "running"
            await manager.close()
            assert (await manager.list("a"))[0]["state"] == "stopped"
            with pytest.raises(RuntimeError, match="closed"):
                await manager.execute("a", "cancelled", "echo x", tmp_path, 0)
        finally:
            await manager.close()
    asyncio.run(scenario())


def test_cancelled_worker_leaves_created_command_queryable(tmp_path):
    import threading
    if os.name == "nt":
        from konden.execution.process_win import Running
        module = "konden.execution.process_win"
    else:
        from konden.execution.process_owner import Running
        module = "konden.execution.process_owner"
    async def scenario():
        manager = CommandManager(tmp_path / "logs", os.environ)
        spawned, release = threading.Event(), threading.Event()
        processes = []
        def held_spawn(*args, **kwargs):
            running = Running(*args, **kwargs)
            processes.append(running)
            spawned.set()
            assert release.wait(10)
            return running
        try:
            with patch(module + ".Running", held_spawn):
                pending = asyncio.create_task(manager.execute("a", "cancelled", "Start-Sleep -Seconds 60" if os.name == "nt" else "sleep 60", tmp_path, 0))
                async def created():
                    return spawned.is_set()
                try:
                    await until(created)
                    pending.cancel()
                finally:
                    release.set()
                with pytest.raises(asyncio.CancelledError):
                    await pending
            # A dead Worker does not revoke Host ownership or relaunch the command.
            result = await manager.lookup("a", "cancelled")
            assert result["state"] == "running"
            await manager.stop("a", result["command_id"])
            assert (await manager.lookup("a", result["command_id"]))["state"] == "stopped"
        finally:
            release.set()
            await manager.close()
    asyncio.run(scenario())


def test_stopped_command_restores_image_without_reopening_source(tmp_path):
    async def scenario():
        source = tmp_path / "original"
        source.write_bytes(b"first")
        captured = []

        def snapshot(session, path):
            captured.append((session, path))
            return {"id": path.read_text()}

        root = tmp_path / "logs"
        manager = CommandManager(root, os.environ, snapshot_image=snapshot)
        command = shell(sys.executable, "-u", "-c", (
            "import os,time; p=os.environ['KONDEN_IMAGE']; print('ordinary '+p+'original'); "
            "print(p+'original'); print('ready'); time.sleep(60)"
        ))
        try:
            await manager.execute("session", "job", command, tmp_path, 0)

            async def ready():
                log = await manager.read("session", "job", 0, 0)
                return "ready" in log["stdout"]["content"]

            await until(ready)
            assert captured == []
            reference = await manager.stop("session", "job")
            assert reference["state"] == "stopped"
        finally:
            await manager.close()

        source.write_bytes(b"second")
        restored = CommandManager(root, os.environ, snapshot_image=snapshot)
        try:
            await restored.restore("session", reference)
            result = await restored.wait("session", "job")
            assert result["images"] == [{"id": "first"}]
            assert captured == [("session", source)]
            assert result["stdout"]["content"].startswith("ordinary ")
        finally:
            await restored.close()

    asyncio.run(scenario())
