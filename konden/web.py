"""Loopback-only V3.1 conversation host. Run with python -m konden.web."""
import argparse
from pathlib import Path

import uvicorn

from konden.channels.web import create_app
from konden.config import AssistantConfig, assistant_config_from_app, load_app_config
from konden.llm.connections import ModelConnections
from konden.paths import KondenHome


def main():
    parser = argparse.ArgumentParser(description="启动 Konden 本地主线")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--home", type=Path, default=KondenHome.default().root)
    parser.add_argument("--workspace", type=Path, help="首次启动时绑定已有项目目录，重启沿用")
    parser.add_argument("--connections", type=Path)
    parser.add_argument("--model")
    args = parser.parse_args()
    home = KondenHome(args.home)
    llm = ModelConnections(args.connections or home.connections_path)
    config = (AssistantConfig(args.model, 500000, llm) if args.model else
              assistant_config_from_app(load_app_config(home.config_path), llm))
    if not config.model_name:
        parser.error("请配置默认模型，或用 --model 指定模型。")
    assets = Path(__file__).resolve().parents[1] / "web" / "dist"
    if not (assets / "index.html").exists():
        parser.error("请先在 web 目录运行 npm run build。")
    uvicorn.run(create_app(home, config, assets, workspace=args.workspace),
                host="127.0.0.1", port=args.port, proxy_headers=False)


if __name__ == "__main__":
    main()
