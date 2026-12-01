"""Worker-owned subprocesses share the Worker's Host lifetime boundary."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

pytestmark = [
    pytest.mark.process,
    pytest.mark.skipif(
        sys.platform not in {"win32", "linux", "darwin"},
        reason="Windows, Linux or macOS Worker ownership",
    ),
]


def gone(pid: int) -> bool:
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
        stat = Path("/proc", str(pid), "stat")
        try:
            fields = stat.read_text(encoding="utf-8").rsplit(")", 1)[1].split()
        except FileNotFoundError:
            return True
        return fields[0] == "Z"
    from konden.execution.local.windows_job import SYNCHRONIZE, _kernel32
    process = _kernel32.OpenProcess(SYNCHRONIZE, False, pid)
    if not process:
        return True
    try:
        return _kernel32.WaitForSingleObject(process, 0) == 0
    finally:
        _kernel32.CloseHandle(process)


def until(predicate) -> None:
    deadline = time.monotonic() + 30
    while not predicate():
        if time.monotonic() > deadline:
            raise TimeoutError("Worker process tree did not reach the expected state")
        time.sleep(0.03)


def test_killed_host_reclaims_worker_owned_process_tree(tmp_path):
    root = Path(__file__).resolve().parents[2]
    environment = {**os.environ, "PYTHONPATH": str(root), "KONDEN_HOME": str(tmp_path / "home")}
    with (tmp_path / "host.log").open("wb") as log:
        host = subprocess.Popen(
            [sys.executable, "-m", "tests.fixtures.worker_child_host", str(tmp_path)],
            cwd=root,
            env=environment,
            stdout=log,
            stderr=log,
        )
        pids = []
        try:
            until(lambda: (tmp_path / "ready").exists())
            pids = [
                int((tmp_path / name).read_text())
                for name in (
                    "worker-pid",
                    "worker-child-pid",
                    "worker-detached-child-pid",
                )
            ]
            host.kill()
            host.wait(timeout=15)
            until(lambda: all(gone(pid) for pid in pids))
        finally:
            if host.poll() is None:
                host.kill()
                host.wait(timeout=15)
            for pid in pids:
                if not gone(pid):
                    os.kill(pid, 9)
