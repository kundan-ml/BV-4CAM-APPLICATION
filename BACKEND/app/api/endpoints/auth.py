"""Auth HTTP endpoints; public URLs and schemas are unchanged."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.api.dependencies import _require
from app.core.config import settings
from app.core.http_session import authorize_mutation, request_token
from app.core.login_budget import login_budget
from app.models.auth import (
    ChangePasswordRequest,
    CreateUserRequest,
    LoginRequest,
    UserSession,
)
from app.services import auth_sessions
from app.services import system_state as state
from app.services.user_store import authenticate, change_password, create_user

router = APIRouter(dependencies=[Depends(authorize_mutation)])


@router.post("/auth/login", response_model=UserSession)
def login(req: LoginRequest, request: Request, response: Response):
    login_budget.check(
        req.username, request.client.host if request.client else "unknown"
    )
    user = authenticate(req.username, req.password)
    if user is None:
        raise HTTPException(401, "Invalid username or password")
    session = UserSession(username=user["username"], role=user["role"], logged_in=True)
    token = auth_sessions.create_session(user["username"], request_token(request))
    response.set_cookie(
        auth_sessions.COOKIE_NAME,
        token,
        max_age=settings.session_ttl_minutes * 60,
        httponly=True,
        secure=settings.session_cookie_secure or request.url.scheme == "https",
        samesite="lax",
        path="/",
    )
    response.headers["Cache-Control"] = "no-store"
    state.add_log("info", f"User {session.username} logged in as {session.role}")
    return session


@router.post("/auth/users", status_code=201)
def add_user(req: CreateUserRequest):
    _require("Administrator")
    try:
        user = create_user(req.username, req.password, req.role)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    state.add_log(
        "info",
        f"User {user['username']} created with role {user['role']} by {state.current_session().username}",
    )
    return user


@router.post("/auth/password")
def update_password(req: ChangePasswordRequest, request: Request, response: Response):
    _require("Operator")
    session = state.current_session()
    login_budget.check(
        session.username, request.client.host if request.client else "unknown"
    )
    token = request_token(request)
    try:
        change_password(
            session.username,
            req.current_password,
            req.new_password,
            keep_token_hash=auth_sessions.token_hash(token) if token else None,
        )
    except PermissionError as error:
        raise HTTPException(401, str(error)) from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    response.headers["Cache-Control"] = "no-store"
    state.add_log(
        "info", f"Password changed by {session.username}; other sessions revoked"
    )
    return {"changed": True}


@router.post("/auth/logout", response_model=UserSession)
def logout(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    auth_sessions.revoke_session(request_token(request))
    response.delete_cookie(auth_sessions.COOKIE_NAME, path="/")
    state.add_log("info", "User logged out")
    return UserSession()


@router.get("/auth/activity")
def idle_status(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    session, remaining = auth_sessions.session_status(request_token(request))
    return {"logged_in": session.logged_in, "remaining_seconds": remaining}


@router.post("/auth/activity")
def record_activity(request: Request):
    session, remaining = auth_sessions.session_status(
        request_token(request), touch=True
    )
    return {"logged_in": session.logged_in, "remaining_seconds": remaining}


@router.get("/auth/current", response_model=UserSession)
def current_user(response: Response):
    response.headers["Cache-Control"] = "no-store"
    return state.current_session()


@router.post("/auth/desktop-exit-ticket")
def desktop_exit_ticket(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    _require("Administrator")
    try:
        ticket = auth_sessions.exit_ticket(request_token(request))
    except PermissionError as error:
        raise HTTPException(403, str(error)) from error
    return {"ticket": ticket}


@router.post("/auth/desktop-exit/validate", response_model=UserSession)
def validate_desktop_exit(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    if request.client is None or request.client.host not in {"127.0.0.1", "::1"}:
        raise HTTPException(403, "Desktop verification is local only")
    session = auth_sessions.consume_exit_ticket(request_token(request))
    if not session.logged_in:
        raise HTTPException(403, "Exit permission expired or unavailable")
    return session
