from __future__ import annotations

import os
import secrets
from collections.abc import Awaitable, Callable
from hmac import compare_digest

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp

from oh_goon.api.errors import ApiErrorResponse
from oh_goon.core import local_access_protocol
from oh_goon.core.errors import ErrorKind

LOCAL_ACCESS_HEADER = "X-Oh-Goon-Local-Access"
LOCAL_ACCESS_STATUS_PATH = "/api/local-session"

RequestHandler = Callable[[Request], Awaitable[Response]]


def new_local_access_token() -> str:
    """Return a process-local 256-bit capability for the local control plane."""

    return secrets.token_urlsafe(32)


def ensure_local_access_token() -> str:
    """Return the configured token, creating one only in this process environment."""

    configured = os.environ.get(local_access_protocol.LOCAL_ACCESS_ENV)
    if configured:
        return configured
    token = new_local_access_token()
    os.environ[local_access_protocol.LOCAL_ACCESS_ENV] = token
    return token


def configured_local_access_token() -> str:
    """Fail closed when the ASGI app was started without an explicit launch owner."""

    token = os.environ.get(local_access_protocol.LOCAL_ACCESS_ENV)
    if not token:
        token = new_local_access_token()
    return token


class LocalAccessMiddleware(BaseHTTPMiddleware):
    """Require one process-local capability for every domain API request."""

    def __init__(self, app: ASGIApp, *, token: str) -> None:
        super().__init__(app)
        self._token = token.encode()

    async def dispatch(self, request: Request, call_next: RequestHandler) -> Response:
        if not request.url.path.startswith("/api/"):
            return await call_next(request)
        supplied = request.headers.get(LOCAL_ACCESS_HEADER)
        if supplied is not None and compare_digest(supplied.encode(), self._token):
            return await call_next(request)
        payload = ApiErrorResponse(
            code="LOCAL_ACCESS_REQUIRED",
            kind=ErrorKind.INVALID_REQUEST,
            message="Local access authorization is required",
        )
        return JSONResponse(status_code=401, content=payload.model_dump(mode="json"))


def install_local_access_status(app: FastAPI) -> None:
    """Confirm browser access through the same header middleware as domain routes."""

    @app.get(LOCAL_ACCESS_STATUS_PATH, include_in_schema=False)
    async def local_session_status() -> Response:
        return Response(status_code=204, headers={"Cache-Control": "no-store"})
