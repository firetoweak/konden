"""Local MCP packages. The registry owns installation and activation."""
from dataclasses import replace
from functools import lru_cache
import hashlib
import os
from pathlib import Path
import sys

from konden.mcp import officecli
from konden.mcp.models import McpServerRecord, StdioTransportConfig, TransportKind
from konden.paths import KondenHome

INTERACTIVE_BROWSER_SERVER_ID = "builtin-chrome-interactive"
BROWSER_SERVER_IDS = frozenset({
    "builtin-chrome-devtools",
    INTERACTIVE_BROWSER_SERVER_ID,
})
OFFICECLI_SERVER_ID = "builtin-officecli"
DOCUMENT_SERVER_ID = "builtin-documents"
MCP = {"chrome": BROWSER_SERVER_IDS, "officecli": {OFFICECLI_SERVER_ID}, "anymd": {DOCUMENT_SERVER_ID}}
PACKAGE_IDS = {identity: name for name, ids in MCP.items() for identity in ids}
ROOT = Path(__file__).resolve().parents[2]


def chrome_executable() -> Path:
    return ROOT / ".tools/runtime/chrome" / (
        "Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"
        if sys.platform == "darwin" else "chrome.exe" if os.name == "nt" else "chrome"
    )


def browser_servers(
    task_root: Path | None = None,
    *,
    interactive_profile: Path | None = None,
) -> tuple[McpServerRecord, ...]:
    if not chrome_executable().is_file():
        return ()
    # Product upgrades invalidate previously loaded browser contracts as a unit.
    inputs = (Path(__file__), ROOT / "scripts/browser/package-lock.json", ROOT / "scripts/runtime_tools.json")
    if not all(path.is_file() for path in inputs):
        return ()
    content = "\n".join(path.read_text(encoding="utf-8") for path in inputs)
    revision = int.from_bytes(hashlib.sha256(content.encode()).digest()[:6]) + 1
    modules = ROOT / "scripts/browser/node_modules"
    devtools_bin = modules / "chrome-devtools-mcp/out/Default/gen/src/bin/chrome-devtools-mcp.js"
    if not devtools_bin.is_file():
        return ()
    chrome = chrome_executable()
    servers = [
        McpServerRecord(
            id="builtin-chrome-devtools",
            display_name="Chrome DevTools",
            description="后台浏览器：访问和操作网页、填写表单、截图、检查控制台与网络请求。会话隔离，不保留登录状态。",
            transport=TransportKind.STDIO,
            transport_config=StdioTransportConfig(
                command="node",
                cwd=None if task_root is None else str(task_root),
                args=(
                    str(devtools_bin),
                    "--headless", "--isolated", "--no-devtools-comments",
                    "--no-usage-statistics", "--no-performance-crux",
                    f"--executable-path={chrome}",
                ),
            ),
            enabled=True,
            revision=revision,
        ),
    ]
    if interactive_profile is not None:
        servers.append(
            McpServerRecord(
                id=INTERACTIVE_BROWSER_SERVER_ID,
                display_name="Chrome Interactive",
                description=(
                    "打开可见 Chrome，保留独立登录态，支持用户在 DevTools 中批注。"
                    "登录、扫码或二次验证请用户在窗口中完成，不索取凭据。收到批注后先核对目标，解决后再标记完成。"
                ),
                transport=TransportKind.STDIO,
                transport_config=StdioTransportConfig(
                    command="node",
                    cwd=None if task_root is None else str(task_root),
                    args=(
                        str(devtools_bin),
                        f"--user-data-dir={interactive_profile}",
                        "--no-usage-statistics", "--no-performance-crux",
                        f"--executable-path={chrome}",
                    ),
                ),
                enabled=True,
                revision=revision,
            ),
        )
    return tuple(servers)


@lru_cache(maxsize=4)
def _binary_digest(path: Path, modified: int, size: int) -> bytes:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def _officecli_servers(task_root: Path | None) -> tuple[McpServerRecord, ...]:
    if not officecli.EXECUTABLE.is_file() or not Path(officecli.__file__).is_file():
        return ()
    stat = officecli.EXECUTABLE.stat()
    digest = hashlib.sha256(_binary_digest(officecli.EXECUTABLE, stat.st_mtime_ns, stat.st_size))
    launcher = Path(officecli.__file__)
    digest.update(launcher.read_bytes())
    office = McpServerRecord(
        id=OFFICECLI_SERVER_ID,
        display_name="OfficeCLI",
        description="Office 文档：读取、创建和编辑 DOCX、XLSX、PPTX，生成预览并检查结果。加载后、编辑前先调用 officecli 工具，command 填 `load_skill <pptx|word|excel>` 读取对应格式指南，填 `load_skill` 列出全部指南；不需要安装 Microsoft Office。",
        transport=TransportKind.STDIO,
        transport_config=StdioTransportConfig(
            command=sys.executable,
            args=(str(launcher),),
            cwd=None if task_root is None else str(task_root),
        ),
        enabled=True,
        revision=int.from_bytes(digest.digest()[:6]) + 1,
    )
    return (office,)


def document_servers(home: KondenHome, task_root: Path | None) -> tuple[McpServerRecord, ...]:
    binary = ROOT / ".tools/runtime/anymd" / ("anymd.exe" if os.name == "nt" else "anymd")
    inputs = (Path(__file__), ROOT / "konden/mcp/documents.py", ROOT / "scripts/runtime_tools.json")
    if not binary.is_file() or not all(path.is_file() for path in inputs):
        return ()
    document_content = b"".join(path.read_bytes() for path in inputs)
    documents = McpServerRecord(
        id=DOCUMENT_SERVER_ID,
        display_name="PDF Reader · AnyMD",
        description="阅读 PDF 等文档：outline 查目录，read 提取文字（ocr=false），search 定位内容。看图表或扫描页用 inspect 的 render_page，局部放大用 extract_regions，均返回图片。",
        transport=TransportKind.STDIO,
        transport_config=StdioTransportConfig(
            command=sys.executable,
            args=(str(ROOT / "konden/mcp/documents.py"), str(home.root / "cache/anymd")),
            cwd=None if task_root is None else str(task_root),
        ),
        enabled=True,
        revision=int.from_bytes(hashlib.sha256(document_content).digest()[:6]) + 1,
    )
    return (documents,)


def package(name: str, home: KondenHome, task_root: Path | None = None, *, main_session: bool = True):
    if name == "chrome":
        return browser_servers(task_root, interactive_profile=home.browser_profile_dir if main_session else None)
    if name == "officecli":
        return _officecli_servers(task_root)
    if name == "anymd":
        return document_servers(home, task_root)
    raise KeyError(name)


def session_resolver(home: KondenHome, task_root: Path | None, main_session: bool):
    """Only registry entries grant access. Bind paths and profile to this session."""
    def resolve(record: McpServerRecord) -> McpServerRecord | None:
        name = PACKAGE_IDS.get(record.id)
        if name is None:
            return record
        for template in package(name, home, task_root, main_session=main_session):
            if template.id == record.id:
                return replace(record, transport_config=template.transport_config, description=template.description,
                               revision=template.revision + record.revision)
        return None
    return resolve
