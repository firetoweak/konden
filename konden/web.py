"""Personal conversation host. Run with python -m konden.web."""
import argparse
from dataclasses import replace
from ipaddress import IPv4Address
from pathlib import Path
import secrets

import uvicorn

from konden.channels.web import create_app
from konden.config import (
    INITIAL_CONFIG,
    AssistantConfig,
    assistant_config_from_app,
    config_path,
    load_app_config,
    write_json,
)
from konden.llm.connections import ModelConnections
from konden.paths import KondenHome


def main():
    parser = argparse.ArgumentParser(description="启动 Konden 本地主线")
    parser.add_argument("--host", type=IPv4Address, default="127.0.0.1",
                        help="监听 IPv4 地址，0.0.0.0 开启所有网卡的访问")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--https", type=Path, metavar="PEM", help="启用 HTTPS，指定包含证书和私钥的 PEM 文件")
    parser.add_argument("--home", type=Path)
    parser.add_argument("--workspace", type=Path, help="首次启动时绑定已有项目目录，重启沿用")
    parser.add_argument("--connections", type=Path)
    parser.add_argument("--model")
    args = parser.parse_args()
    home = KondenHome(
        args.home or KondenHome.default().root,
        connection_file=args.connections.resolve(strict=True) if args.connections else None,
        model_config_file=config_path().resolve() if args.home is None else None,
    )
    llm = ModelConnections(home.connections_path)
    if not args.model and not home.config_path.exists():
        write_json(home.config_path, INITIAL_CONFIG)
    config = (AssistantConfig(args.model, 500000, llm) if args.model else
              assistant_config_from_app(load_app_config(home.config_path), llm))
    if not args.model:
        config = replace(config, use_model_settings=True)
    assets = Path(__file__).resolve().parents[1] / "web" / "dist"
    if not (assets / "index.html").exists():
        parser.error("请先在 web 目录运行 npm run build。")
    password = None
    if args.host != IPv4Address("127.0.0.1"):
        password = secrets.token_hex(8)
        if not args.https:
            print("仅在可信网络使用，HTTP 未加密。")
        print(f"局域网用户名 konden，本次密码 {password}", flush=True)
    app = create_app(home, config, assets, workspace=args.workspace, lan_password=password)
    uvicorn.run(app, host=str(args.host), port=args.port, ssl_certfile=args.https,
                proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()
