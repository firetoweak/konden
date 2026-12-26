from __future__ import annotations

from collections.abc import Mapping
import os
from pathlib import Path
import shutil

from konden.execution.api import CommandEnvironment


def create_host_command_runner(environment: Mapping[str, str]):
    if os.name == "nt":
        from .powershell import CommandEnvironmentPolicy, PowerShellCommandRunner
        return PowerShellCommandRunner(
            environment=environment,
            environment_policy=CommandEnvironmentPolicy(
                forward_names=tuple(environment), refresh_path=False,
            ),
        )
    from .bash import BashCommandEnvironmentPolicy, BashCommandRunner
    return BashCommandRunner(
        environment=environment,
        environment_policy=BashCommandEnvironmentPolicy(forward_names=tuple(environment)),
    )


def _runtime_paths(environment: Mapping[str, str]) -> tuple[str, ...]:
    # Only inspect the command PATH. Never start a project binary for discovery.
    windows = os.name == "nt"
    path = next((v for k, v in environment.items() if (k.upper() if windows else k) == "PATH"), "")
    names = ("python.exe", "py.exe", "uv.exe", "node.exe") if windows else ("python3", "uv", "node")
    found = []
    for name in names:
        location = shutil.which(name, path=path)
        if not location or not Path(location).is_absolute():
            continue
        if windows and Path(location).parent.name.lower() == "windowsapps":
            location += "（可能是应用别名，未确认可运行）"
        found.append(location)
    return tuple(found)


def create_local_command_environment(
    command_environment: Mapping[str, str] | None = None,
) -> CommandEnvironment:
    # 独立命令来源，包含用户准备的项目变量；不读取随后改变的产品环境。
    environment = dict(os.environ if command_environment is None else command_environment)
    runner = create_host_command_runner(environment)
    return CommandEnvironment(
        runner,
        shell_name="powershell" if os.name == "nt" else "bash",
        shell_path=runner.executable,
        background_supported=False,
        runtime_paths=_runtime_paths(environment),
    )
