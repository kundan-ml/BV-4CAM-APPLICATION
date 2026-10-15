"""Release account/role checks using temporary databases; no HALCON required."""
from __future__ import annotations

from contextlib import closing, redirect_stderr, redirect_stdout
import getpass
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import warnings

from pydantic import ValidationError

from app.core.config import settings
from app.core.roles import has_role
from app.models.schemas import CreateUserRequest, UserSession


class ReleaseAuthTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="release-auth-")
        self.root = Path(self.temporary.name)
        # Importing the store resolves storage once; isolate that initial access too.
        with patch.object(settings, "storage_root", str(self.root)):
            from app.services import user_store
        self.store = user_store
        self.db_patch = patch.object(user_store, "DB_PATH", self.root / "application.sqlite3")
        self.db_patch.start()

    def tearDown(self) -> None:
        self.db_patch.stop()
        self.temporary.cleanup()

    def rows(self) -> list[tuple]:
        with closing(sqlite3.connect(self.store.DB_PATH)) as connection, connection:
            return connection.execute("SELECT username,password_hash,role,active,created_at FROM users ORDER BY username").fetchall()

    def test_fresh_database_has_no_default_accounts(self) -> None:
        self.store.initialize_users()
        self.assertEqual(self.rows(), [])
        self.assertIsNone(self.store.authenticate("admin", "admin123"))
        self.assertIsNone(self.store.authenticate("operator", "operator123"))

    def test_both_previous_schemas_migrate_without_promoting_or_resetting_users(self) -> None:
        for previous_roles in ("'Administrator','Operator'", "'Administrator','Operator','Tester'"):
            with self.subTest(previous_roles=previous_roles):
                self.store.DB_PATH.unlink(missing_ok=True)
                password_hash = self.store._password_hash("ExistingPass9!")
                original = [("legacy.admin", password_hash, "Administrator", 1, "2026-10-01"),
                            ("disabled.operator", password_hash, "Operator", 0, "2026-09-15")]
                with closing(sqlite3.connect(self.store.DB_PATH)) as connection, connection:
                    connection.execute(f"CREATE TABLE users (username TEXT PRIMARY KEY,password_hash TEXT NOT NULL,role TEXT NOT NULL CHECK(role IN ({previous_roles})),active INTEGER NOT NULL DEFAULT 1,created_at TEXT NOT NULL)")
                    connection.executemany("INSERT INTO users VALUES (?,?,?,?,?)", original)
                self.store.initialize_users()
                self.store.initialize_users()  # Migration remains idempotent.
                self.assertEqual(self.rows(), sorted(original))
                self.assertEqual(self.store.authenticate("legacy.admin", "ExistingPass9!")["role"], "Administrator")
                self.assertIsNone(self.store.authenticate("disabled.operator", "ExistingPass9!"))
                self.store.provision_privileged_user("owner", "OwnerPassword9!", "Superuser")
                self.assertEqual(self.store.authenticate("owner", "OwnerPassword9!")["role"], "Superuser")

    def test_migration_failure_rolls_back_existing_database(self) -> None:
        with closing(sqlite3.connect(self.store.DB_PATH)) as connection, connection:
            connection.execute("CREATE TABLE users (username TEXT PRIMARY KEY,password_hash TEXT,role TEXT,active INTEGER,created_at TEXT)")
            connection.execute("INSERT INTO users VALUES ('legacy','hash','UnknownRole',1,'date')")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.initialize_users()
        self.assertEqual(self.rows(), [("legacy", "hash", "UnknownRole", 1, "date")])
        with closing(sqlite3.connect(self.store.DB_PATH)) as connection, connection:
            self.assertIsNone(connection.execute("SELECT 1 FROM sqlite_master WHERE name='users_next'").fetchone())

    def test_superuser_inherits_admin_but_admin_does_not_inherit_superuser(self) -> None:
        for required in ("NoUser", "Operator", "Tester", "Service", "Administrator", "Superuser"):
            self.assertTrue(has_role("Superuser", required))
        self.assertFalse(has_role("Administrator", "Superuser"))
        self.assertFalse(has_role("Unknown", "NoUser"))
        self.assertFalse(has_role("Superuser", "Typo"))
        self.assertEqual(UserSession(role="Superuser").role, "Superuser")

    def test_normal_user_creation_cannot_create_privileged_roles(self) -> None:
        self.store.initialize_users()
        for role in ("Administrator", "Superuser", "Service", "NoUser"):
            with self.subTest(role=role), self.assertRaises(ValueError):
                self.store.create_user("candidate", "ValidPassword9!", role)
            with self.subTest(schema_role=role), self.assertRaises(ValidationError):
                CreateUserRequest(username="candidate", password="ValidPassword9!", role=role)
        for role in ("Operator", "Tester"):
            created = self.store.create_user(role.lower(), "ValidPassword9!", role)
            self.assertEqual(created["role"], role)

    def test_provisioning_explicit_privileged_roles_and_hashing(self) -> None:
        for role in ("Administrator", "Superuser"):
            created = self.store.provision_privileged_user(role.lower(), "ValidPassword9!", role)
            self.assertEqual(created["role"], role)
            self.assertEqual(self.store.authenticate(role.upper(), "ValidPassword9!"), created)
        for row in self.rows():
            self.assertNotIn("ValidPassword9!", row[1])

    def test_provisioning_never_promotes_or_replaces_existing_user(self) -> None:
        self.store.provision_privileged_user("administrator", "ExistingPassword9!", "Administrator")
        before = self.rows()
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.store.provision_privileged_user("ADMINISTRATOR", "OtherPassword9!", "Superuser")
        self.assertEqual(self.rows(), before)

    def test_persisted_session_role_comes_from_database_not_session_file(self) -> None:
        self.store.provision_privileged_user("admin", "ExistingPassword9!", "Administrator")
        forged = UserSession(username="admin", role="Superuser", logged_in=True)
        restored = self.store.restore_user_session(forged)
        self.assertEqual(restored.role, "Administrator")
        self.assertTrue(restored.logged_in)
        with closing(sqlite3.connect(self.store.DB_PATH)) as connection, connection:
            connection.execute("UPDATE users SET active=0 WHERE username='admin'")
        self.assertFalse(self.store.restore_user_session(forged).logged_in)
        self.assertFalse(self.store.restore_user_session(UserSession()).logged_in)

    def test_provisioning_rejects_weak_or_wrong_role_credentials(self) -> None:
        for password in ("short1!", "lowercase9!", "UPPERCASE9!", "NoNumberHere!", "NoSymbolHere9", "A1!" + "b" * 126):
            with self.subTest(password_length=len(password)), self.assertRaises(ValueError):
                self.store.provision_privileged_user("owner", password, "Superuser")
        with self.assertRaises(ValueError):
            self.store.provision_privileged_user("owner", "ValidPassword9!", "Operator")
        self.assertEqual(self.rows(), [])

    def test_interactive_provisioning_does_not_print_password(self) -> None:
        from app.services.user_provision import run_interactive
        stdout = io.StringIO(); stderr = io.StringIO()
        with patch("getpass.getpass", side_effect=["OwnerPassword9!", "OwnerPassword9!"]), redirect_stdout(stdout), redirect_stderr(stderr):
            self.assertEqual(run_interactive("owner", "Superuser"), 0)
        self.assertNotIn("OwnerPassword9!", stdout.getvalue() + stderr.getvalue())
        self.assertIn("Created Superuser", stdout.getvalue())

    def test_interactive_mismatch_creates_no_account(self) -> None:
        from app.services.user_provision import run_interactive
        self.store.initialize_users()
        with patch("getpass.getpass", side_effect=["OwnerPassword9!", "AnotherPassword9!"]), redirect_stderr(io.StringIO()):
            self.assertEqual(run_interactive("owner", "Superuser"), 2)
        self.assertEqual(self.rows(), [])

    def test_interactive_console_does_not_allow_echo_fallback(self) -> None:
        from app.services.user_provision import run_interactive
        def no_secure_console(_prompt):
            warnings.warn("Cannot control echo on the terminal", getpass.GetPassWarning)
            return "OwnerPassword9!"
        with patch("getpass.getpass", side_effect=no_secure_console), redirect_stderr(io.StringIO()):
            self.assertEqual(run_interactive("owner", "Superuser"), 2)
        self.assertFalse(self.store.DB_PATH.exists())

    def test_fresh_session_signed_out_and_privileged_logged_out_session_denied(self) -> None:
        environment = dict(os.environ)
        environment.update(LENS_DATA_DIR=str(self.root / "fresh"), HALCON_BRIDGE_LIB="")
        for key in ("LENS_CONFIG_FILE", "LENS_ENV_FILE", "STORAGE_ROOT"):
            environment.pop(key, None)
        code = "from app.services import system_state as s; from app.models.schemas import UserSession; import json; initial=s.SESSION.model_dump(); s.SESSION=UserSession(username='owner',role='Superuser',logged_in=False); print(json.dumps({'initial':initial,'admin_allowed':s.can('Administrator')}))"
        result = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1], env=environment, check=True, text=True, capture_output=True)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["initial"], {"username": "NoUser", "role": "NoUser", "logged_in": False})
        self.assertFalse(payload["admin_allowed"])


if __name__ == "__main__":
    unittest.main()
