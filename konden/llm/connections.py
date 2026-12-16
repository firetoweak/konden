"""Host 复用连接；每次调用读取新配置，在途请求持有自己的客户端。"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path

from konden.llm.api import LLMAuthenticationError
from konden.llm.config import load_connections
from thinllm import Endpoint, MissingProviderSetting, create_client, resolve_endpoint


@dataclass
class _Connection:
    endpoint: Endpoint
    client: object
    users: int = 0
    retired: bool = False


class ModelConnections:
    def __init__(self, path: Path, *, client_factory=create_client):
        self.path = path
        self._factory = client_factory
        self._current: dict[str, _Connection] = {}
        self._opening: dict[str, asyncio.Task] = {}
        self._retired: list[_Connection] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        if self._opening:
            await asyncio.gather(*self._opening.values())
        for connection in [*self._current.values(), *self._retired]:
            await connection.client.__aexit__(exc_type, exc, traceback)
        self._current.clear()
        self._retired.clear()

    def _endpoint(self, provider, model):
        settings = load_connections(self.path)
        try:
            return resolve_endpoint(model, settings[provider])
        except MissingProviderSetting as error:
            raise LLMAuthenticationError(f"请在 connections.json 中设置 {provider}.{error.setting}") from error

    async def _open(self, provider: str, endpoint: Endpoint):
        try:
            client = await asyncio.to_thread(self._factory, endpoint)
            previous = self._current.get(provider)
            self._current[provider] = _Connection(endpoint, client)
            if previous is not None:
                previous.retired = True
                if previous.users:
                    self._retired.append(previous)
                else:
                    await previous.client.__aexit__(None, None, None)
        finally:
            del self._opening[provider]

    async def chat(self, messages, model, tools=None, **kwargs):
        provider = model.partition("/")[0]
        while True:
            endpoint = self._endpoint(provider, model)
            connection = self._current.get(provider)
            if connection is not None and connection.endpoint == endpoint:
                break
            # TLS 初始化属于宿主，插话只取消当前等待者。
            if provider not in self._opening:
                self._opening[provider] = asyncio.create_task(self._open(provider, endpoint))
            await asyncio.shield(self._opening[provider])
        connection.users += 1
        try:
            return await connection.client.chat(messages, model, tools=tools, **kwargs)
        finally:
            connection.users -= 1
            if connection.retired and connection.users == 0:
                self._retired.remove(connection)
                await connection.client.__aexit__(None, None, None)
