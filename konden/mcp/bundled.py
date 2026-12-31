"""Product capabilities, independent of user-installed MCP servers."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
import hashlib
import os
from pathlib import Path
import sys

from konden.llm.config import load_connections
from konden.mcp.models import McpServerRecord, StdioTransportConfig, TransportKind
from konden.mcp.preinstalled import PACKAGE_IDS
from konden.media.images import load_image_config
from konden.paths import KondenHome
from konden.search import load_search_config
from thinllm import MissingProviderSetting, resolve_endpoint

DEEPSEEK_SERVER_ID = "builtin-deepseek"
OPENAI_SERVER_ID = "builtin-openai-search"
SEARCH_SERVER_IDS = frozenset({DEEPSEEK_SERVER_ID, OPENAI_SERVER_ID})
IMAGE_SERVER_ID = "builtin-image-generation"
WORKSPACE_SERVER_ID = "builtin-workspace-browser"
RESERVED_SERVER_IDS = PACKAGE_IDS.keys() | SEARCH_SERVER_IDS | {IMAGE_SERVER_ID, WORKSPACE_SERVER_ID}
ROOT = Path(__file__).resolve().parents[2]


def workspace_servers(task_root: Path | None) -> tuple[McpServerRecord, ...]:
    link = os.environ.get("KONDEN_DESKTOP_LINK")
    if link:
        script = ROOT / "desktop/mcp.cjs"
        digest = hashlib.sha256(script.read_bytes())
        for module in ("workspace.cjs", "documents.cjs", "panel.cjs", "page.cjs", "browser.cjs", "live.cjs"):
            digest.update(script.with_name(module).read_bytes())
        return (McpServerRecord(
            id=WORKSPACE_SERVER_ID,
            display_name="工作面板",
            description=(
                "你和用户共用的工作区。用户要打开网站时优先在这里打开。可在前台或后台打开、切换、排序和关闭标签，"
                "调整面板，浏览文件和附件，操作网页和运行中的 HTML，查看文档和批注，编辑或交付文件。"
                "用 workspace_realtime 开启、查看或结束实时协作。开启后用户操作和页面变化会主动通知你，等待时直接休息。"
            ),
            transport=TransportKind.STDIO,
            transport_config=StdioTransportConfig(
                command="node", args=(str(script), link), timeout_seconds=480,
                cwd=None if task_root is None else str(task_root),
            ),
            enabled=True,
            revision=int.from_bytes(digest.digest()[:6]) + 1,
        ),)
    return ()


def create_bundled_servers(
    home: KondenHome,
    task_root: Path | None = None,
    *, main_session: bool = True,
) -> Callable[[], tuple[McpServerRecord, ...]]:
    workspace = workspace_servers(task_root) if main_session else ()
    revision = int.from_bytes(hashlib.sha256((ROOT / "konden/mcp/deepseek_web.py").read_bytes()).digest()[:6]) + 1
    deepseek = McpServerRecord(
        id=DEEPSEEK_SERVER_ID,
        display_name="DeepSeek Web Search",
        description="内置 DeepSeek 公开网页搜索与原文读取，使用已配置的官方 DeepSeek API Key，按成功请求次数计费。",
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
        description="内置 OpenAI 搜索模型：自动决定是否联网，返回回答、是否检索与来源。使用已配置的 OpenAI API 或 ChatGPT 订阅连接。",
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
        return (*workspace, replace(deepseek, enabled=enabled and config.provider == "deepseek", revision=current_revision),
                replace(openai, enabled=enabled and config.provider != "deepseek", revision=current_revision),
                replace(images, enabled=image_enabled, revision=image_revision))

    return read
