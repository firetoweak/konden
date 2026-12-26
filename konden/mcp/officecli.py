"""Launch the optional OfficeCLI MCP without allowing updates during a session."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess

RUNTIME = Path(__file__).resolve().parents[2] / ".tools/runtime"
EXECUTABLE = RUNTIME / "officecli" / ("officecli.exe" if os.name == "nt" else "officecli")


def main() -> None:
    chrome = RUNTIME / "chrome"
    environment = {
        **os.environ,
        "PATH": os.pathsep.join((str(chrome), os.environ.get("PATH", ""))),
        "OFFICECLI_SKIP_UPDATE": "1",
        "OFFICECLI_NO_AUTO_INSTALL": "1",
    }
    raise SystemExit(subprocess.call([str(EXECUTABLE), "mcp"], env=environment))


if __name__ == "__main__":
    main()
