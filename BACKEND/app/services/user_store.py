from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
from datetime import datetime, timezone

from app.core.config import settings
from app.models.auth import UserSession
from app.persistence.database import connect_database, enable_concurrent_reads
from app.persistence.migrations import migrate_accounts

DB_PATH = settings.storage_path / "application.sqlite3"


def _connect():
    return connect_database(DB_PATH)


def _password_hash(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 210_000)
    return f"{salt.hex()}:{digest.hex()}"


def initialize_users(*, invalidate_sessions: bool = False) -> None:
    """Create/migrate the account store without creating default credentials.

    Existing accounts, password hashes and enabled states are preserved. An
    Administrator is never implicitly promoted to Superuser during migration.
    """
    with _connect() as connection:
        enable_concurrent_reads(connection)
        migrate_accounts(connection)
        from app.services.auth_sessions import initialize_sessions

        initialize_sessions(connection)
        if invalidate_sessions:
            connection.execute("DELETE FROM auth_sessions")


def authenticate(username: str, password: str) -> dict[str, str] | None:
    with _connect() as connection:
        row = connection.execute(
            "SELECT username, password_hash, role FROM users WHERE username=? COLLATE NOCASE AND active=1",
            (username.strip(),),
        ).fetchone()
    if row is None:
        return None
    salt_hex, expected_hex = row["password_hash"].split(":", 1)
    actual = _password_hash(password, bytes.fromhex(salt_hex)).split(":", 1)[1]
    if not hmac.compare_digest(actual, expected_hex):
        return None
    return {"username": row["username"], "role": row["role"]}


def user_exists(username: str) -> bool:
    with _connect() as connection:
        return (
            connection.execute(
                "SELECT 1 FROM users WHERE username=? COLLATE NOCASE AND active=1",
                (username,),
            ).fetchone()
            is not None
        )


def change_password(
    username: str,
    current_password: str,
    new_password: str,
    *,
    keep_token_hash: str | None = None,
) -> None:
    """Change only the verified caller; revoke other sessions in the same transaction."""
    _validate_password(new_password)
    if hmac.compare_digest(current_password.encode(), new_password.encode()):
        raise ValueError("Choose a different password from your current password")
    replacement = _password_hash(new_password)
    with _connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT username,password_hash FROM users WHERE username=? COLLATE NOCASE AND active=1",
            (username,),
        ).fetchone()
        if row is None:
            raise PermissionError("Current password is incorrect")
        salt_hex, expected = row["password_hash"].split(":", 1)
        actual = _password_hash(current_password, bytes.fromhex(salt_hex)).split(
            ":", 1
        )[1]
        if not hmac.compare_digest(actual, expected):
            raise PermissionError("Current password is incorrect")
        connection.execute(
            "UPDATE users SET password_hash=? WHERE username=?",
            (replacement, row["username"]),
        )
        # Desktop exit tickets and every other browser session are invalidated.
        connection.execute(
            "DELETE FROM auth_sessions WHERE username=? AND (token_hash<>? OR purpose<>'browser')",
            (row["username"], keep_token_hash or ""),
        )


def restore_user_session(session: UserSession) -> UserSession:
    """A persisted session must not confer a role absent from the user database."""
    if not session.logged_in:
        return UserSession()
    with _connect() as connection:
        row = connection.execute(
            "SELECT username,role FROM users WHERE username=? COLLATE NOCASE AND active=1",
            (session.username,),
        ).fetchone()
    if row is None:
        return UserSession()
    return UserSession(username=row["username"], role=row["role"], logged_in=True)


def _validate_credentials(username: str, password: str) -> str:
    normalized = username.strip()
    if not 3 <= len(normalized) <= 48:
        raise ValueError("Username must contain 3 to 48 characters")
    _validate_password(password)
    return normalized


def _validate_password(password: str) -> None:
    if (
        not 8 <= len(password) <= 128
        or not re.search(r"[A-Z]", password)
        or not re.search(r"[a-z]", password)
        or not re.search(r"\d", password)
        or not re.search(r"[^A-Za-z0-9]", password)
    ):
        raise ValueError(
            "Password must contain 8 to 128 characters and include uppercase, lowercase, a number, and a special symbol"
        )


def _insert_user(username: str, password: str, role: str) -> dict[str, str]:
    normalized = _validate_credentials(username, password)
    try:
        with _connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if connection.execute(
                "SELECT 1 FROM users WHERE username=? COLLATE NOCASE", (normalized,)
            ).fetchone():
                raise ValueError(
                    "A user with this name already exists; existing accounts are never changed by provisioning"
                )
            connection.execute(
                "INSERT INTO users (username, password_hash, role, active, created_at) VALUES (?, ?, ?, 1, ?)",
                (
                    normalized,
                    _password_hash(password),
                    role,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
    except sqlite3.IntegrityError as exc:
        raise ValueError("A user with this name already exists") from exc
    return {"username": normalized, "role": role}


def create_user(username: str, password: str, role: str) -> dict[str, str]:
    """The existing browser API may create only Operator/Tester accounts."""
    if role not in {"Operator", "Tester"}:
        raise ValueError("Unsupported user role")
    return _insert_user(username, password, role)


def provision_privileged_user(
    username: str, password: str, role: str
) -> dict[str, str]:
    """Local machine-owner operation; deliberately not exposed by an HTTP API."""
    if role not in {"Administrator", "Superuser"}:
        raise ValueError("Provisioning supports Administrator or Superuser only")
    initialize_users()
    return _insert_user(username, password, role)


def provision_first_administrator(username: str, password: str) -> dict[str, str]:
    """Local desktop setup only. Atomically refuse any nonempty account store."""
    normalized = _validate_credentials(username, password)
    initialize_users()
    with _connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if connection.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            raise ValueError(
                "Accounts already exist. Sign in with an existing account."
            )
        connection.execute(
            "INSERT INTO users (username, password_hash, role, active, created_at) VALUES (?, ?, 'Administrator', 1, ?)",
            (
                normalized,
                _password_hash(password),
                datetime.now(timezone.utc).isoformat(),
            ),
        )
    return {"username": normalized, "role": "Administrator"}


def needs_first_account() -> bool:
    initialize_users()
    with _connect() as connection:
        return connection.execute("SELECT 1 FROM users LIMIT 1").fetchone() is None


def provision_installation_accounts() -> bool:
    """Desktop factory setup, not an HTTP API or password-policy exception.

    Only an entirely empty store receives the deployment-owner's requested
    credentials. Never reset, promote, reactivate or backfill existing accounts.
    Regular signup continues to require a strong password.
    """
    initialize_users()
    with _connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if connection.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            return False
        created_at = datetime.now(timezone.utc).isoformat()
        connection.executemany(
            "INSERT INTO users (username,password_hash,role,active,created_at) VALUES (?,?,?,1,?)",
            [
                ("admin", _password_hash("admin123"), "Administrator", created_at),
                ("operator", _password_hash("operator123"), "Operator", created_at),
            ],
        )
    return True
