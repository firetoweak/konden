"""Platform process ownership without command or recovery semantics."""
from __future__ import annotations

from pathlib import Path
import sys


def start_owned_process(argv, cwd: Path, environment, log_dir: Path, *, stdio=None):
    if sys.platform == "win32":
        from konden.execution.process_win import Running
    elif sys.platform in {"linux", "darwin"}:
        from konden.execution.process_owner import Running
    else:
        raise RuntimeError("Owned processes require Windows, Linux or macOS")
    return Running(argv, cwd, environment, log_dir, stdio=stdio)
