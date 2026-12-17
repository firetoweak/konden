#!/usr/bin/env python3
"""Read-only check that a konden Web process is the instance this run started."""

from __future__ import annotations

import argparse
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.request


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    parser.add_argument("--connections", required=True, type=Path)
    parser.add_argument("--url", required=True, help="Web origin, for example http://127.0.0.1:8876")
    parser.add_argument("--home", required=True, type=Path, help="KONDEN_HOME for this run")
    parser.add_argument("--pid-file", required=True, type=Path, help="pid file written by Launch")
    parser.add_argument("--timeout", type=float, default=10)
    parser.add_argument("--require-model", action="store_true")
    args = parser.parse_args()

    url = args.url.rstrip("/")
    home = args.home.expanduser().resolve()
    report: dict = {
        "ok": False,
        "url": url,
        "home": str(home),
        "blockers": [],
        "warnings": [],
    }

    pid = read_pid(args.pid_file, report)
    if pid is not None:
        report["pid"] = pid
        inspect_process(pid, home, report)

    frontend = http_text(url + "/", args.timeout, report, "frontend")
    report["frontend_title_ok"] = frontend is not None and "<title>konden · 主线</title>" in frontend
    if frontend is not None and not report["frontend_title_ok"]:
        report["blockers"].append("GET / did not return the konden page; build web/dist and restart this process")

    view = http_json(url + "/api/conversation", args.timeout, report, "conversation")
    check_conversation(view, home, report)
    if not args.model and isinstance(view, dict) and view.get("modelSettings"):
        settings = http_json(url + "/api/model-settings", args.timeout, report, "model settings")
        if settings and settings.get("selected"):
            args.model = settings["selected"]["model"]
    report["model"] = args.model
    report["live_model_ready"] = configured(args.model, args.connections)
    if args.require_model and not report.get("live_model_ready"):
        report["blockers"].append("no configured provider for the default model")

    report["ok"] = not report["blockers"]
    json.dump(report, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0 if report["ok"] else 1


def read_pid(path: Path, report: dict) -> int | None:
    try:
        text = path.read_text(encoding="utf-8").strip()
        pid = int(text)
    except (OSError, ValueError) as error:
        report["blockers"].append(f"pid file is not a single integer: {path} ({error})")
        return None
    if pid <= 0:
        report["blockers"].append(f"pid file is not a live pid: {path}")
        return None
    if os.name == "nt":
        # os.kill(pid, 0) on Windows sends CTRL_C_EVENT, so query the process instead.
        if not windows_process_alive(pid):
            report["blockers"].append(f"pid {pid} is not running")
            return None
        return pid
    try:
        os.kill(pid, 0)
    except OSError as error:
        report["blockers"].append(f"pid {pid} is not running ({error})")
        return None
    return pid


def windows_process_alive(pid: int) -> bool:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        code = wintypes.DWORD()
        return bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def windows_command_line(pid: int) -> str | None:
    result = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command",
         f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine"],
        capture_output=True, text=True, timeout=30,
    )
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def inspect_process(pid: int, home: Path, report: dict) -> None:
    if os.name == "nt":
        cmdline = windows_command_line(pid)
        report["pid_cmdline_has_web"] = cmdline is not None and "konden.web" in cmdline
        if not report["pid_cmdline_has_web"]:
            report["blockers"].append(f"pid {pid} is not konden.web")
        # Windows exposes no other process's environment; home is checked through the API below.
        report["home_matches_process"] = None
        report["warnings"].append("Windows: process KONDEN_HOME is not readable; home is checked against the main Journal")
        return
    proc = Path("/proc") / str(pid)
    if not proc.is_dir():
        report["pid_cmdline_has_web"] = None
        report["home_matches_process"] = None
        report["warnings"].append("process environment was not read; confirm the API home below")
        return
    cmdline = (proc / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
    report["pid_cmdline_has_web"] = "konden.web" in cmdline
    if not report["pid_cmdline_has_web"]:
        report["blockers"].append(f"pid {pid} is not konden.web")
    actual = process_env(pid, "KONDEN_HOME")
    report["process_home"] = actual
    report["home_matches_process"] = actual is not None and Path(actual).resolve() == home
    if not report["home_matches_process"]:
        report["blockers"].append("process KONDEN_HOME does not match --home")


def process_env(pid: int, name: str) -> str | None:
    raw = (Path("/proc") / str(pid) / "environ").read_bytes()
    prefix = f"{name}=".encode()
    for item in raw.split(b"\0"):
        if item.startswith(prefix):
            return item[len(prefix):].decode("utf-8", "replace")
    return None


def http_text(url: str, timeout: float, report: dict, label: str) -> str | None:
    try:
        request = urllib.request.Request(url, headers={"X-Konden": "1"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            charset = response.headers.get_content_charset() or "utf-8"
            return response.read().decode(charset, "replace")
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        report["blockers"].append(f"{label} request failed: {error}")
        return None


def http_json(url: str, timeout: float, report: dict, label: str):
    body = http_text(url, timeout, report, label)
    if body is None:
        return None
    try:
        return json.loads(body)
    except json.JSONDecodeError as error:
        report["blockers"].append(f"{label} response is not JSON: {error}")
        return None


def check_conversation(view, home: Path, report: dict) -> None:
    report["home_matches_api"] = False
    if not isinstance(view, dict) or not isinstance(view.get("messages"), dict) or not view.get("space"):
        report["blockers"].append("expected a main conversation snapshot")
        return
    key = sha256(b"main").hexdigest()
    journal = home / "runtime_sessions" / key / "journal.sqlite"
    if journal.is_file():
        with closing(sqlite3.connect(journal.as_uri() + "?mode=ro", uri=True)) as db:
            first = db.execute("SELECT event_id FROM events WHERE session_id='main' AND sequence=1").fetchone()
            report["home_matches_api"] = first == (view["space"],)
    if not report["home_matches_api"]:
        report["blockers"].append("conversation belongs to a different data root")
    report["revision"] = view["revision"]


def configured(model: str, connections: Path) -> bool:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    from konden.llm.api import LLMAuthenticationError
    from konden.llm.config import ModelConfig, load_endpoint

    try:
        load_endpoint(ModelConfig(model, 500000), connections)
    except (OSError, ValueError, LLMAuthenticationError):
        return False
    return True


if __name__ == "__main__":
    sys.exit(main())
