"""Opaque, revocable per-client sessions. Only token hashes are stored on disk."""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
import time

from app.core.config import settings
from app.models.auth import UserSession
from app.services import user_store

COOKIE_NAME = "bv4cam_session"


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def initialize_sessions(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE TABLE IF NOT EXISTS auth_sessions ("
        "token_hash TEXT PRIMARY KEY, username TEXT NOT NULL REFERENCES users(username) ON DELETE CASCADE, "
        "created_at REAL NOT NULL, expires_at REAL NOT NULL, purpose TEXT NOT NULL CHECK(purpose IN ('browser','desktop-exit')), "
        "parent_hash TEXT REFERENCES auth_sessions(token_hash) ON DELETE CASCADE)"
    )
    columns = {row[1] for row in connection.execute("PRAGMA table_info(auth_sessions)")}
    if "last_activity_at" not in columns:
        connection.execute("ALTER TABLE auth_sessions ADD COLUMN last_activity_at REAL")
        connection.execute(
            "UPDATE auth_sessions SET last_activity_at=? WHERE purpose='browser'",
            (time.time(),),
        )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS auth_sessions_expiry ON auth_sessions(expires_at)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS auth_sessions_user ON auth_sessions(username,created_at)"
    )
    connection.execute(
        "INSERT OR IGNORE INTO schema_migrations VALUES (2, 'revocable client sessions')"
    )


def create_session(username: str, previous_token: str | None = None) -> str:
    token = secrets.token_urlsafe(32)
    now = time.time()
    with user_store._connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("DELETE FROM auth_sessions WHERE expires_at<=?", (now,))
        if previous_token:
            connection.execute(
                "DELETE FROM auth_sessions WHERE token_hash=?",
                (token_hash(previous_token),),
            )
        # Limit orphaned sessions after repeated logins without cookie retention.
        connection.execute(
            "DELETE FROM auth_sessions WHERE token_hash IN (SELECT token_hash FROM auth_sessions "
            "WHERE username=? AND purpose='browser' ORDER BY created_at DESC LIMIT -1 OFFSET 31)",
            (username,),
        )
        connection.execute(
            "INSERT INTO auth_sessions VALUES (?,?,?,?,?,NULL,?)",
            (
                token_hash(token),
                username,
                now,
                now + settings.session_ttl_minutes * 60,
                "browser",
                now,
            ),
        )
    return token


def _idle_seconds() -> int:
    from app.services.system_state import SYSTEM_SETTINGS

    return SYSTEM_SETTINGS.autologoff_minutes * 60


def _browser_row(connection, digest: str):
    return connection.execute(
        "SELECT u.username,u.role,s.expires_at,s.last_activity_at FROM auth_sessions s "
        "JOIN users u ON u.username=s.username WHERE s.token_hash=? "
        "AND s.purpose='browser' AND u.active=1",
        (digest,),
    ).fetchone()


def session_status(
    token: str | None, *, touch: bool = False
) -> tuple[UserSession, float | None]:
    if not token or len(token) > 256 or not user_store.DB_PATH.is_file():
        return UserSession(), None
    digest = token_hash(token)
    with user_store._connect() as connection:
        if touch:
            connection.execute("BEGIN IMMEDIATE")
        row = _browser_row(connection, digest)
        if row is None:
            return UserSession(), None
        now = time.time()
        idle = _idle_seconds()
        deadline = min(row["expires_at"], row["last_activity_at"] + idle)
        if deadline <= now:
            connection.execute(
                "DELETE FROM auth_sessions WHERE token_hash=? AND purpose='browser' "
                "AND (expires_at<=? OR last_activity_at<=?)",
                (digest, now, now - idle),
            )
            return UserSession(), None
        if touch:
            connection.execute(
                "UPDATE auth_sessions SET last_activity_at=? WHERE token_hash=?",
                (now, digest),
            )
            deadline = min(row["expires_at"], now + idle)
        return UserSession(
            username=row["username"], role=row["role"], logged_in=True
        ), deadline - now


def session_user(token: str | None) -> UserSession:
    return session_status(token)[0]


def revoke_session(token: str | None) -> None:
    if token and user_store.DB_PATH.is_file():
        with user_store._connect() as connection:
            connection.execute(
                "DELETE FROM auth_sessions WHERE token_hash=?", (token_hash(token),)
            )


def exit_ticket(parent_token: str | None) -> str:
    token = secrets.token_urlsafe(32)
    now = time.time()
    with user_store._connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT s.username FROM auth_sessions s JOIN users u ON u.username=s.username "
            "WHERE s.token_hash=? AND s.purpose='browser' AND s.expires_at>? "
            "AND s.last_activity_at>? AND u.active=1 AND u.role IN ('Administrator','Superuser')",
            (token_hash(parent_token or ""), now, now - _idle_seconds()),
        ).fetchone()
        if row is None:
            raise PermissionError("Administrator session required")
        connection.execute("DELETE FROM auth_sessions WHERE expires_at<=?", (now,))
        connection.execute(
            "DELETE FROM auth_sessions WHERE parent_hash=?", (token_hash(parent_token),)
        )
        connection.execute(
            "INSERT INTO auth_sessions VALUES (?,?,?,?,?,?,NULL)",
            (
                token_hash(token),
                row["username"],
                now,
                now + 15,
                "desktop-exit",
                token_hash(parent_token),
            ),
        )
    return token


def consume_exit_ticket(token: str | None) -> UserSession:
    if not token or len(token) > 256 or not user_store.DB_PATH.is_file():
        return UserSession()
    with user_store._connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        now = time.time()
        row = connection.execute(
            "SELECT u.username,u.role FROM auth_sessions s JOIN users u ON u.username=s.username "
            "JOIN auth_sessions parent ON parent.token_hash=s.parent_hash "
            "WHERE s.token_hash=? AND s.purpose='desktop-exit' AND s.expires_at>? "
            "AND parent.expires_at>? AND parent.last_activity_at>? AND u.active=1 AND u.role IN ('Administrator','Superuser')",
            (token_hash(token), now, now, now - _idle_seconds()),
        ).fetchone()
        connection.execute(
            "DELETE FROM auth_sessions WHERE token_hash=? AND purpose='desktop-exit'",
            (token_hash(token),),
        )
    return (
        UserSession(username=row["username"], role=row["role"], logged_in=True)
        if row
        else UserSession()
    )
