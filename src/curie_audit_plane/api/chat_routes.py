from __future__ import annotations

import re
import secrets
from collections.abc import Callable
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from curie_audit_plane.chat import ChatRefused, ChatService, visitor_key

COOKIE = "curie_visitor"
COOKIE_MAX_AGE = 60 * 60 * 24 * 30
_COOKIE_RE = re.compile(r"[A-Za-z0-9_-]{32}")
_NETWORK_RE = re.compile(r"[0-9a-f]{64}")


class TurnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    patient_id: str = Field(min_length=1, max_length=64)
    kind: Literal["question", "summary", "vitals", "handoff"]
    question: str | None = Field(default=None, min_length=1, max_length=500)
    model: str | None = Field(default=None, min_length=1, max_length=64)

    @model_validator(mode="after")
    def _question_only_for_questions(self) -> TurnRequest:
        if (self.kind == "question") != (self.question is not None):
            raise ValueError("send a question with kind 'question', and only then")
        return self


def _visitor(curie_visitor: Annotated[str | None, Cookie()] = None) -> str | None:
    return visitor_key(curie_visitor) if curie_visitor and _COOKIE_RE.fullmatch(curie_visitor) else None


Visitor = Annotated[str | None, Depends(_visitor)]


def chat_router(chat: ChatService, authorize: Callable[..., Any]) -> APIRouter:
    router = APIRouter(prefix="/chat", dependencies=[Depends(authorize)])

    def _call(action: Callable[..., Any], *args: Any) -> Any:
        try:
            return action(*args)
        except ChatRefused as exc:
            detail: dict[str, object] = {"code": exc.code, "message": str(exc)}
            if exc.retry_at is not None:
                detail["retry_at"] = exc.retry_at.isoformat()
            raise HTTPException(status_code=exc.status, detail=detail) from exc

    @router.get("/status")
    def status(visitor: Visitor) -> dict[str, object]:
        return chat.status(visitor)

    @router.post("/turns", status_code=202)
    def ask(
        body: TurnRequest,
        request: Request,
        response: Response,
        visitor: Visitor,
        x_visitor_network: Annotated[str | None, Header()] = None,
    ) -> dict[str, str]:
        # Set by the web app's server, which holds the token, so visitors cannot choose it.
        network = x_visitor_network if _NETWORK_RE.fullmatch(x_visitor_network or "") else None
        if visitor is None:
            cookie = secrets.token_urlsafe(24)
            visitor = visitor_key(cookie)
            response.set_cookie(
                COOKIE,
                cookie,
                max_age=COOKIE_MAX_AGE,
                httponly=True,
                samesite="strict",
                secure=request.headers.get("x-forwarded-proto", request.url.scheme) == "https",
            )
        return {"id": _call(chat.ask, visitor, body.patient_id, body.kind, body.question, body.model, network)}

    @router.get("/turns")
    def turns(visitor: Visitor) -> dict[str, object]:
        return chat.turns(visitor)

    @router.get("/turns/{turn_id}")
    def turn(turn_id: str, visitor: Visitor) -> dict[str, object]:
        return _call(chat.turn, visitor, turn_id)

    @router.delete("/turns/{turn_id}", status_code=204)
    def cancel(turn_id: str, visitor: Visitor) -> None:
        _call(chat.cancel, visitor, turn_id)

    @router.get("/turns/{turn_id}/audit")
    def audit(turn_id: str, visitor: Visitor) -> dict[str, object]:
        return _call(chat.audit, visitor, turn_id)

    @router.get("/turns/{turn_id}/record")
    def record(turn_id: str, visitor: Visitor) -> dict[str, object]:
        return _call(chat.record, visitor, turn_id)

    return router
