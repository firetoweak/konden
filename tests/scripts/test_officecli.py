"""Exercise setup's update policy without downloading or running OfficeCLI."""
import hashlib
import io
import json

import pytest

from scripts import officecli, runtime_tools


def release(data):
    return io.BytesIO(json.dumps({
        "tag_name": "v1.2.3",
        "assets": [{"name": "officecli-win-x64.exe", "digest": "sha256:" + hashlib.sha256(data).hexdigest()}],
    }).encode())


def test_install_checks_each_time_and_only_replaces_after_verification(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(runtime_tools, "host_platform", lambda: "windows-x86_64")
    latest = b"first"
    requests = []

    def check(url, timeout):
        requests.append(url)
        return release(latest)

    def download(url, timeout):
        assert url == "https://github.com/iOfficeAI/OfficeCLI/releases/download/v1.2.3/officecli-win-x64.exe"
        requests.append(url)
        return io.BytesIO(b"first")

    monkeypatch.setattr(officecli, "urlopen", check)
    monkeypatch.setattr(runtime_tools, "urlopen", download)
    target = runtime_tools.tool_directory(tmp_path, "officecli") / "officecli.exe"
    officecli.prepare(tmp_path)
    assert target.read_bytes() == b"first"
    officecli.prepare(tmp_path)
    assert len(requests) == 3 and requests[0] == requests[2]
    latest = b"second"
    officecli.prepare(tmp_path)
    assert "校验失败" in capsys.readouterr().err
    assert target.read_bytes() == b"first"


@pytest.mark.parametrize("offline", [True, False])
def test_missing_release_or_digest_does_not_require_officecli(tmp_path, monkeypatch, offline, capsys):
    def check(url, timeout):
        if offline:
            raise TimeoutError()
        return io.BytesIO(b'{"tag_name":"v1.2.3","assets":[]}')

    monkeypatch.setattr(officecli, "urlopen", check)
    monkeypatch.setattr(runtime_tools, "install_package", lambda *args: pytest.fail("unverified download"))
    officecli.prepare(tmp_path)
    assert "OfficeCLI" in capsys.readouterr().err
    assert not runtime_tools.tool_directory(tmp_path, "officecli").exists()
