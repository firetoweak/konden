"""Local model preferences and independent capability checks."""
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
import httpx
from pydantic import BaseModel, ConfigDict, Field

from konden.assistant.model_connection import check_model_connection
from konden.channels.chatgpt_authorization import ChatGPTAuthorization
from konden.channels.local_browser import require_local_browser
from konden.media.images import ImageConfig, ImageGeneration
from konden.media.openai_images import ImageProviderError
from konden.model_settings import ModelCatalogUnavailable, ModelConfigurationError
from konden.search import SearchConfig, SearchSettings
from thinllm import InvalidLLMResponse, LLMProviderError, LLMTransientError


class ModelChoice(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    model: str
    reasoning_effort: str | None = None


class SearchTest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    config: SearchConfig
    query: str = Field(min_length=1, max_length=128, pattern=r"\S")


def mount_settings(app, home, llm):
    api = APIRouter(prefix="/api/model-settings")
    authorization = ChatGPTAuthorization()
    search = SearchSettings(home.connections_path, settings_path=home.root / "search.json")
    images = ImageGeneration(home.connections_path, settings_path=home.root / "image-generation.json")

    def models():
        return app.state.main.models

    @app.exception_handler(ModelConfigurationError)
    async def invalid(_request, error):
        return JSONResponse({"detail": str(error)}, status_code=400)

    @app.exception_handler(ModelCatalogUnavailable)
    async def missing(_request, error):
        data = {"detail": str(error)}
        if error.reauthorize:
            data["code"] = "reauthorize"
        return JSONResponse(data, status_code=502)

    @api.get("")
    async def settings():
        return {**models().view(), **models().selection("main")}

    @api.post("")
    async def save(body: dict):
        await models().save_config(body)
        first_setup = models().selected("main") is None
        models().select_first_default("main")
        if first_setup and models().selected("main") is not None:
            await app.state.main.dreams.resume_after_setup()
        return await settings()

    @api.get("/catalog/{provider}")
    async def catalog(provider: str):
        return await models().catalog(provider)

    @api.post("/select")
    async def select(body: ModelChoice):
        models().require_candidate(body.model)
        await models().test_profile(body.model, body.reasoning_effort)
        first_setup = models().selected("main") is None
        models().select("main", body.model, body.reasoning_effort)
        if first_setup:
            await app.state.main.dreams.resume_after_setup()
        return await settings()

    @api.post("/test")
    async def test(body: ModelChoice):
        profile = await models().test_profile(body.model, body.reasoning_effort)
        return await check_model_connection(llm, profile.model, reasoning_effort=profile.reasoning_effort)

    @api.post("/chatgpt/authorization", status_code=201)
    async def start(request: Request):
        return await authorization.start(models().begin_chatgpt_sign_in, require_local_browser(request))

    @api.get("/chatgpt/authorization/{attempt}")
    async def status(attempt: str, request: Request):
        require_local_browser(request)
        return authorization.status(attempt)

    @app.get("/auth/open/{attempt}")
    async def open_authorization(attempt: str, request: Request):
        require_local_browser(request)
        return authorization.open(attempt)

    @app.get("/auth/callback")
    async def callback(request: Request):
        require_local_browser(request)
        return await authorization.callback(request)

    @api.get("/search")
    async def search_settings():
        return search.config()

    @api.post("/search")
    async def save_search(body: SearchConfig):
        return search.save(body)

    @api.post("/search/test")
    async def test_search(body: SearchTest):
        try:
            return await search.search(body.query, body.config)
        except (LLMProviderError, LLMTransientError, InvalidLLMResponse) as error:
            return JSONResponse({"detail": str(error)}, status_code=502)
        except httpx.HTTPStatusError as error:
            return JSONResponse({"detail": f"DeepSeek 搜索失败（HTTP {error.response.status_code}）"}, status_code=502)
        except httpx.TransportError as error:
            return JSONResponse({"detail": f"DeepSeek 搜索连接失败（{type(error).__name__}）"}, status_code=502)

    @api.get("/images")
    async def image_settings():
        return images.config()

    @api.post("/images")
    async def save_images(body: ImageConfig):
        return images.save(body)

    @api.get("/images/catalog")
    async def image_catalog():
        try:
            return await images.catalog()
        except ImageProviderError as error:
            return JSONResponse({"detail": str(error)}, status_code=502)

    app.include_router(api)
