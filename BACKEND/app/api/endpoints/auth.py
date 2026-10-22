"""Auth HTTP endpoints; public URLs and schemas are unchanged."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.api.dependencies import _require
from app.models.auth import CreateUserRequest, LoginRequest, UserSession
from app.services import system_state as state
from app.services.user_store import authenticate, create_user

router = APIRouter()


@router.post("/auth/login", response_model=UserSession)
def login(req: LoginRequest):
    user = authenticate(req.username, req.password)
    if user is None:
        raise HTTPException(401, "Invalid username or password")
    state.SESSION = UserSession(
        username=user["username"], role=user["role"], logged_in=True
    )
    state.SYSTEM_SETTINGS.role = state.SESSION.role
    state.save_model("session.json", state.SESSION)
    state.save_model("system_settings.json", state.SYSTEM_SETTINGS)
    state.add_log(
        "info", f"User {state.SESSION.username} logged in as {state.SESSION.role}"
    )
    return state.SESSION


@router.post("/auth/users", status_code=201)
def add_user(req: CreateUserRequest):
    _require("Administrator")
    try:
        user = create_user(req.username, req.password, req.role)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    state.add_log(
        "info",
        f"User {user['username']} created with role {user['role']} by {state.SESSION.username}",
    )
    return user


@router.post("/auth/logout", response_model=UserSession)
def logout():
    state.SESSION = UserSession()
    state.save_model("session.json", state.SESSION)
    state.add_log("info", "User logged out")
    return state.SESSION


@router.get("/auth/current", response_model=UserSession)
def current_user():
    return state.SESSION
