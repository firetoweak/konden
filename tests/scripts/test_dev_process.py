import asyncio
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from unittest.mock import patch

import pytest
import uvicorn

import web_chat


def _process_gone(pid):
    if sys.platform == "darwin":
        state = subprocess.run(
            ["/bin/ps", "-p", str(pid), "-o", "stat="],
            capture_output=True,
            text=True,
            check=False,
        )
        if state.returncode == 1:
            return True
        state.check_returncode()
        return state.stdout.strip().startswith("Z")
    if os.name != "nt":
        return not Path("/proc", str(pid)).exists()
    from konden.execution.local.windows_job import SYNCHRONIZE, _kernel32
    process = _kernel32.OpenProcess(SYNCHRONIZE, False, pid)
    if not process:
        return True
    try:
        return _kernel32.WaitForSingleObject(process, 0) == 0
    finally:
        _kernel32.CloseHandle(process)


def _until(predicate):
    deadline = time.monotonic() + 30
    while not predicate():
        if time.monotonic() > deadline:
            raise TimeoutError("development process lifecycle condition did not become true")
        time.sleep(.03)


@pytest.mark.process
def test_dev_entrypoint_forwards_arguments_from_another_directory(tmp_path, prepared_application):
    source = Path(__file__).resolve().parents[2]
    root = prepared_application
    # Argument forwarding needs a prepared entrypoint, but never starts Vite.
    vite = root / "web/node_modules/vite/bin/vite.js"
    vite.parent.mkdir(parents=True)
    vite.write_text("throw new Error('Argument help must not start Vite');", encoding="utf-8")
    if os.name == "nt":
        shell = shutil.which("powershell")
        command = [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(root / "scripts/dev.ps1"), "--help"]
    else:
        shell = shutil.which("sh")
        command = [shell, str(root / "scripts/dev.sh"), "--help"]
    assert shell is not None, "Development launcher requires the platform shell"
    environment = {**os.environ, "PYTHONPATH": str(source), "KONDEN_HOME": str(tmp_path / "home"), "PYTHONUTF8": "1"}
    environment.pop("KONDEN_CONFIG", None)
    result = subprocess.run(command, cwd=tmp_path, env=environment, capture_output=True,
                            text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stderr
    assert "--workspace" in result.stdout
    assert "--dev" in result.stdout


@pytest.mark.process
def test_killed_dev_host_reclaims_vite_tree(tmp_path, prepared_application):
    node = shutil.which("node")
    assert node is not None, "Development launcher requires Node.js"
    root = prepared_application
    marker = tmp_path / "vite-pids"
    vite = root / "web/node_modules/vite/bin/vite.js"
    vite.parent.mkdir(parents=True)
    vite.write_text(
        "const {spawn}=require('child_process');"
        "const fs=require('fs');"
        "const child=spawn(process.execPath,['-e','setInterval(()=>{},1000)']);"
        "fs.writeFileSync(process.env.KONDEN_TEST_MARKER,`${process.pid},${child.pid}`);"
        "setInterval(()=>{},1000);",
        encoding="utf-8",
    )
    environment = {
        **os.environ,
        "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
        "KONDEN_HOME": str(tmp_path / "home"),
        "KONDEN_TEST_MARKER": str(marker),
        "PYTHONUTF8": "1",
    }
    environment.pop("KONDEN_CONFIG", None)
    with (tmp_path / "host.log").open("wb") as log:
        host = subprocess.Popen(
            [sys.executable, "-m", "scripts.launch", "--dev", "--port", "0"],
            cwd=root,
            env=environment,
            stdout=log,
            stderr=log,
        )
        pids = []
        try:
            _until(marker.exists)
            pids = [int(value) for value in marker.read_text().split(",")]
            host.kill()
            host.wait(timeout=15)
            _until(lambda: all(_process_gone(pid) for pid in pids))
        finally:
            if host.poll() is None:
                host.kill()
                host.wait(timeout=15)
            for pid in pids:
                if not _process_gone(pid):
                    os.kill(pid, 9)


@pytest.mark.process
def test_dev_server_event_loop_supports_async_subprocesses():
    # Developer startup must support local CLI/MCP subprocess calls on Windows.
    with patch("web_chat.start_owned_process"), \
         patch("web_chat.TemporaryDirectory"), \
         patch("web_chat.shutil.which", return_value="node"), \
         patch("web_chat.uvicorn.run") as run:
        web_chat.main(["--dev"])
    config = uvicorn.Config(*run.call_args.args, **run.call_args.kwargs)

    async def scenario():
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-c", "print('dev-subprocess-ok')", stdout=asyncio.subprocess.PIPE,
        )
        output, _ = await process.communicate()
        assert process.returncode == 0
        assert output.strip() == b"dev-subprocess-ok"

    with asyncio.Runner(loop_factory=config.get_loop_factory()) as runner:
        runner.run(scenario())
