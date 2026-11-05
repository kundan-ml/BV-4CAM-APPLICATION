"""Request-scoped identities and centralized baseline mutation permissions."""

from fastapi import Depends, HTTPException
from starlette.requests import HTTPConnection

from app.core.config import settings
from app.core.workers import WorkLane, run_worker
from app.services import auth_sessions
from app.services import system_state as state


def request_token(request: HTTPConnection) -> str | None:
    authorization = request.headers.get("authorization", "")
    if authorization:
        prefix, _, token = authorization.partition(" ")
        return token if prefix.lower() == "bearer" else None
    return request.cookies.get(auth_sessions.COOKIE_NAME)


async def session_context(request: HTTPConnection):
    session = request.scope.get("state", {}).get("bv4cam_verified_user")
    if session is None:
        session = await run_worker(
            WorkLane.AUTH, auth_sessions.session_user, request_token(request)
        )
    token = state.REQUEST_SESSION.set(session)
    try:
        yield session
    finally:
        state.REQUEST_SESSION.reset(token)


def validate_origin(request: HTTPConnection) -> None:
    origin = request.headers.get("origin")
    if origin:
        own_origin = f"{request.url.scheme}://{request.url.netloc}"
        if origin not in {*settings.cors_origin_list, own_origin}:
            raise HTTPException(403, "Request origin is not allowed")
    if request.headers.get("sec-fetch-site") == "cross-site" and not origin:
        raise HTTPException(403, "Cross-site request is not allowed")


def public_mutation(path: str) -> bool:
    return path.rstrip("/").endswith(
        ("/auth/login", "/auth/logout", "/auth/desktop-exit/validate")
    )


async def authorize_mutation(
    request: HTTPConnection, _session=Depends(session_context)
):
    if request.scope["type"] != "http" or request.scope.get("method") in {
        "GET",
        "HEAD",
        "OPTIONS",
    }:
        return
    validate_origin(request)
    if public_mutation(request.url.path):
        return
    if not state.can("Operator"):
        raise HTTPException(403, "Sign in to perform this action")
