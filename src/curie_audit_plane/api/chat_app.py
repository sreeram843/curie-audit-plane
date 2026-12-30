"""The backend a public tunnel reaches: the chat routes only. No console, records API, docs or MIMIC demo."""

from __future__ import annotations

from fastapi import FastAPI
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from curie_audit_plane.api.chat_routes import chat_router
from curie_audit_plane.auth import AuthConfig, Role, authorization_dependency
from curie_audit_plane.chat import ChatService

MAX_BODY_BYTES = 8192
MIN_TOKEN_LENGTH = 32


class _Door:
    """Turns strangers away before anything is read, looked up or written down.

    The tunnel's address is public, so scans are certain. Refusals are not audited: that would let anyone
    fill the audit store.
    """

    def __init__(self, app: ASGIApp, auth: AuthConfig) -> None:
        self.app = app
        self.auth = auth

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] != "http":
            return None
        headers = {name.lower(): value.decode("latin-1") for name, value in scope["headers"]}
        scheme, _, token = headers.get(b"authorization", "").partition(" ")
        refusal = None
        if scheme.lower() != "bearer" or self.auth.resolve(token.strip()) is None:
            refusal = JSONResponse({"detail": "not allowed"}, 401)
        elif b"transfer-encoding" in headers:
            refusal = JSONResponse({"detail": "send a content length"}, 411)
        elif not headers.get(b"content-length", "0").isdecimal():
            refusal = JSONResponse({"detail": "bad content length"}, 400)
        elif int(headers.get(b"content-length", "0")) > MAX_BODY_BYTES:
            refusal = JSONResponse({"detail": "too large"}, 413)
        await (refusal or self.app)(scope, receive, send)
        return None


def create_chat_app(chat: ChatService, token: str) -> FastAPI:
    if len(token) < MIN_TOKEN_LENGTH:
        raise ValueError(f"CAP_CHAT_TOKEN must have at least {MIN_TOKEN_LENGTH} characters")
    auth = AuthConfig({token: Role.CHAT})
    app = FastAPI(title="Curie chart chat", docs_url=None, redoc_url=None, openapi_url=None)
    app.include_router(chat_router(chat, authorization_dependency(auth, "chat")))
    app.add_middleware(_Door, auth=auth)
    return app
