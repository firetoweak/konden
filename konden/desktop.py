"""Windows desktop owns one loopback server for the lifetime of its window."""
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import uvicorn

DESKTOP = Path(__file__).resolve().parents[1] / "desktop"
ELECTRON = DESKTOP / "node_modules/electron/dist/electron.exe"


def prepare_desktop(home: Path) -> None:
    if not ELECTRON.is_file():
        raise SystemExit("请先运行 scripts/setup.ps1 安装 Windows 桌面版。")
    directory = home / "desktop"
    directory.mkdir(parents=True, exist_ok=True)
    os.environ["KONDEN_DESKTOP_LINK"] = str(directory / f"{uuid4().hex}.json")


class DesktopServer(uvicorn.Server):
    def __init__(self, config, *, connections_path: Path):
        super().__init__(config)
        self._connections = connections_path.resolve()

    async def main_loop(self):
        # Uvicorn has already acquired the home and bound its own listener.
        port = self.servers[0].sockets[0].getsockname()[1]
        link = Path(os.environ["KONDEN_DESKTOP_LINK"])
        command = [ELECTRON, DESKTOP, f"http://127.0.0.1:{port}", f"--user-data-dir={link.parent / 'profile'}"]
        try:
            environment = {**os.environ, "KONDEN_DESKTOP_PYTHON": sys.executable,
                           "KONDEN_DESKTOP_CONNECTIONS": str(self._connections)}
            with subprocess.Popen(command, env=environment) as window:
                self.window = window
                try:
                    await super().main_loop()
                finally:
                    if window.poll() is None:
                        window.terminate()
        except OSError:
            await self.shutdown()
            raise
        finally:
            link.unlink(missing_ok=True)
        if window.returncode and not self.should_exit:
            await self.shutdown()
            raise SystemExit(f"Konden 桌面窗口异常退出（{window.returncode}）")

    async def on_tick(self, counter):
        return self.window.poll() is not None or await super().on_tick(counter)
