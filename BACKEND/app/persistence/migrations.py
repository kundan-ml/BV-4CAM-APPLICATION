"""Idempotent account migrations; no credentials or role promotion are seeded."""

import sqlite3


def migrate_accounts(connection: sqlite3.Connection) -> None:
    connection.execute("BEGIN IMMEDIATE")
    existing = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='users'"
    ).fetchone()
    needs_migration = existing is not None and "'Superuser'" not in (
        existing["sql"] or ""
    )
    table = "users_next" if needs_migration else "users"
    prefix = "CREATE TABLE" if needs_migration else "CREATE TABLE IF NOT EXISTS"
    connection.execute(f"""{prefix} {table} (
        username TEXT PRIMARY KEY, password_hash TEXT NOT NULL,
        role TEXT NOT NULL CHECK(role IN ('Administrator', 'Operator', 'Tester', 'Service', 'Superuser')),
        active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL
    )""")
    if needs_migration:
        connection.execute(
            "INSERT INTO users_next (username,password_hash,role,active,created_at) SELECT username,password_hash,role,active,created_at FROM users"
        )
        connection.execute("DROP TABLE users")
        connection.execute("ALTER TABLE users_next RENAME TO users")
    connection.execute(
        "CREATE INDEX IF NOT EXISTS users_lookup_nocase ON users(username COLLATE NOCASE)"
    )
    connection.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, description TEXT NOT NULL)"
    )
    connection.execute(
        "INSERT OR IGNORE INTO schema_migrations VALUES (1, 'accounts and superuser roles')"
    )
