"""Prepare optional packages outside the Agent and manage this home's installations."""
import argparse
import asyncio
from contextlib import nullcontext
from dataclasses import replace
from http.client import HTTPException
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tarfile
import zipfile

from konden.file_lock import exclusive
from konden.mcp.composition import build_mcp
from konden.mcp.preinstalled import MCP, PACKAGE_IDS, ROOT, package
from konden.mcp.registry import McpRegistry
from konden.paths import KondenHome
from konden.skills.application import SkillApplicationService
from konden.skills.errors import SkillPreconditionError
from scripts import officecli, runtime_tools

SKILLS = {p.name: p for p in (ROOT / "konden/skills/bundled").glob("*/") if (p / "SKILL.md").is_file()}


def prepare_package(name: str) -> None:
    if name == "officecli":
        officecli.prepare(ROOT)
    else:
        runtime_tools.prepare(ROOT, only={name})
        if name == "chrome":
            npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
            if not npm:
                raise FileNotFoundError("npm")
            subprocess.run([npm, "--prefix", "scripts/browser", "ci"], cwd=ROOT, check=True)


async def install(home: KondenHome, name: str) -> None:
    if name in SKILLS:
        skills = SkillApplicationService(home)
        if await skills.registry.get(name) is None:
            await skills.install_local(SKILLS[name])
        return
    registry = McpRegistry.from_home(home)
    records = package(name, home)
    if not records:
        raise FileNotFoundError(f"{name} 缺少运行文件")
    for record in records:
        if await registry.get(record.id) is None:
            # Reinstallation must invalidate outstanding approvals and loaded tools.
            fresh = replace(record, revision=secrets.randbits(48) + 1)
            await registry.upsert(fresh, expected=None, credentials=nullcontext())


async def manage(home: KondenHome, action: str, name: str) -> None:
    if action == "install":
        if name in MCP:
            prepare_package(name)
        await install(home, name)
    elif name in SKILLS:
        service = SkillApplicationService(home)
        current = await service.registry.get(name)
        if current is None or current.source.kind != "local" or Path(current.source.locator) != SKILLS[name]:
            raise ValueError(f"未安装预装包 {name}，请检查同名 Skill 的来源。")
        if action == "remove":
            await service.remove(name, expected_revision=current.revision, expected_hash=current.content_hash)
        else:
            await service.set_enabled(name, action == "enable")
    else:
        assembly = build_mcp(home)
        async with assembly.client_manager:
            for identity in sorted(MCP[name]):
                if await assembly.service.registry.get(identity) is None:
                    continue
                if action == "remove":
                    await assembly.service.remove_server(identity)
                else:
                    await assembly.service.set_server_enabled(identity, action == "enable")


async def setup(home: KondenHome) -> None:
    # A completed first setup is not a list of installed packages. Only the registries own that list.
    marker = home.root / ".extensions-initialized"
    with exclusive(home.root / ".extensions.lock"):
        first = not marker.exists()
        installed = {r.id for r in McpRegistry.from_home(home).snapshot()}
        for name, ids in MCP.items():
            if not first and not installed.intersection(ids):
                continue
            try:
                prepare_package(name)
            except (OSError, HTTPException, ValueError, subprocess.CalledProcessError,
                    zipfile.BadZipFile, tarfile.TarError) as error:
                print(f"可选扩展 {name} 未准备好：{error}", file=sys.stderr)
                continue
            if first and package(name, home):
                await install(home, name)
        if first:
            for name in SKILLS:
                try:
                    await install(home, name)
                except SkillPreconditionError as error:
                    print(f"未安装 {name}：{error}", file=sys.stderr)
            marker.touch()


def main():
    parser = argparse.ArgumentParser(description="管理当前 Konden 数据目录的预装扩展")
    parser.add_argument("action", choices=["setup", "install", "enable", "disable", "remove", "list"])
    parser.add_argument("name", choices=[*MCP, *SKILLS], nargs="?")
    args = parser.parse_args()
    home = KondenHome.default()
    if args.action == "setup":
        asyncio.run(setup(home))
    elif args.action == "list":
        for record in McpRegistry.from_home(home).snapshot():
            print(PACKAGE_IDS.get(record.id, record.id), record.display_name, "启用" if record.enabled else "停用")
        for skill in SkillApplicationService(home).registry.snapshot():
            print(skill.name, "启用" if skill.enabled else "停用")
    elif args.name is None:
        parser.error("请选择扩展名称")
    else:
        asyncio.run(manage(home, args.action, args.name))


if __name__ == "__main__":
    main()
