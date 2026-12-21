"""The ASGI app: REST endpoints at /, MCP (streamable HTTP) at /mcp."""

from __future__ import annotations

import hmac
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastmcp.utilities.lifespan import combine_lifespans
from starlette.types import ASGIApp, Receive, Scope, Send

from . import __version__
from .api import router
from .cache import Cache
from .config import Settings, get_settings
from .errors import AliExpressError
from .mcp_server import build_mcp
from .service import AllBackendsFailed, Service

log = logging.getLogger("aliexpress_api")

_OPEN_PATHS = ("/health", "/docs", "/openapi.json", "/redoc")


class ApiKeyMiddleware:
    """Checks the service API key on every path except health and docs.

    Accepts `Authorization: Bearer <key>`, `X-API-Key: <key>` or `?api_key=<key>`.
    """

    def __init__(self, app: ASGIApp, key: str):
        self.app = app
        self.key = key

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not self.key or scope["path"] in _OPEN_PATHS:
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        supplied = (
            request.headers.get("x-api-key")
            or _bearer(request.headers.get("authorization"))
            or request.query_params.get("api_key")
            or ""
        )
        if not hmac.compare_digest(supplied.encode(), self.key.encode()):
            response = JSONResponse(
                {"error": "unauthorized", "detail": "missing or wrong API key"}, status_code=401
            )
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


def _bearer(value: str | None) -> str | None:
    if value and value.lower().startswith("bearer "):
        return value[7:].strip()
    return None


def create_app(settings: Settings | None = None, service: Service | None = None) -> FastAPI:
    settings = settings or get_settings()
    service = service or Service(settings, Cache(settings.cache_path))
    mcp = build_mcp(service)
    mcp_app = mcp.http_app(path="/")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        log.info("backends: %s", service.status())
        yield
        await service.close()

    app = FastAPI(
        title="AliExpress API",
        version=__version__,
        description="Search and product lookups for AliExpress, as JSON. MCP endpoint at /mcp/.",
        lifespan=combine_lifespans(lifespan, mcp_app.lifespan),
    )
    app.state.service = service
    app.state.settings = settings

    @app.exception_handler(AliExpressError)
    async def aliexpress_error(request: Request, exc: AliExpressError) -> JSONResponse:
        body: dict = {"error": type(exc).__name__, "detail": exc.message}
        if isinstance(exc, AllBackendsFailed):
            body["attempts"] = exc.attempts
        return JSONResponse(body, status_code=exc.status)

    app.include_router(router)
    app.mount("/mcp", mcp_app)
    app.add_middleware(ApiKeyMiddleware, key=settings.api_key)
    return app


def run() -> None:
    import uvicorn

    settings = get_settings()
    logging.basicConfig(
        level=settings.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port, proxy_headers=True)


if __name__ == "__main__":
    run()
