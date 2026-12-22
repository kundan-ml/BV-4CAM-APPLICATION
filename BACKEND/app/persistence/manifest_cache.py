"""Size-limited, fingerprinted cache of private, validated catalog models.

The cached model is never exposed: callers may edit their own deep copy. The
byte budget measures serialized source size, not exact Python heap usage.
Oversized catalogs remain supported but are not retained in the cache.
"""

from __future__ import annotations

import json
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from threading import RLock

from app.models.datasets import DatasetManifest, ImageRecord, SampleRecord


@dataclass(frozen=True)
class _Entry:
    signature: tuple[int, int, int, int]
    model: DatasetManifest
    size: int
    samples_by_id: dict[str, SampleRecord]


@dataclass(frozen=True)
class _SummaryEntry:
    signature: tuple[int, int, int, int]
    payload: bytes


class ManifestCache:
    def __init__(
        self,
        max_entries: int = 16,
        max_bytes: int = 16 * 1024 * 1024,
        max_summary_entries: int = 2048,
        max_summary_bytes: int = 4 * 1024 * 1024,
    ):
        if min(max_entries, max_bytes, max_summary_entries, max_summary_bytes) < 1:
            raise ValueError("Cache limits must be positive")
        self.max_entries = max_entries
        self.max_bytes = max_bytes
        self.max_summary_entries = max_summary_entries
        self.max_summary_bytes = max_summary_bytes
        self._entries: OrderedDict[Path, _Entry] = OrderedDict()
        self._bytes = 0
        self._summaries: OrderedDict[Path, _SummaryEntry] = OrderedDict()
        self._summary_bytes = 0
        self._lock = RLock()

    @staticmethod
    def _signature(path: Path) -> tuple[int, int, int, int]:
        stat = path.stat()
        return stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns

    def _entry(self, path: Path) -> _Entry:
        path = path.resolve()
        signature = self._signature(path)
        with self._lock:
            entry = self._entries.get(path)
            if entry is not None and entry.signature == signature:
                self._entries.move_to_end(path)
                return entry
        payload = path.read_bytes()
        model = DatasetManifest.model_validate_json(payload)
        samples_by_id: dict[str, SampleRecord] = {}
        for sample in model.samples:
            samples_by_id.setdefault(sample.id, sample)
        entry = _Entry(signature, model, len(payload), samples_by_id)
        # A concurrently replaced catalog may be returned as a valid snapshot,
        # but must never be cached under the replacement file's fingerprint.
        stable = signature == self._signature(path)
        with self._lock:
            previous = self._entries.pop(path, None)
            if previous is not None:
                self._bytes -= previous.size
            if stable and len(payload) <= self.max_bytes:
                self._entries[path] = entry
                self._bytes += len(payload)
                while (
                    len(self._entries) > self.max_entries
                    or self._bytes > self.max_bytes
                ):
                    _, evicted = self._entries.popitem(last=False)
                    self._bytes -= evicted.size
        return entry

    def load(self, path: Path) -> DatasetManifest:
        return self._entry(path).model.model_copy(deep=True)

    def image(self, path: Path, sample_id: str, channel: str) -> ImageRecord:
        sample = self._entry(path).samples_by_id.get(sample_id)
        if sample is None:
            raise FileNotFoundError(f"Unknown sample: {sample_id}")
        image = sample.images.get(channel)
        if image is None:
            raise FileNotFoundError("Channel not found")
        return image.model_copy()

    def sample_page(
        self, path: Path, offset: int, limit: int, category: str | None
    ) -> dict:
        rows = self._entry(path).model.samples
        if category:
            rows = [row for row in rows if row.category == category]
        return {
            "total": len(rows),
            "items": [
                sample.model_dump(mode="json")
                for sample in rows[offset : offset + limit]
            ],
        }

    def summary(self, path: Path) -> dict:
        path = path.resolve()
        signature = self._signature(path)
        with self._lock:
            entry = self._summaries.get(path)
            if entry is not None and entry.signature == signature:
                self._summaries.move_to_end(path)
                return json.loads(entry.payload)
        summary = self._entry(path).model.model_dump(mode="json", exclude={"samples"})
        payload = json.dumps(summary, separators=(",", ":")).encode("utf-8")
        stable = signature == self._signature(path)
        with self._lock:
            previous = self._summaries.pop(path, None)
            if previous is not None:
                self._summary_bytes -= len(previous.payload)
            if stable and len(payload) <= self.max_summary_bytes:
                self._summaries[path] = _SummaryEntry(signature, payload)
                self._summary_bytes += len(payload)
                while (
                    len(self._summaries) > self.max_summary_entries
                    or self._summary_bytes > self.max_summary_bytes
                ):
                    _, evicted = self._summaries.popitem(last=False)
                    self._summary_bytes -= len(evicted.payload)
        return summary


manifest_cache = ManifestCache()
