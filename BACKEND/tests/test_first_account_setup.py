import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock, patch

import account_setup
from app.services import user_store


class FirstAccountTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        database = patch.object(user_store, "DB_PATH", self.root / "accounts.sqlite3")
        database.start()
        self.addCleanup(database.stop)

    def test_packaged_setup_creates_both_roles_and_hashes_passwords(self):
        self.assertTrue(account_setup.ensure_first_account())
        self.assertEqual(user_store.authenticate("admin", "admin123"), {"username": "admin", "role": "Administrator"})
        self.assertEqual(user_store.authenticate("operator", "operator123"), {"username": "operator", "role": "Operator"})
        with closing(sqlite3.connect(user_store.DB_PATH)) as db:
            rows = db.execute("SELECT password_hash FROM users").fetchall()
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(":" in row[0] for row in rows))
        self.assertNotEqual(rows[0][0], rows[1][0])

    def test_existing_admin_password_and_role_are_never_changed(self):
        user_store.provision_first_administrator("admin", "Existing123!")
        self.assertFalse(user_store.provision_installation_accounts())
        self.assertIsNotNone(user_store.authenticate("admin", "Existing123!"))
        self.assertIsNone(user_store.authenticate("admin", "admin123"))
        self.assertIsNone(user_store.authenticate("operator", "operator123"))

    def test_even_disabled_account_prevents_factory_backfill(self):
        user_store.provision_first_administrator("owner", "Existing123!")
        with closing(sqlite3.connect(user_store.DB_PATH)) as db, db:
            db.execute("UPDATE users SET active=0")
        self.assertFalse(user_store.provision_installation_accounts())
        self.assertIsNone(user_store.authenticate("admin", "admin123"))

    def test_repeated_or_concurrent_setup_does_not_duplicate_accounts(self):
        user_store.initialize_users()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: user_store.provision_installation_accounts(), range(2)))
        self.assertEqual(sorted(results), [False, True])
        self.assertTrue(account_setup.ensure_first_account())
        with closing(sqlite3.connect(user_store.DB_PATH)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM users").fetchone()[0], 2)

    def test_factory_passwords_do_not_relax_signup_policy(self):
        user_store.initialize_users()
        with self.assertRaises(ValueError):
            user_store.create_user("tester", "operator123", "Tester")


class DesktopSessionTests(unittest.IsolatedAsyncioTestCase):
    async def test_desktop_requires_fresh_login_but_server_preserves_session(self):
        from app import main
        from app.models.auth import UserSession

        previous_admin = UserSession(username="admin", role="Administrator", logged_in=True)
        for managed in ("1", "0"):
            with self.subTest(desktop_managed=managed), \
                 patch.dict(os.environ, {"LENS_DESKTOP_MANAGED": managed}), \
                 patch.object(main.state, "SESSION", previous_admin), \
                 patch.object(main.state, "save_model") as save, \
                 patch.object(main, "initialize_users"), \
                 patch.object(main, "restore_user_session", return_value=previous_admin) as restore, \
                 patch.object(main.settings, "auto_create_demo", False), \
                 patch.object(main, "add_log"), \
                 patch.object(main, "maintain_runtime", new_callable=AsyncMock), \
                 patch.object(main.tabs, "close", new_callable=AsyncMock), \
                 patch.object(main, "stop_jobs", new_callable=AsyncMock), \
                 patch.object(main.storage_service, "start_recording_worker"), \
                 patch.object(main.storage_service, "shutdown_recording"), \
                 patch.object(main, "shutdown_workers"):
                async with main.lifespan(main.app):
                    self.assertEqual(main.state.SESSION.logged_in, managed != "1")
                    if managed == "1":
                        restore.assert_not_called()
                        save.assert_called_once_with("session.json", UserSession())
                    else:
                        restore.assert_called_once_with(previous_admin)
                        save.assert_not_called()
