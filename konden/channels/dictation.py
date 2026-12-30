"""一次浏览器听写独占一条上游连接，不接触会话或消息。"""
import asyncio
from contextlib import suppress
from typing import Literal

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from starlette.websockets import WebSocketState
from websockets.exceptions import InvalidStatus, WebSocketException

from konden.channels.local_browser import require_local_browser
from konden.config import write_json
from konden.media import doubao
from konden.media.doubao import RecognitionError
from konden.paths import KondenHome

PROTOCOL = "konden.dictation.v3"


class Turn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    speaker: Literal["user", "bot"]
    text: str = Field(min_length=1, max_length=500)


class Hotwords(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    hotwords: list[str]

    @field_validator("hotwords")
    @classmethod
    def normalize_hotwords(cls, words: list[str]) -> list[str]:
        unique = {}
        for item in words:
            for line in item.splitlines():
                word = line.strip()
                if word:
                    unique.setdefault(word.lower(), word)
        if sum(map(len, unique.values())) > 60:
            raise ValueError("hotwords too long")
        return list(unique.values())


class RecentContext(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    recent: bool


class SpeechSettings(Hotwords, RecentContext):
    pass


def read_settings(home: KondenHome) -> SpeechSettings:
    try:
        data = (home.root / "dictation.json").read_bytes()
    except FileNotFoundError:
        return SpeechSettings(hotwords=["Konden"], recent=False)
    return SpeechSettings.model_validate_json(data)


class Start(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    dialog: list[Turn] = Field(max_length=500)

    @field_validator("dialog")
    @classmethod
    def limit_dialog(cls, turns: list[Turn]) -> list[Turn]:
        if sum(len(turn.text) for turn in turns) > 500:
            raise ValueError("dialog too long")
        return turns


async def _receive(browser: WebSocket):
    message = await browser.receive()
    if message["type"] == "websocket.disconnect":
        raise WebSocketDisconnect(message["code"])
    return message


async def _relay(browser: WebSocket, key: str, start: Start, hotwords: list[str]):
    async with asyncio.TaskGroup() as group:
        # Keep listening for cancellation even during the upstream handshake and final drain.
        audio = group.create_task(_receive(browser))
        async with doubao.connection(key) as cloud:
            await cloud.send(doubao.start_frame([turn.model_dump() for turn in start.dialog], hotwords))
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
                    text, words, final = doubao.transcript(reply.result())
                    if final:
                        if not stopping:
                            raise RecognitionError("豆包提前结束了识别，请重试。")
                        await browser.send_json({"type": "final", "text": text, "words": words})
                        audio.cancel()
                        return
                    await browser.send_json({"type": "partial", "text": text, "words": words})
                    reply = group.create_task(cloud.recv())


async def _dictate(browser: WebSocket, home: KondenHome, settings: SpeechSettings):
    key = doubao.api_key(home.connections_path)
    await browser.send_json({"type": "configured", "recent": settings.recent})
    message = await _receive(browser)
    try:
        start = Start.model_validate_json(message.get("text") or "")
    except ValidationError as error:
        raise RecognitionError("听写上下文格式错误或超过 500 字。") from error
    if start.dialog and not settings.recent:
        raise RecognitionError("近期对话辅助识别已关闭。")
    await _relay(browser, key, start, settings.hotwords)


def mount_dictation(app: FastAPI, home: KondenHome):
    @app.get("/api/dictation/settings")
    async def settings():
        return read_settings(home)

    @app.post("/api/dictation/settings")
    async def save_settings(change: Hotwords | RecentContext):
        updated = read_settings(home).model_copy(update=change.model_dump())
        write_json(home.root / "dictation.json", updated.model_dump())
        return updated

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
        preferences = read_settings(home)
        await browser.accept(subprotocol=PROTOCOL)
        try:
            async with asyncio.timeout(300):
                await _dictate(browser, home, preferences)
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
                with suppress(WebSocketDisconnect):
                    await browser.close()
