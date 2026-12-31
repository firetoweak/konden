"""Web conversation interface. The Assistant owns all actions."""
import asyncio
from base64 import b64decode
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from konden.assistant.attachments import (
    MAX_SOURCE_BYTES,
    AttachmentRejected,
    is_image_attachment_id,
    is_valid_attachment_id,
)
from konden.assistant.conversation import MAX_TOPIC_TITLE_LENGTH, Page
from konden.assistant.inputs import InputConflict
from konden.assistant.main import open_main_session
from konden.channels.connections import mount_connections
from konden.channels.dictation import mount_dictation
from konden.channels.lan import LanAccess
from konden.channels.local_browser import require_local_browser
from konden.channels.model_settings import mount_settings
from konden.channels.trace import mount_trace
from konden.channels.workbench import mount_workbench
from konden.config import AssistantConfig
from konden.paths import KondenHome


class Delivery(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    delivery_id: str = Field(min_length=1, max_length=128)


class SceneElement(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: int = Field(gt=0)
    role: str = Field(max_length=80)
    label: str = Field(max_length=120)
    disabled: bool = False
    outside: bool = False
    checked: bool | None = None
    filled: bool | None = None
    center: list[Annotated[int, Field(ge=0, le=1000)]] | None = Field(default=None, min_length=2, max_length=2)


class Scene(Delivery):
    kind: Literal["start", "change", "voice", "pause", "stop"]
    tab: str | None = Field(default=None, max_length=180)
    title: str = Field(default="", max_length=240)
    change: str = Field(default="", max_length=360)
    visible_text: str = Field(default="", max_length=1800)
    pointer: str = Field(default="", max_length=200)
    observed_at: str = Field(max_length=40)
    elements: list[SceneElement] = Field(default_factory=list, max_length=90)
    viewport: list[int] = Field(default_factory=list, max_length=2)
    screenshot: str | None = Field(default=None, max_length=4_000_000)


class PlanChange(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["routine", "reminder", "subscription"]
    identity: str = Field(min_length=1, max_length=256)
    action: Literal["pause", "resume", "cancel"]


class RoutineEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    routine_id: str = Field(min_length=1, max_length=256)
    name: str = Field(min_length=1, max_length=80)
    intent: str = Field(min_length=1, max_length=4000)
    schedule: str = Field(min_length=1, max_length=128)


class ExternalAgentChange(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    identity: str | None = Field(default=None, min_length=1, max_length=80)
    action: Literal["enable", "disable", "default", "clear_default", "add"]


class AgentPreferences(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    model: str | None = Field(default=None, min_length=1)
    thought_level: str | None = Field(default=None, min_length=1)
    speed: str | None = Field(default=None, min_length=1)
    mode: str | None = Field(default=None, min_length=1, max_length=100, pattern=r"^[^\x00]*\S[^\x00]*$")


class MemoryEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: int = Field(ge=0)
    content: str


class Send(Delivery):
    text: str
    artifact_refs: list[str] = Field(default_factory=list)
    reply_to: str | None = None
    new_conversation: bool = False


class TopicTitleEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    title: str

    @field_validator("title")
    @classmethod
    def normalize_title(cls, value: str) -> str:
        clean = " ".join(value.split())
        if len(clean) > MAX_TOPIC_TITLE_LENGTH:
            raise ValueError(f"话题名称不能超过 {MAX_TOPIC_TITLE_LENGTH} 个字符。")
        return clean


class TopicPinEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    pinned: bool


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    owner: str
    request: str


class ExternalDecision(Decision):
    option: str


class ControlDecision(Decision):
    approved: bool
    credentials: dict[str, object] | None = Field(default=None, repr=False)


class AuthorizationDecision(Decision):
    decision: Literal["once", "standing", "denied"]
    scope: str | None = Field(default=None, max_length=120)
    rule: str | None = Field(default=None, max_length=1000)
    note: str | None = Field(default=None, max_length=500)


class AuthorizationEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(min_length=1, max_length=128)
    scope: str = Field(min_length=1, max_length=120)
    rule: str = Field(min_length=1, max_length=1000)


class AuthorizationRevoke(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(min_length=1, max_length=128)


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    owner: str
    question: str
    text: str = Field(pattern=r"\S")


def create_app(home: KondenHome, config: AssistantConfig, assets: Path, *,
               workspace: Path | None = None, lan_password: str | None = None):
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
            try:
                yield
            finally:
                trace.shutdown(wait=False, cancel_futures=True)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def check_request(request: Request, call_next):
        if request.url.path == "/api/internal/events":
            auth = request.headers.get("authorization", "")
            token = auth.removeprefix("Bearer ").strip() if auth.startswith("Bearer ") else None
            if not hasattr(app.state, "main") or not app.state.main.verify_push_token(token):
                return JSONResponse({"detail": "本机事件推送鉴权失败。"}, status_code=403)
        elif request.url.path.startswith("/api/"):
            origin = request.headers.get("origin")
            if request.headers.get("x-konden") != "1" or (origin and origin != str(request.base_url).rstrip("/")):
                return JSONResponse({"detail": "仅允许同源页面操作。"}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Frame-Options"] = "DENY"
        return response

    if lan_password is None:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    else:
        app.add_middleware(LanAccess, password=lan_password)

    mount_dictation(app, home)
    trace = mount_trace(app, home)
    mount_workbench(app, home)
    managed = config is not None and config.use_model_settings
    mount_connections(app, home, managed)
    if managed:
        mount_settings(app, home, config.llm)

    @app.get("/api/conversation")
    async def read(page: Annotated[Page, Depends()],
                   after: int | None = None, space: str | None = None,
                   directory_version: int | None = None):
        cursors = (page.before, page.newer, page.around)
        if (page.offset < 0 or page.since < 0 or any(v is not None and v < 1 for v in cursors)
                or sum(v is not None for v in (*cursors, page.target)) > 1
                or (after is not None and (after < 0 or page != Page()))
                or (directory_version is not None and directory_version < 0)
                or (page.index and any((*cursors, page.target)))
                or any(v == "" for v in (page.topic, page.target))):
            raise HTTPException(422, "对话分页参数冲突。")
        signal = changed
        snapshot = await app.state.main.conversation(
            space=space, after=after, page=page, directory_version=directory_version,
        )
        if not page.index and "messages" not in snapshot and "topics" not in snapshot:
            with suppress(TimeoutError):
                await asyncio.wait_for(signal.wait(), timeout=0.45 if snapshot["busy"] else 2)
            snapshot = await app.state.main.conversation(
                space=space, after=after, directory_version=directory_version,
            )
        if managed:
            snapshot["modelSettings"] = True
        return JSONResponse(snapshot)

    @app.post("/api/topics/{topic_id}/title")
    async def rename_topic(topic_id: str, body: TopicTitleEdit):
        title = await app.state.main.rename_topic(topic_id, body.title)
        notify()
        return {"id": topic_id, "title": title}

    @app.post("/api/topics/{topic_id}/pin")
    async def pin_topic(topic_id: str, body: TopicPinEdit):
        result = await app.state.main.pin_topic(topic_id, body.pinned)
        notify()
        return result

    @app.post("/api/internal/events")
    async def push_event(request: Request):
        try:
            body = await request.json()
        except Exception as error:
            raise HTTPException(422, "事件正文必须是有效 JSON。") from error
        try:
            result = await app.state.main.push_external_event(body)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        except RuntimeError as error:
            raise HTTPException(503, str(error)) from error
        notify()
        return result

    @app.get("/api/capabilities")
    async def capabilities():
        return await app.state.main.settings.capabilities()

    @app.get("/api/external/agents")
    async def external_agents():
        return app.state.main.settings.external_agents()

    @app.post("/api/external/agents")
    async def change_external_agent(body: ExternalAgentChange):
        settings = app.state.main.settings
        error = settings.update_external_agent(body.identity, body.action)
        if error:
            raise HTTPException(409, error)
        return settings.external_agents()

    @app.post("/api/external/agents/{identity}/check")
    async def check_external_agent(identity: str):
        return await app.state.main.settings.check_external_agent(identity)

    @app.post("/api/external/agents/{identity}/options")
    async def external_options(identity: str, model: str | None = Query(default=None, min_length=1)):
        return await app.state.main.settings.configure_external_agent(identity, {"model": model} if model else {})

    @app.post("/api/external/agents/{identity}/configure")
    async def configure_external_agent(identity: str, body: AgentPreferences):
        return await app.state.main.settings.configure_external_agent(identity, body.model_dump(exclude_none=True), save=True)

    @app.get("/api/context")
    async def context():
        return app.state.main.settings.context()

    @app.get("/api/authorizations")
    async def authorizations():
        return app.state.main.settings.authorizations()

    @app.post("/api/authorizations/update")
    async def update_authorization(body: AuthorizationEdit):
        settings = app.state.main.settings
        error = settings.update_authorization(body.id, scope=body.scope, rule=body.rule)
        if error:
            raise HTTPException(409, error)
        return settings.authorizations()

    @app.post("/api/authorizations/revoke")
    async def revoke_authorization(body: AuthorizationRevoke):
        settings = app.state.main.settings
        error = settings.revoke_authorization(body.id)
        if error:
            raise HTTPException(409, error)
        return settings.authorizations()

    @app.get("/api/plans")
    async def plans(refresh: bool = False):
        return await app.state.main.settings.plans(refresh=refresh)

    @app.post("/api/plans")
    async def change_plan(body: PlanChange):
        settings = app.state.main.settings
        error = await settings.change(body.kind, body.identity, body.action)
        if error:
            raise HTTPException(409, error)
        return await settings.plans()

    @app.post("/api/plans/routine")
    async def update_routine(body: RoutineEdit):
        settings = app.state.main.settings
        error = settings.update_routine(
            body.routine_id, name=body.name, intent=body.intent, schedule=body.schedule,
        )
        if error:
            raise HTTPException(409, error)
        return await settings.plans()

    @app.get("/api/memory")
    async def memory():
        return await app.state.main.dreams.view()

    @app.post("/api/memory")
    async def update_memory(body: MemoryEdit):
        result = await app.state.main.dreams.update(body.version, body.content)
        if not result["ok"]:
            raise HTTPException(409, result["error"])
        return await app.state.main.dreams.view()

    @app.get("/api/memory/{ref}")
    async def memory_source(ref: str):
        result = await app.state.main.dreams.source(ref)
        if result is None:
            raise HTTPException(404, "没有这条记忆。")
        return result

    @app.post("/api/dream")
    async def dream(body: Delivery):
        await app.state.main.dreams.request(body.delivery_id)
        return await app.state.main.dreams.view()

    @app.get("/api/dream/postponements")
    def earlier_postponements(before: Annotated[int, Query(gt=0, le=2**63 - 1)]):
        return app.state.main.dreams.earlier_postponements(before)

    @app.post("/api/attachments", status_code=201)
    async def upload(file: UploadFile):
        store = app.state.main.attachments
        if not file.filename:
            raise HTTPException(422, "缺少附件文件名。")
        mime = (file.content_type or "").split(";")[0].strip().lower()
        if mime == "image/jpg":
            mime = "image/jpeg"
        try:
            if mime in {"image/png", "image/jpeg", "image/webp", "image/gif"}:
                data = await file.read(MAX_SOURCE_BYTES + 1)
                image = await asyncio.to_thread(store.save_image, data, mime)
                return {"id": image.attachment_id, "name": file.filename, "image": True}
            saved = await store.save_file_upload(file.read, file.filename)
            return {"id": saved.attachment_id, "name": saved.name, "image": False}
        except AttachmentRejected as error:
            raise HTTPException(422, str(error)) from error

    @app.get("/api/attachments/{ref}")
    async def download(ref: str):
        store = app.state.main.attachments
        if not is_valid_attachment_id(ref) or not store.owns(ref):
            raise HTTPException(404, "找不到附件。")
        path = store.path(ref)
        if is_image_attachment_id(ref):
            return FileResponse(path, media_type=store.inspect(ref).mime)
        return FileResponse(path, media_type="application/octet-stream", filename=path.name)

    @app.post("/api/greet", status_code=204)
    async def greet(space: str):
        await app.state.main.greet(space)
        notify()

    @app.post("/api/realtime", status_code=204)
    async def observe(body: Scene, request: Request):
        require_local_browser(request)
        refs = ()
        if body.screenshot:
            try:
                image = await asyncio.to_thread(
                    app.state.main.attachments.save_image, b64decode(body.screenshot, validate=True), "image/jpeg",
                )
            except ValueError as exc:
                raise HTTPException(422, "工作区截图格式无效") from exc
            refs = (image.attachment_id,)
        await app.state.main.observe_workspace(
            body.delivery_id, body.kind,
            body.model_dump(exclude={"delivery_id", "kind", "screenshot"}, exclude_defaults=True),
            artifact_refs=refs,
        )
        notify()

    @app.post("/api/send", status_code=204)
    async def send(body: Send):
        if managed:
            app.state.main.models.require_ready()
        if not body.text.strip() and not body.artifact_refs:
            raise HTTPException(422, "消息不能为空。")
        await app.state.main.send(body.text if body.text.strip() else "［附件］", delivery_id=body.delivery_id,
                                  reply_to=body.reply_to, new_conversation=body.new_conversation,
                                  artifact_refs=tuple(body.artifact_refs))
        notify()

    @app.exception_handler(InputConflict)
    async def conflict(_request: Request, error: InputConflict):
        return JSONResponse({"detail": str(error)}, status_code=409)

    @app.post("/api/retry", status_code=204)
    async def retry():
        await app.state.main.retry()
        notify()

    @app.post("/api/answer", status_code=204)
    async def answer(body: Answer):
        await app.state.main.interactions.answer(body.owner, body.question, body.text)
        notify()

    @app.post("/api/control/decision", status_code=204)
    async def decide_control(body: ControlDecision):
        await app.state.main.interactions.decide(body.owner, body.request, body.approved, credentials=body.credentials)
        notify()

    @app.post("/api/authorizations/decision", status_code=204)
    async def decide_authorization(body: AuthorizationDecision):
        await app.state.main.interactions.decide_authorization(
            body.owner,
            body.request,
            body.decision,
            scope=body.scope,
            rule=body.rule,
            note=body.note,
        )
        notify()

    @app.post("/api/external/decision", status_code=204)
    async def decide_external(body: ExternalDecision):
        await app.state.main.decide_external(body.owner, body.request, body.option)
        notify()

    app.mount("/", StaticFiles(directory=assets, html=True))
    return app
