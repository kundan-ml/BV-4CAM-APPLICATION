"""Real session/permission and failure regressions using disposable accounts."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.request_budget import RequestBudgetMiddleware
from app.models.auth import UserSession
from app.models.datasets import DatasetManifest
from app.models.inspection import JobState, SampleInspection
from app.persistence.results import append_result, read_results, result_path
from app.services import auth_sessions, system_state, user_store


class SessionSecurityTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        temporary = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.root = Path(temporary)
        self.stack.enter_context(patch.object(settings, "storage_root", temporary))
        self.stack.enter_context(
            patch.object(user_store, "DB_PATH", self.root / "accounts.sqlite3")
        )
        # A legacy global administrator must never confer network permissions.
        self.stack.enter_context(
            patch.object(
                system_state,
                "SESSION",
                UserSession(username="legacy", role="Administrator", logged_in=True),
            )
        )
        self.stack.enter_context(patch.object(system_state, "add_log"))
        user_store.provision_first_administrator("owner", "OwnerPassword1!")
        user_store.create_user("operator", "OperatorPassword1!", "Operator")
        from app.api.routes import router
        from app.core.login_budget import LoginBudget

        self.stack.enter_context(
            patch("app.api.endpoints.auth.login_budget", LoginBudget())
        )

        app = FastAPI()
        app.include_router(router)
        app.add_middleware(RequestBudgetMiddleware)
        self.client = self.stack.enter_context(
            TestClient(app, client=("127.0.0.1", 10001))
        )
        self.other = self.stack.enter_context(
            TestClient(app, client=("127.0.0.1", 10002))
        )

    def login(self, client=None, username="owner", password="OwnerPassword1!"):
        client = client or self.client
        response = client.post(
            "/api/v1/auth/login", json={"username": username, "password": password}
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response

    def test_all_dataset_import_methods_require_an_operator_session(self):
        api = "/api/v1/datasets"
        chunk = f"{api}/uploads/{'a' * 32}"
        for method, path, body in (
            ("GET", f"{api}/local-folders", {}),
            ("POST", f"{api}/from-path", {"json": {"path": str(self.root)}}),
            ("POST", f"{api}/upload-folder", {}),
            ("POST", f"{api}/upload-zip", {}),
            ("POST", f"{api}/uploads", {"json": {"file_count": 1, "total_bytes": 3}}),
            ("PUT", f"{chunk}/files/0?path=lens.h.bmp&size=3&offset=0", {"content": b"abc"}),
            ("POST", f"{chunk}/finish", {}),
            ("DELETE", chunk, {}),
        ):
            with self.subTest(method=method, path=path):
                self.assertEqual(self.other.request(method, path, **body).status_code, 403)

    def test_capabilities_reports_the_local_camera_mode(self):
        response = self.client.get("/api/v1/system/capabilities")
        self.assertEqual(response.status_code, 200, response.text)
        camera = next(item for item in response.json() if item["id"] == "camera")
        self.assertEqual(camera["mode"], "local-pylon")

    def test_network_import_browses_only_approved_roots_and_reads_without_copy(self):
        self.login(username="operator", password="OperatorPassword1!")
        allowed = (self.root / "approved").resolve()
        source = allowed / "lot"
        source.mkdir(parents=True)
        (source / "lens.h.bmp").touch()
        folders = "/api/v1/datasets/local-folders"
        import_path = "/api/v1/datasets/from-path"
        with (
            patch.object(settings, "app_host", "0.0.0.0"),
            patch.object(settings, "allow_arbitrary_local_paths", True),
            patch.object(settings, "dataset_import_roots", []),
        ):
            self.assertEqual(self.client.get(folders).status_code, 403)
            with patch.object(settings, "dataset_import_roots", [str(allowed)]):
                listing = self.client.get(folders).json()
                self.assertEqual([entry["path"] for entry in listing["folders"]], [str(allowed)])
                self.assertEqual(self.client.get(folders, params={"path": str(allowed)}).json()["parent"], "")
                self.assertEqual(self.client.get(folders, params={"path": str(self.root)}).status_code, 403)
                self.assertEqual(self.client.post(import_path, json={"path": str(self.root)}).status_code, 403)
                loaded = self.client.post(f"{import_path}?include_samples=false", json={"path": str(source)})
                self.assertEqual(loaded.status_code, 200, loaded.text)
                self.assertEqual(loaded.json()["sample_count"], 1)
                self.assertEqual(loaded.json()["samples"], [])
                persisted = self.client.get(f"/api/v1/datasets/{loaded.json()['id']}/samples").json()
                self.assertEqual(len(persisted["items"]), 1)
                self.assertFalse((self.root / "uploads").exists())
            with patch.object(settings, "app_host", "127.0.0.1"):
                self.assertEqual(self.client.get(folders, headers={"Forwarded": "for=192.0.2.1"}).status_code, 403)

    def test_two_clients_never_inherit_privileges_and_cookie_is_http_only(self):
        self.assertFalse(self.other.get("/api/v1/auth/current").json()["logged_in"])
        login = self.login()
        self.assertIn("HttpOnly", login.headers["set-cookie"])
        self.assertNotIn("token", login.json())
        self.assertEqual(
            self.client.get("/api/v1/auth/current").json()["role"], "Administrator"
        )
        self.assertFalse(self.other.get("/api/v1/auth/current").json()["logged_in"])
        creation = self.other.post(
            "/api/v1/auth/users",
            json={
                "username": "new-operator",
                "password": "NewOperator1!",
                "role": "Operator",
            },
        )
        self.assertEqual(creation.status_code, 403)
        self.assertFalse(user_store.user_exists("new-operator"))

    def test_operator_cannot_create_users_and_logout_is_per_client(self):
        self.login()
        self.login(self.other, "operator", "OperatorPassword1!")
        body = {
            "username": "new-user",
            "password": "NewUserPassword1!",
            "role": "Operator",
        }
        self.assertEqual(
            self.other.post("/api/v1/auth/users", json=body).status_code, 403
        )
        self.assertEqual(
            self.client.post("/api/v1/auth/users", json=body).status_code, 201
        )
        token = self.client.cookies.get(auth_sessions.COOKIE_NAME)
        self.assertEqual(self.client.post("/api/v1/auth/logout").status_code, 200)
        self.assertFalse(auth_sessions.session_user(token).logged_in)
        self.assertFalse(self.client.get("/api/v1/auth/current").json()["logged_in"])
        self.assertEqual(
            self.other.get("/api/v1/auth/current").json()["role"], "Operator"
        )

    def test_idle_activity_is_private_and_polling_cannot_renew(self):
        from app.services import system_state

        with patch.object(system_state, "SYSTEM_SETTINGS", system_state.SYSTEM_SETTINGS.model_copy(update={"autologoff_minutes": 1})):
            with patch.object(auth_sessions.time, "time", return_value=1000):
                self.login()
                self.login(self.other)
                ticket = self.client.post("/api/v1/auth/desktop-exit-ticket").json()["ticket"]
            with patch.object(auth_sessions.time, "time", return_value=1045):
                for _ in range(3):
                    status = self.client.get("/api/v1/auth/activity").json()
                    self.assertEqual(status["remaining_seconds"], 15)
                self.assertEqual(self.other.post("/api/v1/auth/activity").json()["remaining_seconds"], 60)
            with patch.object(auth_sessions.time, "time", return_value=1061):
                self.assertFalse(self.client.get("/api/v1/auth/current").json()["logged_in"])
                self.assertEqual(self.client.post("/api/v1/auth/activity").status_code, 403)
                self.assertFalse(auth_sessions.consume_exit_ticket(ticket).logged_in)
                self.assertTrue(self.other.get("/api/v1/auth/current").json()["logged_in"])

    def test_expiry_revocation_and_no_plaintext_tokens_in_database(self):
        self.login()
        token = self.client.cookies.get(auth_sessions.COOKIE_NAME)
        with user_store._connect() as connection:
            stored = connection.execute(
                "SELECT token_hash FROM auth_sessions"
            ).fetchone()[0]
        self.assertNotEqual(token, stored)
        self.assertEqual(stored, auth_sessions.token_hash(token))
        with patch.object(auth_sessions.time, "time", return_value=10**12):
            self.assertFalse(
                self.client.get("/api/v1/auth/current").json()["logged_in"]
            )
        with user_store._connect() as connection:
            connection.execute("UPDATE users SET active=0 WHERE username='owner'")
        self.assertFalse(self.client.get("/api/v1/auth/current").json()["logged_in"])

    def test_relogin_rotates_token_and_desktop_start_invalidates_old_sessions(self):
        self.login()
        previous = self.client.cookies.get(auth_sessions.COOKIE_NAME)
        self.login()
        current = self.client.cookies.get(auth_sessions.COOKIE_NAME)
        self.assertNotEqual(previous, current)
        self.assertFalse(auth_sessions.session_user(previous).logged_in)
        self.assertTrue(auth_sessions.session_user(current).logged_in)
        user_store.initialize_users(invalidate_sessions=True)
        self.assertFalse(auth_sessions.session_user(current).logged_in)
        self.assertIsNotNone(user_store.authenticate("owner", "OwnerPassword1!"))

    def test_exit_ticket_is_admin_only_one_use_and_not_a_browser_session(self):
        self.assertEqual(
            self.client.post("/api/v1/auth/desktop-exit-ticket").status_code, 403
        )
        self.login(self.other, "operator", "OperatorPassword1!")
        self.assertEqual(
            self.other.post("/api/v1/auth/desktop-exit-ticket").status_code, 403
        )
        self.login()
        ticket = self.client.post("/api/v1/auth/desktop-exit-ticket").json()["ticket"]
        self.assertFalse(auth_sessions.session_user(ticket).logged_in)
        headers = {"authorization": f"Bearer {ticket}"}
        first = self.other.post("/api/v1/auth/desktop-exit/validate", headers=headers)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json()["role"], "Administrator")
        self.assertEqual(
            self.other.post(
                "/api/v1/auth/desktop-exit/validate", headers=headers
            ).status_code,
            403,
        )
        # A normal login token cannot substitute for the one-use exit ticket.
        browser_token = self.client.cookies.get(auth_sessions.COOKIE_NAME)
        self.assertFalse(auth_sessions.consume_exit_ticket(browser_token).logged_in)
        self.assertTrue(auth_sessions.session_user(browser_token).logged_in)

    def test_exit_ticket_expires_and_is_revoked_on_logout(self):
        self.login()
        ticket = self.client.post("/api/v1/auth/desktop-exit-ticket").json()["ticket"]
        with patch.object(auth_sessions.time, "time", return_value=10**12):
            self.assertFalse(auth_sessions.consume_exit_ticket(ticket).logged_in)
        ticket = self.client.post("/api/v1/auth/desktop-exit-ticket").json()["ticket"]
        self.client.post("/api/v1/auth/logout")
        self.assertFalse(auth_sessions.consume_exit_ticket(ticket).logged_in)

    def test_cancel_and_upload_require_login_but_dashboard_remains_readable(self):
        from app.api.endpoints import inspection
        from app.services import jobs

        record = JobState(
            id="audit-job",
            dataset_id="audit",
            status="running",
            total=1,
            completed=0,
            started_at=datetime.now(timezone.utc),
        )
        registry = {record.id: record}
        with (
            patch.object(inspection, "JOBS", registry),
            patch.object(jobs, "JOBS", registry),
        ):
            self.assertEqual(
                self.other.post("/api/v1/jobs/audit-job/cancel").status_code, 403
            )
            self.assertEqual(record.status, "running")
            self.login(self.other, "operator", "OperatorPassword1!")
            self.assertEqual(
                self.other.post("/api/v1/jobs/audit-job/cancel").status_code, 200
            )
        self.assertEqual(self.client.get("/api/v1/inspection/live").status_code, 200)
        self.assertEqual(
            self.client.post(
                "/api/v1/datasets/uploads", json={"file_count": 1, "total_bytes": 3}
            ).status_code,
            403,
        )

    def test_cross_origin_login_is_rejected(self):
        response = self.client.post(
            "/api/v1/auth/login",
            json={"username": "owner", "password": "OwnerPassword1!"},
            headers={"origin": "https://untrusted.example"},
        )
        self.assertEqual(response.status_code, 403)
        self.assertNotIn(auth_sessions.COOKIE_NAME, self.client.cookies)

    def test_login_rate_limit_is_bounded_and_returns_retry_after(self):
        with patch.object(settings, "login_attempts_per_minute", 2):
            request = {"username": "owner", "password": "incorrect"}
            self.assertEqual(
                self.client.post("/api/v1/auth/login", json=request).status_code, 401
            )
            self.assertEqual(
                self.client.post("/api/v1/auth/login", json=request).status_code, 401
            )
            rejected = self.client.post("/api/v1/auth/login", json=request)
            self.assertEqual(rejected.status_code, 429)
            self.assertEqual(rejected.headers.get("retry-after"), "60")

    def test_archive_names_cannot_escape_destination_and_ids_are_portable(self):
        from app.api.endpoints import history
        from app.services.catalog import manifest_path

        model = DatasetManifest(
            id="safe",
            name="../../outside\\CON:unsafe",
            source_type="upload",
            source_path=str(self.root),
            created_at=datetime.now(timezone.utc),
            sample_count=0,
            image_count=0,
            categories={},
            channels={},
            samples=[],
        )
        self.login()
        with patch.object(history, "_manifest", return_value=model):
            response = self.client.get("/api/v1/actions/archive/safe")
            self.assertEqual(response.status_code, 200, response.text)
        archives = list((self.root / "archives").glob("*.zip"))
        self.assertEqual(len(archives), 1)
        # Resolve both sides: Windows may expand a temporary directory's 8.3
        # alias (RUNNER~1) to its long name (runneradmin). Resolving only the
        # archive makes a safe destination appear lexically unrelated.
        self.assertTrue(
            archives[0].resolve().is_relative_to((self.root / "archives").resolve())
        )
        for invalid in ("../outside", "..\\outside", "C:\\outside", "/absolute", ""):
            with self.assertRaises(ValueError):
                result_path(invalid)
            with self.assertRaises(ValueError):
                manifest_path(invalid)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        temporary = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.root = Path(temporary)
        self.stack.enter_context(patch.object(settings, "storage_root", temporary))

    def test_interrupted_last_row_is_quarantined_before_recovery_and_append(self):
        path = result_path("interrupted")
        rejected = b'{"sample_id":"partial\xf0\x9f'
        path.write_bytes(b'{"sample_id":"complete"}\n' + rejected)
        with self.assertLogs("app.persistence.results", level="WARNING"):
            self.assertEqual(read_results("interrupted"), [{"sample_id": "complete"}])
        backups = list(path.parent.glob(".interrupted.jsonl.interrupted-*.bin"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), rejected)
        self.assertEqual(read_results("interrupted"), [{"sample_id": "complete"}])
        result = SampleInspection(
            dataset_id="interrupted",
            sample_id="next",
            position=1,
            wt_index=1,
            category="test",
            status="OK",
            channels=[],
            defects=[],
            created_at=datetime.now(timezone.utc),
        )
        append_result(path, result)
        self.assertEqual(read_results("interrupted")[-1]["sample_id"], "next")

    def test_valid_unterminated_document_gets_delimiter_not_quarantined(self):
        path = result_path("unterminated")
        path.write_bytes(b'{"sample_id":"complete"}')
        self.assertEqual(read_results("unterminated"), [{"sample_id": "complete"}])
        self.assertTrue(path.read_bytes().endswith(b"\n"))
        self.assertEqual(list(path.parent.glob("*.bin")), [])

    def test_complete_line_corruption_is_not_silently_discarded(self):
        path = result_path("corrupt")
        original = b'{"sample_id":"complete"}\ninvalid\n'
        path.write_bytes(original)
        with self.assertRaises(json.JSONDecodeError):
            read_results("corrupt")
        self.assertEqual(path.read_bytes(), original)

    def test_quarantine_failure_does_not_truncate_original(self):
        path = result_path("interrupted")
        original = b'{"sample_id":"complete"}\n{"sample_id":'
        path.write_bytes(original)
        with patch(
            "app.persistence.results.tempfile.mkstemp", side_effect=OSError("disk full")
        ):
            with self.assertRaises(OSError):
                read_results("interrupted")
        self.assertEqual(path.read_bytes(), original)

    def test_statistics_failed_save_rolls_back_deduplication_and_counts(self):
        from app.services import statistics_service as statistics

        self.stack.enter_context(patch.object(statistics, "_loaded_root", None))
        self.stack.enter_context(patch.object(statistics, "_statistics", {}))
        self.stack.enter_context(patch.object(statistics, "_seen_ids", set()))
        result = SampleInspection(
            dataset_id="stats",
            sample_id="one",
            position=1,
            wt_index=1,
            category="test",
            status="OK",
            channels=[],
            defects=[],
            created_at=datetime.now(timezone.utc),
        )
        with patch.object(statistics, "_save", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                statistics.record(result)
        self.assertEqual(statistics.snapshot()["total"], 0)
        self.assertEqual(statistics._seen_ids, set())
        statistics.record(result)
        statistics.record(result)
        self.assertEqual(statistics.snapshot()["total"], 1)
        self.assertEqual(
            json.loads((self.root / "statistics_runtime.json").read_text())["total"], 1
        )

    def test_low_disk_upload_is_rejected_without_removing_existing_data(self):
        import io
        from collections import namedtuple

        from fastapi import HTTPException

        from app.services.dataset_uploads import import_folder

        sentinel = self.root / "existing-source.bmp"
        sentinel.write_bytes(b"preserve")
        usage = namedtuple("Usage", "total used free")
        stage = self.root / "private-new-stage"
        with patch(
            "app.core.storage_budget.shutil.disk_usage", return_value=usage(100, 99, 1)
        ):
            with self.assertRaises(HTTPException) as rejected:
                import_folder(
                    [(io.BytesIO(b"new"), "new.h.bmp")],
                    stage,
                    lambda value: value,
                    "test",
                    "inspection",
                )
        self.assertEqual(rejected.exception.status_code, 507)
        self.assertFalse(stage.exists())
        self.assertEqual(sentinel.read_bytes(), b"preserve")


class RequestBudgetTests(unittest.IsolatedAsyncioTestCase):
    async def test_unauthenticated_upload_is_rejected_before_body_is_read(self):
        async def receive():
            raise AssertionError("anonymous upload must not be parsed/spooled")

        async def app(scope, receive, send):
            raise AssertionError("anonymous upload must not reach the endpoint")

        sent = []

        async def send(message):
            sent.append(message)

        middleware = RequestBudgetMiddleware(app)
        await middleware(
            {
                "type": "http",
                "method": "POST",
                "path": "/api/v1/datasets/upload-folder",
                "headers": [],
            },
            receive,
            send,
        )
        self.assertEqual(sent[0]["status"], 403)
        self.assertEqual(middleware.active, 0)

    async def test_websocket_admission_is_bounded_and_released(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def app(scope, receive, send):
            entered.set()
            await release.wait()

        async def receive():
            return {"type": "websocket.connect"}

        sent = []

        async def send(message):
            sent.append(message)

        middleware = RequestBudgetMiddleware(app)
        with patch.object(settings, "max_websocket_connections", 1):
            task = asyncio.create_task(middleware({"type": "websocket"}, receive, send))
            await entered.wait()
            try:
                await middleware({"type": "websocket"}, receive, send)
                self.assertEqual(
                    sent,
                    [
                        {
                            "type": "websocket.close",
                            "code": 1013,
                            "reason": "Station viewer capacity reached",
                        }
                    ],
                )
            finally:
                release.set()
                await task
        self.assertEqual(middleware.viewers, 0)

    async def test_frame_limit_is_checked_before_parsing_or_inspection(self):
        calls = []

        async def app(scope, receive, send):
            calls.append(scope)

        middleware = RequestBudgetMiddleware(app)
        messages = []

        async def send(message):
            messages.append(message)

        async def receive():
            raise AssertionError("oversized body must not be read")

        with patch.object(settings, "max_frame_mb", 1):
            await middleware(
                {
                    "type": "http",
                    "path": "/api/v1/inspect/frame",
                    "headers": [(b"content-length", b"2097152")],
                },
                receive,
                send,
            )
        self.assertEqual(messages[0]["status"], 413)
        self.assertEqual(calls, [])
        self.assertEqual(middleware.active, 0)

    async def test_admission_cap_rejects_before_another_app_invocation(self):
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []

        async def app(scope, receive, send):
            calls.append(scope)
            entered.set()
            await release.wait()

        middleware = RequestBudgetMiddleware(app)
        scope = {"type": "http", "path": "/test", "headers": []}

        async def receive():
            return {"type": "http.request", "body": b""}

        sent = []

        async def send(message):
            sent.append(message)

        with patch.object(settings, "max_http_requests", 1):
            first = asyncio.create_task(middleware(scope, receive, send))
            await entered.wait()
            try:
                await middleware(scope, receive, send)
                self.assertEqual(sent[0]["status"], 503)
                self.assertEqual(len(calls), 1)
            finally:
                release.set()
                await first
        self.assertEqual(middleware.active, 0)

    async def test_declared_and_streamed_bodies_are_bounded(self):
        app = FastAPI()

        @app.post("/body")
        async def body(request: Request):
            return {"bytes": len(await request.body())}

        app.add_middleware(RequestBudgetMiddleware)
        with TestClient(app) as client:
            self.assertEqual(client.post("/body", content=b"small").status_code, 200)
            self.assertEqual(
                client.post(
                    "/body",
                    content=b"",
                    headers={"Content-Length": str(3 * 1024 * 1024)},
                ).status_code,
                413,
            )
            self.assertEqual(
                client.post(
                    "/body", content=(b"x" * (1024 * 1024) for _ in range(3))
                ).status_code,
                413,
            )
