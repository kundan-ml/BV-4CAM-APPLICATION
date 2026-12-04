"""Read-side history indexing, safety, pagination and reporting with local fixtures."""

from __future__ import annotations

import csv
import io
import json
import shutil
import tempfile
import unittest
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import settings
from app.models.auth import UserSession
from app.models.inspection_history import HistoryFilters
from app.services import inspection_history as history

BASE_TIME = datetime(2026, 12, 4, 8, tzinfo=timezone.utc)


def record(
    dataset="dataset-a",
    sample="sample-1",
    status="OK",
    defects=None,
    index=0,
    **overrides,
):
    defects = defects or []
    data = {
        "dataset_id": dataset,
        "sample_id": sample,
        "wt_index": 1,
        "position": index + 1,
        "category": "fixture",
        "status": status,
        "channels": [
            {
                "channel": "h",
                "image_path": "/private/frame.tif",
                "status": status,
                "defects": [{"name": name, "confidence": 0.9} for name in defects],
                "engine": "ordered-pipeline-v1",
                "elapsed_ms": 10.5,
                "measurements": {"pipeline_executed": "classification,rule-based"},
            }
        ],
        "defects": [{"name": name, "confidence": 0.9} for name in defects],
        "created_at": (BASE_TIME + timedelta(minutes=index)).isoformat(),
    }
    data.update(overrides)
    return data


class HistoryIndexTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="inspection-history-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.results = self.root / "results"
        self.results.mkdir()

    def append(self, value):
        path = self.results / f"{value['dataset_id']}.jsonl"
        with path.open("ab") as stream:
            stream.write(json.dumps(value).encode("utf-8") + b"\n")
        return path

    def seed(self):
        self.append(record(sample="good"))
        self.append(
            record(
                sample="reject",
                status="NOK",
                defects=["Bubble", "Bubble", "Scratch"],
                index=1,
            )
        )
        self.append(
            record(
                dataset="dataset-b",
                sample="warning",
                status="WARN",
                defects=["Surface imperfection"],
                index=2,
                wt_index=2,
            )
        )

    def test_pagination_and_summary_cover_all_matching_results_not_only_page(self):
        self.seed()
        page = history.search_history(self.root, HistoryFilters(), limit=1, offset=1)
        self.assertEqual([item.sample_id for item in page.items], ["reject"])
        self.assertEqual(page.total, 3)
        self.assertEqual(
            (page.summary.ok, page.summary.nok, page.summary.warn), (1, 1, 1)
        )
        self.assertEqual(
            page.summary.defect_counts,
            {"Bubble": 2, "Scratch": 1, "Surface imperfection": 1},
        )
        self.assertEqual(page.items[0].defect_names, ["Bubble", "Scratch"])
        self.assertEqual(page.items[0].elapsed_ms, 10.5)
        self.assertIn("classification", page.items[0].engines)
        self.assertNotIn("/private", page.model_dump_json())

    def test_all_filters_and_case_insensitive_substrings(self):
        self.seed()
        filters = HistoryFilters(
            dataset_id="dataset-a",
            status="NOK",
            defect="BUB",
            engine="CLASSIF",
            wt_index=1,
            since=BASE_TIME + timedelta(seconds=30),
            until=BASE_TIME + timedelta(minutes=1, seconds=30),
        )
        page = history.search_history(self.root, filters)
        self.assertEqual([item.sample_id for item in page.items], ["reject"])
        self.assertEqual(page.summary.inspected, 1)
        self.assertEqual(
            history.search_history(self.root, HistoryFilters(defect="no match")).total,
            0,
        )

    def test_incremental_appends_do_not_reparse_unchanged_files(self):
        self.seed()
        history.search_history(self.root, HistoryFilters())
        normalize = history._normalized_row
        with patch.object(history, "_normalized_row", wraps=normalize) as parsed:
            history.search_history(self.root, HistoryFilters())
            parsed.assert_not_called()
            self.append(record(sample="new", index=3))
            page = history.search_history(self.root, HistoryFilters())
            self.assertEqual(page.total, 4)
            self.assertEqual(parsed.call_count, 1)

    def test_windows_large_file_identity_does_not_overflow_sqlite_integer(self):
        path = self.append(record())
        original_stat = Path.stat

        def large_identity(candidate, *args, **kwargs):
            value = original_stat(candidate, *args, **kwargs)
            if candidate == path:
                # Python 3.12+ can expose 128-bit Windows file identities.
                return SimpleNamespace(
                    st_mode=value.st_mode,
                    st_ino=2**100,
                    st_dev=value.st_dev,
                    st_size=value.st_size,
                    st_mtime_ns=value.st_mtime_ns,
                )
            return value

        with patch.object(Path, "stat", large_identity):
            page = history.search_history(self.root, HistoryFilters())
        self.assertEqual(page.total, 1)

    def test_partial_last_row_is_not_advanced_and_is_retried_after_completion(self):
        path = self.append(record())
        content = json.dumps(record(sample="next", index=1)).encode("utf-8")
        with path.open("ab") as stream:
            stream.write(content[:100])
        page = history.search_history(self.root, HistoryFilters())
        self.assertEqual(page.total, 1)
        self.assertEqual(page.summary.pending_rows, 1)
        self.assertEqual(page.summary.invalid_rows, 0)
        with path.open("ab") as stream:
            stream.write(content[100:] + b"\n")
        page = history.search_history(self.root, HistoryFilters())
        self.assertEqual(page.total, 2)
        self.assertEqual(page.summary.pending_rows, 0)

    def test_corrupt_incomplete_and_inconsistent_results_are_never_ok(self):
        path = self.append(record())
        with path.open("ab") as stream:
            stream.write(b'{"broken": true}\nnot json\n')
        self.append(record(sample="incomplete", channels=[]))
        bad = record(sample="inconsistent")
        bad["channels"][0]["status"] = "NOK"
        self.append(bad)
        before = path.read_bytes()
        page = history.search_history(self.root, HistoryFilters())
        self.assertEqual(page.total, 1)
        self.assertEqual(page.summary.ok, 1)
        self.assertEqual(page.summary.invalid_rows, 4)
        self.assertEqual(path.read_bytes(), before)
        with self.assertRaisesRegex(history.HistoryLimitError, "incomplete"):
            history.export_history(self.root, HistoryFilters())

    def test_truncation_replacement_and_deletion_remove_stale_cached_rows(self):
        self.seed()
        history.search_history(self.root, HistoryFilters())
        path = self.results / "dataset-a.jsonl"
        path.write_text("")
        self.assertEqual(history.search_history(self.root, HistoryFilters()).total, 1)
        self.append(record(sample="replacement"))
        self.assertEqual(history.search_history(self.root, HistoryFilters()).total, 2)
        path.unlink()
        self.assertEqual(history.search_history(self.root, HistoryFilters()).total, 1)
        shutil.rmtree(self.results)
        self.assertEqual(history.search_history(self.root, HistoryFilters()).total, 0)

    def test_same_size_overwrite_reindexes_instead_of_showing_stale_result(self):
        path = self.append(record(sample="first"))
        history.search_history(self.root, HistoryFilters())
        path.write_text(json.dumps(record(sample="other")) + "\n")
        self.assertEqual(
            history.search_history(self.root, HistoryFilters()).items[0].sample_id,
            "other",
        )

    def test_oversized_row_is_skipped_in_bounded_chunks_with_explicit_warning(self):
        self.append(record())
        with (self.results / "dataset-a.jsonl").open("ab") as stream:
            stream.write(b"x" * 200 + b"\n")
        with patch.object(history, "MAX_ROW_BYTES", 100):
            page = history.search_history(self.root, HistoryFilters())
        # Both the valid but now too-large fixture and the oversized garbage
        # are explicitly invalid under this test-only small bound.
        self.assertEqual(page.total, 0)
        self.assertEqual(page.summary.invalid_rows, 2)

    def test_csv_matches_filters_and_escapes_formula_cells(self):
        self.seed()
        self.append(
            record(
                sample="formula", status="NOK", defects=[' =HYPERLINK("bad")'], index=3
            )
        )
        content = history.export_history(self.root, HistoryFilters(status="NOK"))
        rows = list(csv.reader(io.StringIO(content.decode("utf-8-sig"))))
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[1][1], "formula")
        self.assertTrue(rows[1][6].startswith("'"))
        self.assertNotIn("/private", content.decode())

    def test_export_caps_are_explicit_errors_not_silent_truncation(self):
        self.seed()
        with patch.object(history, "MAX_EXPORT_ROWS", 1):
            with self.assertRaisesRegex(history.HistoryLimitError, "at most"):
                history.export_history(self.root, HistoryFilters())
        with patch.object(history, "MAX_EXPORT_BYTES", 10):
            with self.assertRaisesRegex(history.HistoryLimitError, "MiB"):
                history.export_history(self.root, HistoryFilters())

    def test_linked_result_file_is_not_followed_and_is_reported_unreadable(self):
        target = self.root / "external.jsonl"
        target.write_text(json.dumps(record()) + "\n")
        linked = self.results / "dataset-a.jsonl"
        try:
            linked.symlink_to(target)
        except OSError:
            self.skipTest("File symlink creation is not permitted")
        page = history.search_history(self.root, HistoryFilters())
        self.assertEqual(page.total, 0)
        self.assertEqual(page.summary.unreadable_files, 1)
        with self.assertRaises(history.HistoryLimitError):
            history.export_history(self.root, HistoryFilters())

    def test_filter_validation_rejects_paths_naive_dates_and_reversed_intervals(self):
        for value in (
            {"dataset_id": "../private"},
            {"since": "2026-12-04T08:00:00"},
            {"since": BASE_TIME + timedelta(hours=1), "until": BASE_TIME},
            {"defect": "bad\ntext"},
            {"wt_index": 0},
        ):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                HistoryFilters.model_validate(value)

    def test_http_auth_validation_and_csv_use_guarded_io(self):
        from app.api import routes
        from app.services import system_state as state

        self.seed()
        app = FastAPI()
        app.include_router(routes.router)
        with (
            patch.object(settings, "storage_root", str(self.root)),
            patch.object(
                state, "REQUEST_SESSION", ContextVar("history-test-user", default=None)
            ),
            patch.object(
                state,
                "SESSION",
                UserSession(username="operator", role="Operator", logged_in=True),
            ),
            patch(
                "app.services.auth_sessions.session_user",
                side_effect=lambda _token: state.SESSION,
            ),
            TestClient(app) as client,
        ):
            response = client.get(
                "/api/v1/inspection-history", params={"status": "NOK", "limit": 1}
            )
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["total"], 1)
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(
                client.get(
                    "/api/v1/inspection-history", params={"since": "2026-01-01"}
                ).status_code,
                422,
            )
            self.assertEqual(
                client.get(
                    "/api/v1/inspection-history", params={"dataset_id": "../private"}
                ).status_code,
                422,
            )
            exported = client.get(
                "/api/v1/inspection-history/export", params={"defect": "bubble"}
            )
            self.assertEqual(exported.status_code, 200, exported.text)
            self.assertEqual(
                len(
                    list(csv.reader(io.StringIO(exported.content.decode("utf-8-sig"))))
                ),
                2,
            )
            state.SESSION = UserSession()
            self.assertEqual(client.get("/api/v1/inspection-history").status_code, 403)
            self.assertEqual(
                client.get("/api/v1/inspection-history/export").status_code, 403
            )


if __name__ == "__main__":
    unittest.main()
