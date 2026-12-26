import hashlib
import io
import os
from pathlib import Path
import platform
import shutil
import zipfile

import pytest

from scripts import runtime_tools as tools


def package(data, sha256=None):
    return {"version": "1", "url": "https://example.test/tool.zip", "root": "tool",
            "bin": ".", "executable": "tool.exe", "sha256": sha256 or hashlib.sha256(data).hexdigest()}


def archive():
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as bundle:
        bundle.writestr("tool/tool.exe", b"binary")
        bundle.writestr("tool/LICENSE", b"license")
    return stream.getvalue()


@pytest.mark.parametrize("valid", [True, False])
@pytest.mark.parametrize("kind", ["archive", "binary", "binary-archive"])
def test_download_is_verified_before_installation(tmp_path, monkeypatch, valid, kind):
    data = b"binary" if kind == "binary" else archive()
    monkeypatch.setattr(tools, "urlopen", lambda *args, **kwargs: io.BytesIO(data))
    record = package(data, None if valid else "0" * 64)
    if kind == "binary":
        record.update(format="binary", url="https://example.test/tool.exe")
    elif kind == "binary-archive":
        record.update(format="binary-archive", executable_sha256=hashlib.sha256(b"binary").hexdigest())
    destination = tools.tool_directory(tmp_path, "tool")
    if valid:
        tools.install_package(tmp_path, "tool", record)
        assert (destination / "tool.exe").read_bytes() == b"binary"
        if kind == "archive":
            assert (destination / "LICENSE").read_bytes() == b"license"
    else:
        with pytest.raises(ValueError, match="校验失败"):
            tools.install_package(tmp_path, "tool", record)
        assert not destination.exists()


def test_packed_executable_hash_mismatch_preserves_the_installed_program(tmp_path, monkeypatch):
    """An authenticated archive must also contain the exact executable the product runs."""
    data = archive()
    record = {**package(data), "format": "binary-archive", "executable_sha256": "0" * 64}
    executable = tools.tool_directory(tmp_path, "tool") / "tool.exe"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"previous version")
    monkeypatch.setattr(tools, "urlopen", lambda *args, **kwargs: io.BytesIO(data))
    with pytest.raises(ValueError, match="程序校验失败"):
        tools.install_package(tmp_path, "tool", record)
    assert executable.read_bytes() == b"previous version"


@pytest.mark.parametrize("packaged", [False, True])
def test_binary_is_product_owned_and_replaced_only_after_verification(tmp_path, monkeypatch, packaged):
    """A system CLI or stale/modified binary must not silently replace the pinned product tool."""
    data = archive() if packaged else b"binary"
    record = {**package(data), "format": "binary", "url": "https://example.test/tool.exe"}
    if packaged:
        record.update(format="binary-archive", url="https://example.test/tool.zip",
                      executable_sha256=hashlib.sha256(b"binary").hexdigest())
    monkeypatch.setattr(tools, "packages", lambda root: {"tool": record})
    monkeypatch.setattr(shutil, "which", lambda name: f"system/{name}")
    monkeypatch.setattr(tools, "urlopen", lambda *args, **kwargs: io.BytesIO(data))
    tools.prepare(tmp_path)
    executable = tools.tool_directory(tmp_path, "tool") / "tool.exe"
    assert executable.read_bytes() == b"binary"
    executable.write_bytes(b"previous version")
    monkeypatch.setattr(tools, "urlopen", lambda *args, **kwargs: io.BytesIO(b"corrupt download"))
    with pytest.raises(ValueError, match="校验失败"):
        tools.prepare(tmp_path)
    assert executable.read_bytes() == b"previous version"
    monkeypatch.setattr(tools, "urlopen", lambda *args, **kwargs: io.BytesIO(data))
    tools.prepare(tmp_path)
    assert executable.read_bytes() == b"binary"
    monkeypatch.setattr(tools, "urlopen", lambda *args, **kwargs: pytest.fail("must reuse verified binary"))
    tools.prepare(tmp_path)


def test_local_tools_are_visible_only_in_the_process_environment(tmp_path, monkeypatch):
    record = package(b"")
    monkeypatch.setattr(tools, "packages", lambda root: {"tool": record})
    directory = tools.tool_directory(tmp_path, "tool")
    directory.mkdir(parents=True)
    monkeypatch.setenv("PATH", str(tmp_path / "system"))
    tools.activate(tmp_path)
    tools.activate(tmp_path)
    paths = os.environ["PATH"].split(os.pathsep)
    assert Path(paths[0]).resolve() == directory.resolve()
    assert paths[1:] == [str(tmp_path / "system")]


