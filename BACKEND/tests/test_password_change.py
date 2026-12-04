"""Password rotation never resets accounts or grants a new role."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from starlette.requests import Request
from starlette.responses import Response

from app.api.endpoints.auth import update_password
from app.models.auth import ChangePasswordRequest, UserSession
from app.services import auth_sessions, system_state, user_store


class PasswordChangeTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path_patch = patch.object(
            user_store, "DB_PATH", Path(self.directory.name) / "accounts.sqlite3"
        )
        self.path_patch.start()
        self.addCleanup(self.path_patch.stop)
        user_store.initialize_users()
        user_store.create_user("operator", "Previous1!", "Operator")

    def test_only_current_session_survives_and_role_is_unchanged(self):
        current = auth_sessions.create_session("operator")
        other = auth_sessions.create_session("operator")
        user_store.change_password(
            "operator",
            "Previous1!",
            "Replacement2!",
            keep_token_hash=auth_sessions.token_hash(current),
        )
        self.assertIsNone(user_store.authenticate("operator", "Previous1!"))
        self.assertEqual(
            user_store.authenticate("operator", "Replacement2!")["role"], "Operator"
        )
        self.assertTrue(auth_sessions.session_user(current).logged_in)
        self.assertFalse(auth_sessions.session_user(other).logged_in)

    def test_wrong_password_weak_password_and_same_password_preserve_account(self):
        for current, new, error in [
            ("wrong", "Replacement2!", PermissionError),
            ("Previous1!", "weak", ValueError),
            ("Previous1!", "Previous1!", ValueError),
        ]:
            with self.subTest(new=new), self.assertRaises(error):
                user_store.change_password("operator", current, new)
        self.assertIsNotNone(user_store.authenticate("operator", "Previous1!"))

    def test_http_requires_signin_and_uses_the_session_user_not_request_username(self):
        request = Request(
            {
                "type": "http",
                "method": "POST",
                "path": "/api/v1/auth/password",
                "headers": [],
                "client": ("127.0.0.1", 1234),
            }
        )
        payload = ChangePasswordRequest(
            current_password="Previous1!", new_password="Replacement2!"
        )
        token = system_state.REQUEST_SESSION.set(UserSession())
        try:
            with self.assertRaises(HTTPException) as raised:
                update_password(payload, request, Response())
            self.assertEqual(raised.exception.status_code, 403)
        finally:
            system_state.REQUEST_SESSION.reset(token)
        token = system_state.REQUEST_SESSION.set(
            UserSession(username="operator", role="Operator", logged_in=True)
        )
        try:
            with (
                patch("app.api.endpoints.auth.login_budget.check"),
                patch.object(system_state, "add_log") as audit,
            ):
                self.assertEqual(
                    update_password(payload, request, Response()), {"changed": True}
                )
                self.assertNotIn("Replacement2!", str(audit.call_args))
                self.assertNotIn("Previous1!", str(audit.call_args))
        finally:
            system_state.REQUEST_SESSION.reset(token)

    def test_inactive_user_cannot_change_password(self):
        with user_store._connect() as connection:
            connection.execute("UPDATE users SET active=0 WHERE username='operator'")
        with self.assertRaises(PermissionError):
            user_store.change_password("operator", "Previous1!", "Replacement2!")

    def test_existing_legacy_username_does_not_block_password_rotation(self):
        with user_store._connect() as connection:
            connection.execute(
                "UPDATE users SET username='ab' WHERE username='operator'"
            )
        user_store.change_password("ab", "Previous1!", "Replacement2!")
        self.assertIsNotNone(user_store.authenticate("ab", "Replacement2!"))
