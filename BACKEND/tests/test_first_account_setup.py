import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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

    def test_first_admin_can_login_and_existing_account_is_preserved(self):
        self.assertTrue(user_store.needs_first_account())
        user_store.provision_first_administrator("admin", "Example123!")
        self.assertEqual(user_store.authenticate("admin", "Example123!")["role"], "Administrator")
        self.assertFalse(user_store.needs_first_account())
        with self.assertRaisesRegex(ValueError, "already exist"):
            user_store.provision_first_administrator("other", "Replacement123!")
        self.assertIsNone(user_store.authenticate("other", "Replacement123!"))
        with patch.object(account_setup, "show_account_setup") as dialog:
            self.assertTrue(account_setup.ensure_first_account())
        dialog.assert_not_called()

    def test_weak_password_creates_no_account(self):
        with self.assertRaises(ValueError):
            user_store.provision_first_administrator("admin", "admin123")
        self.assertTrue(user_store.needs_first_account())

    def test_cancel_keeps_store_empty_and_removes_wait_marker(self):
        ready = self.root / "ready.json"
        def cancel():
            self.assertTrue(Path(str(ready) + ".setup").exists())
            return False
        with patch.dict(os.environ, {"LENS_DESKTOP_READY_FILE": str(ready)}), patch.object(account_setup, "show_account_setup", side_effect=cancel):
            self.assertFalse(account_setup.ensure_first_account())
        self.assertFalse(Path(str(ready) + ".setup").exists())
        self.assertTrue(user_store.needs_first_account())
