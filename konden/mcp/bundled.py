"""Product capabilities, independent of user-installed MCP servers."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
import hashlib
import os
from pathlib import Path
import sys

from konden.llm.config import load_connections
from konden.mcp import officecli
from konden.mcp.models import McpServerRecord, StdioTransportConfig, TransportKind
from konden.media.images import load_image_config
from konden.paths import KondenHome
from konden.search import load_search_config
from thinllm import MissingProviderSetting, resolve_endpoint

INTERACTIVE_BROWSER_SERVER_ID = "builtin-chrome-interactive"
BROWSER_SERVER_IDS = frozenset({
    "builtin-chrome-devtools",
    INTERACTIVE_BROWSER_SERVER_ID,
    "builtin-playwright",
})
DEEPSEEK_SERVER_ID = "builtin-deepseek"
OPENAI_SERVER_ID = "builtin-openai-search"
SEARCH_SERVER_IDS = frozenset({DEEPSEEK_SERVER_ID, OPENAI_SERVER_ID})
IMAGE_SERVER_ID = "builtin-image-generation"
OFFICECLI_SERVER_ID = "builtin-officecli"
DOCUMENT_SERVER_ID = "builtin-documents"
RESERVED_SERVER_IDS = BROWSER_SERVER_IDS | SEARCH_SERVER_IDS | {IMAGE_SERVER_ID, OFFICECLI_SERVER_ID, DOCUMENT_SERVER_ID}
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
    # Product upgrades invalidate previously loaded browser contracts as a unit.
    inputs = (Path(__file__), ROOT / "scripts/browser/package-lock.json", ROOT / "scripts/runtime_tools.json")
    content = "\n".join(path.read_text(encoding="utf-8") for path in inputs)
    revision = int.from_bytes(hashlib.sha256(content.encode()).digest()[:6]) + 1
    modules = ROOT / "scripts/browser/node_modules"
    devtools_bin = modules / "chrome-devtools-mcp/out/Default/gen/src/bin/chrome-devtools-mcp.js"
    chrome = chrome_executable()
    servers = [
        McpServerRecord(
            id="builtin-chrome-devtools",
            display_name="Chrome DevTools",
            description="内置浏览器调试：查看页面、控制台和网络请求，截图与分析性能。使用独立的无头浏览器，关闭后不保留登录状态。",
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
        McpServerRecord(
            id="builtin-playwright",
            display_name="Playwright",
            description="内置浏览器自动化：按页面快照操作网页、填写表单、截图并验证用户流程。使用独立的无头浏览器，关闭后不保留登录状态。",
            transport=TransportKind.STDIO,
            transport_config=StdioTransportConfig(
                command="node",
                cwd=None if task_root is None else str(task_root),
                args=(
                    str(modules / "@playwright/mcp/cli.js"),
                    "--headless", "--isolated", f"--executable-path={chrome}",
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
                    "内置可见工作浏览器（保留登录态与 DevTools 批注）：在本机打开可见 Chrome 窗口并持久保存登录状态，"
                    "适用于需要用户登录、扫码、二次确认，或需要在 Chrome DevTools 中批注页面元素、样式与网络请求的交互协作。"
                    "无需登录与人工介入时优先使用 Chrome DevTools 或 Playwright；配合人工认证或 DevTools 批注前加载 interactive-browser Skill。"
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


def _officecli_servers(task_root: Path | None) -> tuple[McpServerRecord, ...]:
    if not officecli.EXECUTABLE.is_file():
        return ()
    with officecli.EXECUTABLE.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256")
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


def create_bundled_servers(
    home: KondenHome,
    task_root: Path | None = None,
    *,
    include_interactive_browser: bool = True,
) -> Callable[[], tuple[McpServerRecord, ...]]:
    document_content = b"".join((ROOT / path).read_bytes() for path in (
        "konden/mcp/bundled.py", "konden/mcp/documents.py", "scripts/runtime_tools.json"))
    documents = McpServerRecord(
        id=DOCUMENT_SERVER_ID,
        display_name="PDF Reader · AnyMD",
        description="PDF 阅读：提取文字与目录、按页查看原始画面、按区域放大，图片直接返回模型。双栏、图表和扫描页可结合页图理解，无需配置 OCR。阅读前加载 pdf-reading Skill；也支持其他常用文档格式。",
        transport=TransportKind.STDIO,
        transport_config=StdioTransportConfig(
            command=sys.executable,
            args=(str(ROOT / "konden/mcp/documents.py"), str(home.root / "cache/anymd")),
            cwd=None if task_root is None else str(task_root),
        ),
        enabled=True,
        revision=int.from_bytes(hashlib.sha256(document_content).digest()[:6]) + 1,
    )
    interactive_profile = home.browser_profile_dir if include_interactive_browser else None
    fixed = (*browser_servers(task_root, interactive_profile=interactive_profile), *_officecli_servers(task_root), documents)
    revision = int.from_bytes(hashlib.sha256((ROOT / "konden/mcp/deepseek_web.py").read_bytes()).digest()[:6]) + 1
    deepseek = McpServerRecord(
        id=DEEPSEEK_SERVER_ID,
        display_name="DeepSeek Web Search",
        description="内置 DeepSeek 公开网页搜索与原文读取，使用已配置的官方 DeepSeek API Key，按成功请求次数计费。检索前加载 web-research Skill。",
        transport=TransportKind.STDIO,
        transport_config=StdioTransportConfig(
            command=sys.executable,
            args=("-m", "konden.mcp.deepseek_web", "--connections", str(home.connections_path)),
            cwd=str(ROOT),
        ),
        read_only=True,
        revision=revision,
    )
    search_file = home.root / "search.json"
    image_file = home.root / "image-generation.json"
    openai = replace(deepseek, id=OPENAI_SERVER_ID, display_name="OpenAI Web Search",
        description="内置 OpenAI 搜索模型：自动决定是否联网，返回回答、是否检索与来源。使用已配置的 OpenAI API 或 ChatGPT 订阅连接。检索前加载 web-research Skill。",
        transport_config=StdioTransportConfig(command=sys.executable,
            args=("-m", "konden.mcp.openai_web", "--connections", str(home.connections_path),
                  "--settings", str(search_file)), cwd=str(ROOT)))
    content = b"".join((ROOT / path).read_bytes() for path in (
        "konden/search/__init__.py", "konden/search/deepseek.py", "konden/mcp/openai_web.py"))
    image_content = b"".join((ROOT / path).read_bytes() for path in (
        "konden/media/images.py", "konden/media/openai_images.py", "konden/mcp/image_generation.py"))
    image_args = ("-m", "konden.mcp.image_generation", "--connections", str(home.connections_path),
                  "--settings", str(image_file))
    if task_root is not None:
        image_args += ("--output-root", str(task_root))
    images = McpServerRecord(
        id=IMAGE_SERVER_ID, display_name="Image Generation",
        description="图片生成：用文字生成图片，保存完整原图并返回预览。使用独立选择的图片模型，复用 OpenAI API 连接，按用量计费。",
        transport=TransportKind.STDIO,
        transport_config=StdioTransportConfig(command=sys.executable, args=image_args, cwd=str(ROOT)),
    )

    def read() -> tuple[McpServerRecord, ...]:
        config = load_search_config(search_file)
        connections = load_connections(home.connections_path) if home.connections_path.exists() else None
        enabled = False
        if config.enabled and connections is not None:
            try:
                resolve_endpoint(f"{config.provider}/search", connections[config.provider])
            except MissingProviderSetting:
                pass
            else:
                enabled = True
        signature = hashlib.sha256(content + repr(config.model_dump()).encode()).digest()
        current_revision = int.from_bytes(signature[:6]) + revision
        image_config = load_image_config(image_file)
        image_enabled = image_config.enabled and connections is not None and bool(connections["openai"]["api_key"].strip())
        image_revision = int.from_bytes(hashlib.sha256(image_content + repr(image_config.model_dump()).encode()).digest()[:6]) + 1
        return (*fixed, replace(deepseek, enabled=enabled and config.provider == "deepseek", revision=current_revision),
                replace(openai, enabled=enabled and config.provider != "deepseek", revision=current_revision),
                replace(images, enabled=image_enabled, revision=image_revision))

    return read
