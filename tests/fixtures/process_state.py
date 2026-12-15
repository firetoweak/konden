import os
from pathlib import Path
import subprocess
import sys


def gone(pid: int, *, allow_zombie: bool = False) -> bool:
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
        return allow_zombie and fields[0] == "Z"
    from konden.execution.local.windows_job import SYNCHRONIZE, _kernel32
    process = _kernel32.OpenProcess(SYNCHRONIZE, False, pid)
    if not process:
        return True
    try:
        return _kernel32.WaitForSingleObject(process, 0) == 0
    finally:
        _kernel32.CloseHandle(process)