def test_zip_helper_programs_keep_executable_permissions(tmp_path, monkeypatch):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as bundle:
        bundle.writestr("tool/tool.exe", b"binary")
        helper = zipfile.ZipInfo("tool/crash-handler")
        helper.external_attr = 0o100755 << 16
        bundle.writestr(helper, b"helper")
    data = stream.getvalue()
    monkeypatch.setattr(tools, "urlopen", lambda *args, **kwargs: io.BytesIO(data))
    chmods = []
    monkeypatch.setattr(Path, "chmod", lambda path, mode: chmods.append((path.name, mode)))
    tools.install_package(tmp_path, "tool", package(data))
    if platform.system() == "Darwin":
        assert os.access(tools.tool_directory(tmp_path, "tool") / "crash-handler", os.X_OK)
    else:
        assert ("crash-handler", 0o755) in chmods


@pytest.mark.parametrize("system,machine,expected", [
    ("Darwin", "arm64", "darwin-arm64"), ("Darwin", "x86_64", None),
    ("Windows", "AMD64", "windows-x86_64"), ("Linux", "x86_64", "linux-x86_64"),
    ("Linux", "aarch64", None),
])
def test_downloads_match_supported_host_architecture(monkeypatch, system, machine, expected):
    monkeypatch.setattr(platform, "system", lambda: system)
    monkeypatch.setattr(platform, "machine", lambda: machine)
    if expected is None:
        with pytest.raises(ValueError):
            tools.host_platform()
    else:
        assert tools.host_platform() == expected


def test_existing_system_tools_do_not_trigger_downloads(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "packages", lambda root: {name: package(b"") for name in ("node", "fd", "rg", "git")})
    monkeypatch.setattr(tools, "supported_node", lambda: True)
    monkeypatch.setattr(shutil, "which", lambda name: f"system/{name}")
    monkeypatch.setattr(tools, "install_package", lambda *args: pytest.fail("must reuse system tools"))
    tools.prepare(tmp_path)


def test_browser_uses_application_install_even_when_system_chrome_exists(tmp_path, monkeypatch):
    record = package(b"")
    monkeypatch.setattr(tools, "packages", lambda root: {"chrome": record})
    monkeypatch.setattr(shutil, "which", lambda name: f"system/{name}")
    install = []
    browser = tools.tool_directory(tmp_path, "chrome") / record["executable"]

    def install_browser(root, name, package):
        install.append(name)
        browser.parent.mkdir(parents=True, exist_ok=True)
        browser.touch()
        (browser.parent / ".konden-version").write_text(str(package["version"]), encoding="utf-8")

    monkeypatch.setattr(tools, "install_package", install_browser)
    tools.prepare(tmp_path, include_browser=False)
    assert install == []
    tools.prepare(tmp_path)
    assert install == ["chrome"]
    tools.prepare(tmp_path)
    assert install == ["chrome"]


def test_browser_reinstalls_cleanly_when_pinned_version_changes(tmp_path, monkeypatch):
    """Upgrading Chrome must replace an older runtime directory instead of reusing stale binaries."""
    old_data = archive()
    old_record = {**package(old_data), "version": "156"}
    monkeypatch.setattr(tools, "packages", lambda root: {"chrome": old_record})
    monkeypatch.setattr(tools, "urlopen", lambda *args, **kwargs: io.BytesIO(old_data))
    tools.prepare(tmp_path)
    chrome_dir = tools.tool_directory(tmp_path, "chrome")
    assert (chrome_dir / ".konden-version").read_text(encoding="utf-8") == "156"

    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as bundle:
        bundle.writestr("tool/tool.exe", b"chrome-159")
    new_data = stream.getvalue()
    new_record = {**package(new_data), "version": "159"}
    monkeypatch.setattr(tools, "packages", lambda root: {"chrome": new_record})
    monkeypatch.setattr(tools, "urlopen", lambda *args, **kwargs: io.BytesIO(new_data))
    tools.prepare(tmp_path)
    assert (chrome_dir / "tool.exe").read_bytes() == b"chrome-159"
    assert (chrome_dir / ".konden-version").read_text(encoding="utf-8") == "159"
    assert not (chrome_dir / "tool").exists()


def test_missing_tools_are_prepared_before_setup_preflight(monkeypatch):
    from scripts import setup
    events = []
    def prepare(root, *, only):
        assert only == set(tools.packages(root)) - {"chrome", "anymd"}
        events.append("tools")

    monkeypatch.setattr(tools, "prepare", prepare)
    monkeypatch.setattr(setup.subprocess, "run", lambda *args, **kwargs: None)
    monkeypatch.setattr(setup, "check_dependencies", lambda: events.append("check") or ["still missing"])
    with pytest.raises(SystemExit):
        setup.main([])
    assert events == ["tools", "check"]


def test_linux_system_packages_use_the_available_package_manager(monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: 1000, raising=False)
    monkeypatch.setattr(shutil, "which", lambda name: name if name == "apt-get" else None)
    commands = []
    monkeypatch.setattr(tools.subprocess, "run", lambda command, **kwargs: commands.append(command))
    tools.install_linux_packages(["git"])
    assert commands == [["sudo", "apt-get", "update"], ["sudo", "apt-get", "install", "-y", "git"]]
