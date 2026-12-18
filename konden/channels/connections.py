"""本机供应商凭据管理。只返回配置状态与本地服务地址。"""
from fastapi import FastAPI, HTTPException, Request

from konden.channels.local_browser import require_local_browser
from konden.connection_settings import (
    ConnectionInputError,
    connection_settings,
    save_connection,
)
from konden.paths import KondenHome


def mount_connections(app: FastAPI, home: KondenHome, managed: bool):
    @app.get("/api/connections")
    async def settings(request: Request):
        require_local_browser(request)
        return connection_settings(home, managed)

    @app.post("/api/connections/{name}")
    async def save(name: str, request: Request):
        require_local_browser(request)
        if home.connection_file is not None:
            raise HTTPException(403, "启动时指定的连接文件只读。")
        # FastAPI 的默认校验错误可能包含提交的密钥。
        try:
            body = await request.json()
        except ValueError as error:
            raise HTTPException(400, "请检查连接配置格式。") from error
        try:
            return save_connection(home, managed, name, body)
        except ConnectionInputError as error:
            raise HTTPException(400, str(error)) from error
