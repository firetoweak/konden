"""Local browser boundary for credential settings."""
from fastapi import HTTPException, Request

_LOCAL_ONLY = "请在运行 konden 的电脑上打开本机页面进行此操作。"


def require_local_browser(request: Request) -> int:
    if (request.client is None or request.client.host not in {"127.0.0.1", "::1"}
            or request.url.scheme != "http" or request.url.hostname not in {"127.0.0.1", "localhost"}):
        raise HTTPException(403, _LOCAL_ONLY)
    if request.method == "POST" and request.headers.get("origin") != f"http://{request.url.netloc}":
        raise HTTPException(403, _LOCAL_ONLY)
    return request.scope["server"][1]
