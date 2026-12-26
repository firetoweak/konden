"""Refresh the optional upstream OfficeCLI MCP only during setup."""
from __future__ import annotations

import hashlib
from http.client import HTTPException
import json
from pathlib import Path
import re
import sys
from urllib.request import urlopen

from scripts import runtime_tools

REPOSITORY = "iOfficeAI/OfficeCLI"
ASSETS = {
    "windows-x86_64": "officecli-win-x64.exe",
    "darwin-arm64": "officecli-mac-arm64",
    "linux-x86_64": "officecli-linux-x64",
}


def latest_package(platform: str) -> dict:
    name = ASSETS[platform]
    with urlopen(f"https://api.github.com/repos/{REPOSITORY}/releases/latest", timeout=10) as response:
        release = json.load(response)
    tag = release.get("tag_name") if isinstance(release, dict) else None
    if not isinstance(tag, str) or not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
        raise ValueError("无法确定 OfficeCLI 稳定版。")
    assets = release.get("assets")
    if isinstance(assets, list):
        for asset in assets:
            if isinstance(asset, dict) and asset.get("name") == name:
                digest = asset.get("digest")
                if isinstance(digest, str) and re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
                    return {
                        "version": tag[1:],
                        "url": f"https://github.com/{REPOSITORY}/releases/download/{tag}/{name}",
                        "sha256": digest.removeprefix("sha256:"),
                        "format": "binary",
                        "bin": ".",
                        "executable": "officecli" + Path(name).suffix,
                    }
    raise ValueError(f"缺少 {name} 发布文件或 SHA-256 校验值。")


def prepare(root: Path) -> None:
    platform = runtime_tools.host_platform()
    try:
        if platform == "darwin-arm64":
            # OfficeCLI looks up Chrome by command name, not by its app bundle.
            chrome = runtime_tools.packages(root)["chrome"]
            alias = runtime_tools.tool_directory(root, "chrome") / "chrome"
            if not alias.exists():
                alias.symlink_to(Path(chrome["bin"]) / chrome["executable"])
        package = latest_package(platform)
        target = runtime_tools.tool_directory(root, "officecli") / package["executable"]
        if target.is_file():
            with target.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() == package["sha256"]:
                    print(f"OfficeCLI {package['version']} 已是最新版本。")
                    return
        runtime_tools.install_package(root, "officecli", package)
    except (OSError, HTTPException, ValueError) as error:
        print(f"可选扩展 OfficeCLI 未更新，保留已有安装。{error}", file=sys.stderr)
