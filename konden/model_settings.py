"""全局模型配置与页面可见的连接状态。"""
from __future__ import annotations

import asyncio

from konden.config import load_app_config, parse_app_config, write_json
from konden.llm.config import (
    ModelConfig,
    initial_connections,
    load_connections,
    provider_states,
)
from thinllm import (
    PROVIDERS,
    InvalidLLMResponse,
    LLMProviderError,
    LLMTransientError,
    MissingProviderSetting,
    list_models,
)
from thinllm.auth import ChatGPTSignIn, chatgpt_auth_path
from thinllm.errors import ChatGPTReauthorizationRequired

MODEL_REQUIRED = "请先在「设置 → 模型配置 → 已选模型」中选择当前模型。"


class ModelConfigurationError(ValueError):
    pass


class ModelCatalogUnavailable(RuntimeError):
    def __init__(self, message: str, *, reauthorize: bool = False):
        super().__init__(message)
        self.reauthorize = reauthorize


class ModelSettings:
    def __init__(self, home):
        self.path = home.config_path
        self.connections_path = home.connections_path
        self.config()
        if not self.connections_path.exists():
            write_json(self.connections_path, initial_connections())
        load_connections(self.connections_path)

    def config(self):
        return load_app_config(self.path)

    def begin_chatgpt_sign_in(self, redirect_uri: str) -> ChatGPTSignIn:
        connection = load_connections(self.connections_path)["openai-chatgpt"]
        return ChatGPTSignIn(chatgpt_auth_path(connection["auth_file"]), redirect_uri)

    async def catalog(self, provider: str) -> list[dict]:
        if provider not in PROVIDERS:
            raise ModelConfigurationError("没有这个供应商")
        connections = load_connections(self.connections_path)
        try:
            return await list_models(provider, connections[provider])
        except MissingProviderSetting as error:
            raise ModelConfigurationError(f"请配置 {provider}.{error.setting}") from error
        except (LLMProviderError, LLMTransientError, InvalidLLMResponse) as error:
            raise ModelCatalogUnavailable(str(error), reauthorize=isinstance(error, ChatGPTReauthorizationRequired)) from error

    async def validate_profiles(self, profiles: list[ModelConfig]) -> None:
        providers = {item.model.partition("/")[0] for item in profiles if item.reasoning_effort is not None}
        catalogs = await asyncio.gather(*(self.catalog(provider) for provider in sorted(providers)))
        entries = {item["model"]: item for catalog in catalogs for item in catalog}
        for profile in profiles:
            if profile.reasoning_effort is None:
                continue
            item = entries.get(profile.model)
            if item is None or profile.reasoning_effort not in item["reasoning_levels"]:
                raise ModelConfigurationError(f"{profile.model} 未提供推理档位 {profile.reasoning_effort}")

    async def test_profile(self, model: str, reasoning_effort: str | None) -> ModelConfig:
        try:
            profile = ModelConfig(model, 50000, reasoning_effort)
        except ValueError as error:
            raise ModelConfigurationError(str(error)) from error
        await self.validate_profiles([profile])
        return profile

    async def save_config(self, data: object) -> bool:
        try:
            updated = parse_app_config(data)
        except ValueError as error:
            raise ModelConfigurationError(str(error)) from error
        await self.validate_profiles(list(updated.models))
        first_setup = self.config().default is None and updated.default is not None
        write_json(self.path, updated.to_dict())
        return first_setup

    def provider_states(self) -> list[dict]:
        return provider_states(load_connections(self.connections_path))

    def require_ready(self):
        profile = self.config().default
        if profile is None:
            raise ModelConfigurationError(MODEL_REQUIRED)
        provider = profile.model.partition("/")[0]
        status = next(item for item in self.provider_states() if item["provider"] == provider)
        if not status["configured"]:
            raise ModelConfigurationError(f"请先在「供应商连接」中配置 {provider}.{status['missing']}")

    def view(self) -> dict:
        return {
            "config": self.config().to_dict(),
            "providers": self.provider_states(),
        }
