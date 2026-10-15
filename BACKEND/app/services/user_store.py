from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone

from app.core.config import settings
from app.models.schemas import UserSession

DB_PATH = settings.storage_path / "application.sqlite3"


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def _password_hash(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 210_000)
    return f"{salt.hex()}:{digest.hex()}"


def initialize_users() -> None:
    """Create/migrate the account store without creating default credentials.

    Existing accounts, password hashes and enabled states are preserved. An
    Administrator is never implicitly promoted to Superuser during migration.
    """
    with _connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        existing = connection.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='users'").fetchone()
        needs_migration = existing is not None and "'Superuser'" not in (existing["sql"] or "")
        table = "users_next" if needs_migration else "users"
        create_prefix = "CREATE TABLE" if needs_migration else "CREATE TABLE IF NOT EXISTS"
        connection.execute(f"""
            {create_prefix} {table} (
                username TEXT PRIMARY KEY,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('Administrator', 'Operator', 'Tester', 'Service', 'Superuser')),
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            )
        """)
        if needs_migration:
            connection.execute("INSERT INTO users_next (username,password_hash,role,active,created_at) SELECT username,password_hash,role,active,created_at FROM users")
            connection.execute("DROP TABLE users")
            connection.execute("ALTER TABLE users_next RENAME TO users")


def authenticate(username: str, password: str) -> dict[str, str] | None:
    with _connect() as connection:
        row = connection.execute(
            "SELECT username, password_hash, role FROM users WHERE lower(username)=lower(?) AND active=1",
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
        return connection.execute(
            "SELECT 1 FROM users WHERE lower(username)=lower(?) AND active=1",
            (username,),
        ).fetchone() is not None


def restore_user_session(session: UserSession) -> UserSession:
    """A persisted session must not confer a role absent from the user database."""
    if not session.logged_in:
        return UserSession()
    with _connect() as connection:
        row = connection.execute(
            "SELECT username,role FROM users WHERE lower(username)=lower(?) AND active=1",
            (session.username,),
        ).fetchone()
    if row is None:
        return UserSession()
    return UserSession(username=row["username"], role=row["role"], logged_in=True)


def _validate_credentials(username: str, password: str) -> str:
    normalized = username.strip()
    if not 3 <= len(normalized) <= 48:
        raise ValueError("Username must contain 3 to 48 characters")
    if (not 8 <= len(password) <= 128 or not re.search(r"[A-Z]", password) or
            not re.search(r"[a-z]", password) or not re.search(r"\d", password) or
            not re.search(r"[^A-Za-z0-9]", password)):
        raise ValueError("Password must contain 8 to 128 characters and include uppercase, lowercase, a number, and a special symbol")
    return normalized


def _insert_user(username: str, password: str, role: str) -> dict[str, str]:
    normalized = _validate_credentials(username, password)
    try:
        with _connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if connection.execute("SELECT 1 FROM users WHERE lower(username)=lower(?)", (normalized,)).fetchone():
                raise ValueError("A user with this name already exists; existing accounts are never changed by provisioning")
            connection.execute(
                "INSERT INTO users (username, password_hash, role, active, created_at) VALUES (?, ?, ?, 1, ?)",
                (normalized, _password_hash(password), role, datetime.now(timezone.utc).isoformat()),
            )
    except sqlite3.IntegrityError as exc:
        raise ValueError("A user with this name already exists") from exc
    return {"username": normalized, "role": role}


def create_user(username: str, password: str, role: str) -> dict[str, str]:
    """The existing browser API may create only Operator/Tester accounts."""
    if role not in {"Operator", "Tester"}:
        raise ValueError("Unsupported user role")
    return _insert_user(username, password, role)


def provision_privileged_user(username: str, password: str, role: str) -> dict[str, str]:
    """Local machine-owner operation; deliberately not exposed by an HTTP API."""
    if role not in {"Administrator", "Superuser"}:
        raise ValueError("Provisioning supports Administrator or Superuser only")
    initialize_users()
    return _insert_user(username, password, role)
