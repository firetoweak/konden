"""Access control for an explicitly shared IPv4 listener."""
from base64 import b64encode
from secrets import compare_digest

from starlette.datastructures import Headers
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send


class LanAccess:
    def __init__(self, app: ASGIApp, password: str):
        self.app = app
        self.authorization = b"Basic " + b64encode(f"konden:{password}".encode())

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] not in {"http", "websocket"}:
            return await self.app(scope, receive, send)

        headers = Headers(scope=scope)
        address, port = scope["server"]
        hosts = {address}
        local = address == "127.0.0.1" and scope["client"][0] == "127.0.0.1"
        if local:
            hosts.add("localhost")
        allowed = {f"{host}:{port}" for host in hosts}
        if port == 80:
            allowed.update(hosts)
        valid = len(headers.getlist("host")) == 1 and headers["host"] in allowed

        # Dictation uses WebSocket and stays on the local browser.
        if scope["type"] == "websocket" and not (local and valid):
            return await send({"type": "websocket.close", "code": 1008})
        if not valid:
            response = PlainTextResponse("Invalid host header", 400)
        elif local:
            return await self.app(scope, receive, send)
        elif scope["path"] == "/api/internal/events":
            response = PlainTextResponse("Local only", 403)
        elif not compare_digest(headers.get("authorization", "").encode("latin1"), self.authorization):
            response = PlainTextResponse("Login required", 401, {"WWW-Authenticate": 'Basic realm="konden"'})
        else:
            return await self.app(scope, receive, send)
        return await response(scope, receive, send)
