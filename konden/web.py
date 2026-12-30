"""Personal conversation host. Run with python -m konden.web."""
import argparse
import asyncio
from dataclasses import replace
from functools import partial
from ipaddress import IPv4Address
import os
from pathlib import Path
import re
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


class LanServer(uvicorn.Server):
    """Share the app lifespan, connections and shutdown across both listeners."""

    async def startup(self, sockets=None):
        await super().startup(sockets)
        port = self.servers[0].sockets[0].getsockname()[1]
        protocol = partial(self.config.http_protocol_class, config=self.config,
                           server_state=self.server_state, app_state=self.lifespan.state)
        try:
            local = await asyncio.get_running_loop().create_server(protocol, "127.0.0.1", port)
        except OSError:
            await self.shutdown(sockets)
            raise
        self.servers.append(local)
        print(f"本机访问 http://127.0.0.1:{port}/", flush=True)


def https_password(path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        password = path.read_bytes().rstrip(b"\r\n")
        if not re.fullmatch(rb"[0-9a-f]{16}", password):
            raise ValueError(f"{path} 应包含 16 位小写十六进制密码") from None
        return password.decode("ascii")
    password = secrets.token_hex(8)
    with os.fdopen(fd, "w", encoding="ascii") as stream:
        stream.write(password)
    return password


def main():
    parser = argparse.ArgumentParser(description="启动 Konden 本地主线")
    parser.add_argument("--host", type=IPv4Address, default="127.0.0.1",
                        help="监听 IPv4 地址，0.0.0.0 开启所有网卡的访问")
    parser.add_argument("--desktop", action="store_true", help="以 Windows 桌面窗口运行")
    parser.add_argument("--port", type=int, help="Web 默认 8765，桌面默认分配空闲端口")
    parser.add_argument("--https", type=Path, metavar="PEM", help="启用 HTTPS，指定包含证书和私钥的 PEM 文件")
    parser.add_argument("--home", type=Path)
    parser.add_argument("--workspace", type=Path, help="首次启动时绑定已有项目目录，重启沿用")
    parser.add_argument("--connections", type=Path)
    parser.add_argument("--model")
    args = parser.parse_args()
    if args.desktop and (args.host != IPv4Address("127.0.0.1") or args.https):
        parser.error("桌面仅支持本机 HTTP，局域网或 HTTPS 请用 scripts/start.ps1 -Web")
    if args.port is None:
        args.port = 0 if args.desktop else 8765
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
        if args.https:
            path = home.root / "lan-password.txt"
            password = https_password(path)
            print(f"局域网用户名 konden，密码文件 {path}", flush=True)
        else:
            # Never send the persistent HTTPS credential over plain HTTP.
            password = secrets.token_hex(8)
            print(f"仅在可信网络使用，HTTP 未加密。局域网用户名 konden，本次密码 {password}", flush=True)
    if args.desktop:
        from konden.desktop import DesktopServer, prepare_desktop
        prepare_desktop(home.root)
        server = partial(DesktopServer, connections_path=home.connections_path)
    else:
        # A wildcard already covers loopback and cannot share its port with a second socket.
        server = LanServer if password and not args.host.is_unspecified else uvicorn.Server
    app = create_app(home, config, assets, workspace=args.workspace, lan_password=password)
    config = uvicorn.Config(app, host=str(args.host), port=args.port, ssl_certfile=args.https,
                            proxy_headers=False, access_log=False)
    server(config).run()


if __name__ == "__main__":
    main()
