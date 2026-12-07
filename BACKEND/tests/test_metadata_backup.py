"""Private metadata backup, coherent SQLite copying and non-destructive validation."""

import hashlib
import io
import json
import sqlite3
import stat
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException, Response, UploadFile

from app.core.request_budget import RequestBudgetMiddleware
from app.models.auth import UserSession
from app.models.system import SystemSettings
from app.persistence.migrations import migrate_accounts
from app.services import auth_sessions
from app.services import metadata_backup as backups
from app.services import system_state as state


class MetadataBackupTests(unittest.TestCase):
    def setUp(self):
        self.directory = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.directory).resolve()
        self.data = self.root / "storage"
        self.output = self.root / "output"
        self.config = self.root / "config"
        for folder in (self.data, self.output, self.config):
            folder.mkdir()
        self.enterContext(
            patch.object(
                backups,
                "settings",
                SimpleNamespace(
                    storage_root=str(self.data), _resolve_path=lambda value: Path(value)
                ),
            )
        )
        self.enterContext(patch.object(backups, "ensure_storage_space"))
        self.enterContext(
            patch.object(
                backups, "config_file", side_effect=lambda name: self.config / name
            )
        )
        self.enterContext(
            patch.object(backups, "data_directory", return_value=self.root)
        )
        self.enterContext(
            patch.object(
                state,
                "SYSTEM_SETTINGS",
                SystemSettings(output_directory=str(self.output)),
            )
        )
        self.database_path = self.data / "application.sqlite3"
        self.enterContext(
            patch.object(backups.user_store, "DB_PATH", self.database_path)
        )
        self.database = self.enterContext(closing(sqlite3.connect(self.database_path)))
        self.database.row_factory = sqlite3.Row
        self.database.execute("PRAGMA journal_mode=WAL")
        migrate_accounts(self.database)
        auth_sessions.initialize_sessions(self.database)
        self.database.execute(
            "INSERT INTO users VALUES ('admin','private-password-hash','Administrator',1,'2026-12-04')"
        )
        self.database.execute(
            "INSERT INTO auth_sessions (token_hash,username,created_at,expires_at,purpose,parent_hash,last_activity_at) VALUES ('PRIVATE_SESSION_TOKEN','admin',0,9999999999,'browser',NULL,0)"
        )
        self.database.commit()
        (self.data / "system_settings.json").write_text(
            '{"installation_name":"test"}', encoding="utf-8"
        )
        (self.config / "tray-layout.json").write_text(
            '{"images_per_tray":16}', encoding="utf-8"
        )
        for folder in (self.data / "results", self.data / "catalogs"):
            folder.mkdir()
        (self.data / "catalogs" / "dataset-1.json").write_text(
            '{"id":"dataset-1","samples":[]}', encoding="utf-8"
        )
        (self.data / "results" / "dataset-1.jsonl").write_text(
            '{"dataset_id":"dataset-1","status":"OK"}\n', encoding="utf-8"
        )

    def backup(self):
        return backups.create_backup()

    def rewrite(
        self, package: Path, changes=None, additional=None, *, recalculate=False
    ):
        with zipfile.ZipFile(package) as original:
            entries = {
                entry.filename: original.read(entry) for entry in original.infolist()
            }
        entries.update(changes or {})
        entries.update(additional or {})
        if recalculate:
            manifest = json.loads(entries["manifest.json"])
            manifest["files"] = [
                {
                    "path": name,
                    "bytes": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
                for name, data in entries.items()
                if name != "manifest.json"
            ]
            entries["manifest.json"] = json.dumps(manifest).encode()
        memory = io.BytesIO()
        with zipfile.ZipFile(memory, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, data in entries.items():
                archive.writestr(name, data)
        memory.seek(0)
        return memory

    def test_backup_reopens_wal_accounts_but_never_exports_or_deletes_live_sessions(
        self,
    ):
        package = self.backup()
        self.assertEqual(package.parent, self.output / "Backups")
        with zipfile.ZipFile(package) as archive:
            data = archive.read("data/application.sqlite3")
            self.assertNotIn(b"PRIVATE_SESSION_TOKEN", data)
            with closing(sqlite3.connect(":memory:")) as database:
                database.deserialize(data)
                self.assertEqual(
                    database.execute("PRAGMA integrity_check").fetchone(), ("ok",)
                )
                self.assertEqual(
                    database.execute(
                        "SELECT password_hash FROM users WHERE username='admin'"
                    ).fetchone(),
                    ("private-password-hash",),
                )
                self.assertEqual(
                    database.execute("SELECT COUNT(*) FROM auth_sessions").fetchone(),
                    (0,),
                )
        self.assertEqual(
            self.database.execute("SELECT COUNT(*) FROM auth_sessions").fetchone()[0], 1
        )
        with package.open("rb") as source:
            preview = backups.validate_backup(source)
        self.assertTrue(preview.valid)
        self.assertTrue(preview.contains_accounts)
        self.assertTrue(preview.contains_history)
        self.assertFalse(preview.restorable)

    def test_only_explicit_metadata_is_copied_and_backups_never_overwrite(self):
        for name in (
            "license.dat",
            "config.json",
            ".env",
            "session.json",
            "recording_queue.sqlite3",
            "frame.png",
            "backend.log",
        ):
            (self.data / name).write_bytes(b"PRIVATE_EXCLUDED_DATA")
        (self.config / "ml-inspection.json").write_text(
            '{"model_path":"/private/model.pt"}', encoding="utf-8"
        )
        first = self.backup()
        original = first.read_bytes()
        second = self.backup()
        self.assertNotEqual(first, second)
        self.assertEqual(first.read_bytes(), original)
        with zipfile.ZipFile(first) as archive:
            self.assertIn("config/ml-inspection.json", archive.namelist())
            self.assertFalse(
                any(
                    "license" in name or "session" in name or "recording_queue" in name
                    for name in archive.namelist()
                )
            )
            self.assertNotIn(
                b"PRIVATE_EXCLUDED_DATA",
                b"".join(archive.read(name) for name in archive.namelist()),
            )

    def test_validation_never_extracts_or_modifies_live_files(self):
        package = self.backup()
        original = (self.data / "system_settings.json").read_bytes()
        before = set(self.root.rglob("*"))
        with package.open("rb") as source:
            backups.validate_backup(source)
        self.assertEqual(set(self.root.rglob("*")), before)
        self.assertEqual((self.data / "system_settings.json").read_bytes(), original)

    def test_tampered_checksum_and_missing_manifest_entries_are_rejected(self):
        package = self.backup()
        for altered in [
            self.rewrite(package, {"data/system_settings.json": b'{"changed":true}'}),
            self.rewrite(package, additional={"data/hardware.json": b"{}"}),
        ]:
            with self.assertRaises(backups.BackupError):
                backups.validate_backup(altered)

    def test_traversal_absolute_windows_and_unknown_paths_are_rejected(self):
        package = self.backup()
        for name in (
            "../outside.json",
            "/tmp/outside.json",
            "C:/outside.json",
            "data\\outside.json",
            "data/../config.json",
            "data/license.dat",
            "data/uploads/frame.bmp",
        ):
            with self.subTest(name=name):
                altered = self.rewrite(
                    package, additional={name: b"{}"}, recalculate=True
                )
                with self.assertRaises(backups.BackupError):
                    backups.validate_backup(altered)

    def test_symlink_zip_entry_and_duplicate_case_paths_are_rejected(self):
        package = self.backup()
        with zipfile.ZipFile(package) as original:
            payloads = {
                entry.filename: original.read(entry) for entry in original.infolist()
            }
        for duplicate in (False, True):
            memory = io.BytesIO()
            with zipfile.ZipFile(memory, "w") as archive:
                for name, data in payloads.items():
                    archive.writestr(name, data)
                entry = zipfile.ZipInfo(
                    "DATA/system_settings.json" if duplicate else "data/hardware.json"
                )
                if not duplicate:
                    entry.create_system = 3
                    entry.external_attr = (stat.S_IFLNK | 0o777) << 16
                archive.writestr(entry, "../../private")
            memory.seek(0)
            with self.assertRaises(backups.BackupError):
                backups.validate_backup(memory)

    def test_invalid_sqlite_with_recomputed_checksum_is_rejected(self):
        package = self.backup()
        altered = self.rewrite(
            package, {"data/application.sqlite3": b"not sqlite"}, recalculate=True
        )
        with self.assertRaises(backups.BackupError):
            backups.validate_backup(altered)

    def test_package_containing_sessions_is_rejected_even_with_valid_checksum(self):
        package = self.backup()
        self.database.execute("PRAGMA wal_checkpoint(FULL)")
        altered = self.rewrite(
            package,
            {"data/application.sqlite3": self.database.serialize()},
            recalculate=True,
        )
        with self.assertRaises(backups.BackupError):
            backups.validate_backup(altered)

    def test_size_limit_is_enforced_before_zip_read(self):
        memory = io.BytesIO(b"not a ZIP")
        with patch.object(backups, "MAX_ARCHIVE_BYTES", 2):
            with self.assertRaisesRegex(backups.BackupError, "128 MiB"):
                backups.validate_backup(memory)

    def test_changed_inventory_aborts_before_publishing(self):
        original = backups._inventory
        calls = 0

        def inventory():
            nonlocal calls
            calls += 1
            if calls == 2:
                (self.data / "system_settings.json").write_text(
                    '{"changed":true}', encoding="utf-8"
                )
            return original()

        with patch.object(backups, "_inventory", side_effect=inventory):
            with self.assertRaisesRegex(backups.BackupError, "changed during backup"):
                self.backup()
        self.assertEqual(list((self.output / "Backups").glob("*.zip")), [])
        self.assertEqual(list((self.output / "Backups").glob(".backup-*")), [])

    def test_symlinked_source_cannot_leak_private_files(self):
        secret = self.root / "private.json"
        secret.write_text('{"PRIVATE":"secret"}', encoding="utf-8")
        target = self.data / "hardware.json"
        try:
            target.symlink_to(secret)
        except OSError:
            self.skipTest("File symlinks are unavailable")
        with self.assertRaises(backups.BackupError):
            self.backup()
        self.assertFalse((self.output / "Backups").exists())


class MetadataBackupEndpointTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from app.api.endpoints import maintenance

        self.endpoints = maintenance
        self.token = state.REQUEST_SESSION.set(
            UserSession(username="admin", role="Administrator", logged_in=True)
        )
        self.addCleanup(state.REQUEST_SESSION.reset, self.token)
        self.enterContext(patch.object(state, "MODE", "SETUP"))
        self.enterContext(patch.object(maintenance, "_require_idle_inspection"))
        self.enterContext(
            patch.object(maintenance, "active_upload_operations", return_value=0)
        )
        self.enterContext(
            patch.object(maintenance, "active_data_operations", return_value=0)
        )
        self.recording = self.enterContext(
            patch.object(
                maintenance,
                "recording_diagnostic",
                return_value=SimpleNamespace(
                    active=False,
                    scheduled=False,
                    pending_lenses=0,
                    failed_lenses=0,
                    queue_available=True,
                ),
            )
        )

    async def test_operator_cannot_create_or_validate_private_backup(self):
        token = state.REQUEST_SESSION.set(
            UserSession(username="operator", role="Operator", logged_in=True)
        )
        try:
            with self.assertRaises(HTTPException) as raised:
                await self.endpoints.create_metadata_backup()
            self.assertEqual(raised.exception.status_code, 403)
            file = UploadFile(io.BytesIO(b""))
            try:
                with self.assertRaises(HTTPException) as raised:
                    await self.endpoints.validate_metadata_backup(file, Response())
                self.assertEqual(raised.exception.status_code, 403)
            finally:
                await file.close()
        finally:
            state.REQUEST_SESSION.reset(token)

    async def test_upload_recording_and_archive_guards_block_backup(self):
        for attribute in ("active_upload_operations", "active_data_operations"):
            with patch.object(self.endpoints, attribute, return_value=1):
                with self.assertRaises(HTTPException) as raised:
                    await self.endpoints.create_metadata_backup()
            self.assertEqual(raised.exception.status_code, 409)
        self.recording.return_value.pending_lenses = 1
        with self.assertRaises(HTTPException) as raised:
            await self.endpoints.create_metadata_backup()
        self.assertEqual(raised.exception.status_code, 409)

    async def test_auto_mode_cannot_create_backup_and_validation_error_is_safe(self):
        with patch.object(state, "MODE", "AUTO"):
            with self.assertRaises(HTTPException) as raised:
                await self.endpoints.create_metadata_backup()
        self.assertEqual(raised.exception.status_code, 409)
        file = UploadFile(io.BytesIO(b"not zip"))
        with patch.object(
            self.endpoints,
            "run_data_io",
            new_callable=AsyncMock,
            side_effect=backups.BackupError("Backup format is invalid"),
        ):
            with self.assertRaises(HTTPException) as raised:
                await self.endpoints.validate_metadata_backup(file, Response())
        self.assertEqual(raised.exception.status_code, 422)
        self.assertTrue(file.file.closed)


class MetadataBackupRequestBudgetTests(unittest.IsolatedAsyncioTestCase):
    async def run_request(
        self,
        *,
        path="/api/v1/maintenance/backup/validate",
        role="Administrator",
        length=3 * 1024 * 1024,
    ):
        from app.core import request_budget

        calls = []
        messages = []

        async def receive():
            calls.append("read")
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            messages.append(message)

        async def app(scope, guarded_receive, guarded_send):
            calls.append("endpoint")
            await guarded_receive()
            await guarded_send(
                {"type": "http.response.start", "status": 200, "headers": []}
            )
            await guarded_send({"type": "http.response.body", "body": b"ok"})

        async def worker(_lane, callback, *args):
            return callback(*args)

        middleware = RequestBudgetMiddleware(app)
        with (
            patch.object(request_budget, "run_worker", side_effect=worker),
            patch.object(
                request_budget,
                "session_user",
                return_value=UserSession(username="test", role=role, logged_in=True),
            ),
            patch.object(request_budget, "ensure_storage_space") as disk,
        ):
            await middleware(
                {
                    "type": "http",
                    "method": "POST",
                    "path": path,
                    "headers": [(b"content-length", str(length).encode())],
                },
                receive,
                send,
            )
        self.assertEqual((middleware.active, middleware.large_imports), (0, 0))
        return messages[0]["status"], calls, disk.call_count

    async def test_admin_backup_uses_bounded_import_budget_and_disk_guards(self):
        status, calls, disk_checks = await self.run_request()
        self.assertEqual(status, 200)
        self.assertEqual(calls, ["endpoint", "read"])
        self.assertEqual(disk_checks, 2)

    async def test_operator_is_rejected_before_multipart_spooling(self):
        status, calls, _ = await self.run_request(role="Operator")
        self.assertEqual(status, 403)
        self.assertEqual(calls, [])

    async def test_backup_cap_and_other_configuration_budgets_remain_enforced(self):
        for params in [
            {"length": 129 * 1024 * 1024},
            {"path": "/api/v1/system/settings"},
        ]:
            status, calls, _ = await self.run_request(**params)
            self.assertEqual(status, 413)
            self.assertEqual(calls, [])
