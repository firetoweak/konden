"""一次浏览器听写独占一条上游连接，不接触会话或消息。"""
import asyncio

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.websockets import WebSocketState
from websockets.exceptions import InvalidStatus, WebSocketException

from konden.channels.local_browser import require_local_browser
from konden.media import doubao
from konden.media.doubao import RecognitionError
from konden.paths import KondenHome

PROTOCOL = "konden.dictation.v1"


class Start(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    background: str = Field(max_length=200)


async def _receive(browser: WebSocket):
    message = await browser.receive()
    if message["type"] == "websocket.disconnect":
        raise WebSocketDisconnect(message["code"])
    return message


async def _relay(browser: WebSocket, key: str, background: str):
    async with asyncio.TaskGroup() as group:
        # Keep listening for cancellation even during the upstream handshake and final drain.
        audio = group.create_task(_receive(browser))
        async with doubao.connection(key) as cloud:
            await cloud.send(doubao.start_frame(background))
            await browser.send_json({"type": "ready"})
            stopping = False
            reply = group.create_task(cloud.recv())
            while True:
                done, _ = await asyncio.wait((audio, reply), timeout=10 if stopping else 30,
                                             return_when=asyncio.FIRST_COMPLETED)
                if not done:
                    raise RecognitionError("听写等待超时，请重试。")
                if audio in done:
                    message = audio.result()
                    data = message.get("bytes")
                    if stopping or data is None or len(data) > doubao.FRAME_BYTES or len(data) % 2:
                        raise RecognitionError("听写音频格式异常。")
                    # A short (possibly empty) packet flushes the last worklet buffer.
                    stopping = len(data) < doubao.FRAME_BYTES
                    await cloud.send(doubao.audio_frame(data, last=stopping))
                    audio = group.create_task(_receive(browser))
                if reply in done:
                    text, final = doubao.transcript(reply.result())
                    if final:
                        if not stopping:
                            raise RecognitionError("豆包提前结束了识别，请重试。")
                        await browser.send_json({"type": "final", "text": text})
                        audio.cancel()
                        return
                    await browser.send_json({"type": "partial", "text": text})
                    reply = group.create_task(cloud.recv())


async def _dictate(browser: WebSocket, home: KondenHome):
    key = doubao.api_key(home.connections_path)
    await browser.send_json({"type": "configured"})
    message = await _receive(browser)
    try:
        start = Start.model_validate_json(message.get("text") or "")
    except ValidationError as error:
        raise RecognitionError("听写背景最多 200 字。") from error
    await _relay(browser, key, start.background)


def mount_dictation(app: FastAPI, home: KondenHome):
    @app.get("/api/dictation/settings")
    async def settings():
        try:
            key = doubao.saved_key(home.connections_path)
        except (FileNotFoundError, ValueError) as error:
            raise HTTPException(400, "请检查 connections.json 中的连接配置。") from error
        return {"configured": doubao.valid_key(key), "readonly": home.connection_file is not None}

    @app.post("/api/dictation/settings")
    async def save(request: Request):
        require_local_browser(request)
        if home.connection_file is not None:
            raise HTTPException(403, "启动时指定的连接文件只读。")
        # FastAPI's default validation errors may echo the submitted credential.
        try:
            body = await request.json()
        except ValueError as error:
            raise HTTPException(400, "请检查语音配置格式。") from error
        match body:
            case {"remove": True} if len(body) == 1:
                key = ""
            case {"api_key": str(value)} if len(body) == 1 and doubao.valid_key(value.strip()):
                key = value.strip()
            case _:
                raise HTTPException(400, "请输入有效的豆包 API Key，不能包含空格或换行。")
        try:
            doubao.save_key(home.connections_path, key)
        except (FileNotFoundError, ValueError) as error:
            raise HTTPException(400, "请检查 connections.json 中的连接配置。") from error
        return {"configured": bool(key), "readonly": False}

    @app.post("/api/dictation/test")
    async def test_connection(request: Request):
        require_local_browser(request)
        try:
            async with doubao.connection(doubao.api_key(home.connections_path)):
                return {"connected": True}
        except RecognitionError as error:
            raise HTTPException(400, str(error)) from error
        except InvalidStatus as error:
            raise HTTPException(502, "豆包拒绝连接，请检查密钥和服务权限。") from error
        except (OSError, WebSocketException) as error:
            raise HTTPException(502, "豆包连接中断或超时，请重试。") from error

    @app.websocket("/api/dictation")
    async def dictate(browser: WebSocket):
        # WebSocket handshakes bypass HTTP middleware and cannot set X-Konden.
        scheme = "https" if browser.url.scheme == "wss" else "http"
        if (len(browser.headers.getlist("host")) != 1
                or browser.headers.getlist("origin") != [f"{scheme}://{browser.url.netloc}"]
                or browser.scope["subprotocols"] != [PROTOCOL]):
            await browser.close(code=1008)
            return
        await browser.accept(subprotocol=PROTOCOL)
        try:
            async with asyncio.timeout(300):
                await _dictate(browser, home)
        except* WebSocketDisconnect:
            pass
        except* RecognitionError as errors:
            await browser.send_json({"type": "error", "message": str(errors.exceptions[0])})
        except* InvalidStatus:
            await browser.send_json({"type": "error", "message": "豆包连接被拒绝，请检查密钥和服务权限。"})
        except* (OSError, WebSocketException):
            await browser.send_json({"type": "error", "message": "豆包连接中断或超时，请重试。"})
        finally:
            if browser.client_state == browser.application_state == WebSocketState.CONNECTED:
                await browser.close()
