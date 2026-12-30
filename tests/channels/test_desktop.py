import asyncio
import sys

from fastapi import FastAPI
import pytest
import uvicorn

from konden import desktop


@pytest.mark.process
@pytest.mark.parametrize("exit_code", [0, 7])
def test_window_gets_live_listener_and_releases_server_on_exit(tmp_path, monkeypatch, exit_code):
    # A window must never navigate to a guessed port or strand a server after a crash.
    probe = tmp_path / "window.py"
    probe.write_text(f"""
import os, sys, urllib.request
from pathlib import Path
assert os.environ["KONDEN_DESKTOP_PYTHON"] == sys.executable
assert Path(os.environ["KONDEN_DESKTOP_CONNECTIONS"]) == Path({str(tmp_path / "private" / "connections.json")!r})
with urllib.request.urlopen(sys.argv[1], timeout=5) as response:
    Path(os.environ["KONDEN_DESKTOP_LINK"]).write_bytes(response.read())
sys.exit({exit_code})
""")
    monkeypatch.setattr(desktop, "ELECTRON", sys.executable)
    monkeypatch.setattr(desktop, "DESKTOP", probe)
    link = tmp_path / "endpoint.json"
    monkeypatch.setenv("KONDEN_DESKTOP_LINK", str(link))
    app = FastAPI()
    visits = []

    @app.get("/")
    async def opened():
        visits.append(True)
        return "ready"

    server = desktop.DesktopServer(uvicorn.Config(app, host="127.0.0.1", port=0, access_log=False),
                                   connections_path=tmp_path / "private" / "connections.json")
    if exit_code:
        with pytest.raises(SystemExit, match=str(exit_code)):
            asyncio.run(asyncio.wait_for(server.serve(), timeout=10))
    else:
        asyncio.run(asyncio.wait_for(server.serve(), timeout=10))
    assert visits == [True]
    assert not link.exists()
    assert not server.servers[0].is_serving()
