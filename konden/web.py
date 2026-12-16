"""Loopback-only V3.1 conversation host. Run with python -m konden.web."""
import argparse
import asyncio
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware
import uvicorn

from konden.assistant.inputs import InputConflict
from konden.assistant.main import open_main_session
from konden.config import AssistantConfig, assistant_config_from_app, load_app_config
from konden.llm.connections import ModelConnections
from konden.paths import KondenHome
from konden.runtime import DeliveryConflictError


class Delivery(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    delivery_id: str = Field(min_length=1, max_length=128)


class Send(Delivery):
    text: str = Field(min_length=1)
    reply_to: str | None = None


class ExternalDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    owner: str
    request: str
    option: str


class Bookmark(Delivery):
    message: str
    saved: bool


def create_app(home: KondenHome, config: AssistantConfig, assets: Path, *, workspace: Path | None = None):
    changed = asyncio.Event()

    def notify(*_):
        # A wakeup only. Every reader reconstructs the conversation from the Journal.
        nonlocal changed
        changed.set()
        changed = asyncio.Event()

    @asynccontextmanager
    async def lifespan(app):
        async with config.llm, open_main_session(home, config, notify, workspace=workspace) as main:
            app.state.main = main
            yield

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        if request.url.path.startswith("/api/"):
            origin = request.headers.get("origin")
            if request.headers.get("x-konden") != "1" or (origin and origin != str(request.base_url).rstrip("/")):
                return JSONResponse({"detail": "仅允许本地页面操作。"}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Frame-Options"] = "DENY"
        return response

    @app.get("/api/conversation")
    async def read(after: int | None = None):
        signal = changed
        snapshot = await app.state.main.conversation()
        if after == snapshot["revision"]:
            with suppress(TimeoutError):
                await asyncio.wait_for(signal.wait(), timeout=0.45 if snapshot["busy"] else 2)
            snapshot = await app.state.main.conversation()
        return snapshot

    @app.post("/api/send")
    async def send(body: Send):
        if not body.text.strip():
            raise HTTPException(422, "消息不能为空。")
        try:
            await app.state.main.send(body.text, delivery_id=body.delivery_id, reply_to=body.reply_to)
        except InputConflict as error:
            raise HTTPException(409, str(error)) from error
        notify()
        return await read()

    @app.post("/api/external/decision")
    async def decide(body: ExternalDecision):
        try:
            await app.state.main.decide_external(body.owner, body.request, body.option)
        except InputConflict as error:
            raise HTTPException(409, str(error)) from error
        notify()
        return await read()

    @app.post("/api/bookmark")
    async def bookmark(body: Bookmark):
        try:
            await app.state.main.bookmark(body.message, body.saved, delivery_id=body.delivery_id)
        except (InputConflict, DeliveryConflictError) as error:
            raise HTTPException(409, "书签位置或请求已改变，请刷新。") from error
        notify()
        return await read()

    app.mount("/", StaticFiles(directory=assets, html=True))
    return app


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
