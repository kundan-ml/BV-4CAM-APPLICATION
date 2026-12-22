"""Existing JSONL result format with bounded-memory tail reads."""

import json
import logging
import os
import shutil
import tempfile
from pathlib import Path
from threading import RLock

from app.core.config import settings
from app.core.identifiers import validate_dataset_id
from app.models.inspection import SampleInspection

_LOCKS = [RLock() for _ in range(64)]


def _lock(path: Path):
    return _LOCKS[hash(str(path.resolve())) % len(_LOCKS)]


def result_path(dataset_id: str) -> Path:
    validate_dataset_id(dataset_id)
    folder = settings.storage_path / "results"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{dataset_id}.jsonl"


def append_result(path: Path, result: SampleInspection) -> None:
    with _lock(path):
        _recover_tail(path)
        with path.open("ab") as stream:
            stream.write((result.model_dump_json() + "\n").encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())


def clear_results(dataset_id: str) -> None:
    path = result_path(dataset_id)
    with _lock(path):
        path.write_text("", encoding="utf-8")


def read_results(dataset_id: str, limit: int = 1000) -> list[dict]:
    return read_result_file(result_path(dataset_id), limit)


def read_result_file(path: Path, limit: int = 1000) -> list[dict]:
    # Keep polling readers from observing a partially appended JSON document.
    # Stripes bound lock memory independently of the number of old datasets.
    with _lock(path):
        if not path.exists():
            return []
        _recover_tail(path)
        if limit > 0:
            lines = tail_lines(path, limit)
        else:
            # Keep the public API's historical zero/negative slicing semantics.
            with path.open(encoding="utf-8") as stream:
                lines = list(stream)[-limit:]
    return [json.loads(line) for line in lines if line.strip()]


def replace_result_file(source: Path, destination: Path) -> None:
    """Copy a complete result file atomically, including on Windows."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    with _lock(destination):
        descriptor, temporary = tempfile.mkstemp(dir=destination.parent)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                if source.exists():
                    with source.open("rb") as rows:
                        shutil.copyfileobj(rows, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, destination)
        finally:
            Path(temporary).unlink(missing_ok=True)


def _recover_tail(path: Path) -> None:
    """Quarantine only an interrupted, unterminated last row before recovery.

    Complete-line corruption remains an explicit error. Save and fsync the
    rejected bytes before truncating; do not silently discard inspection data.
    """
    if not path.exists() or not path.stat().st_size:
        return
    with path.open("rb") as source:
        source.seek(-1, 2)
        if source.read(1) in {b"\n", b"\r"}:
            return
    with path.open("r+b") as stream:
        end = stream.seek(0, 2)
        stream.seek(end - 1)
        if stream.read(1) in {b"\n", b"\r"}:
            return
        position = end
        blocks = []
        start = 0
        while position:
            count = min(position, 65536)
            position -= count
            stream.seek(position)
            block = stream.read(count)
            separator = block.rfind(b"\n")
            if separator >= 0:
                blocks.append(block[separator + 1 :])
                start = position + separator + 1
                break
            blocks.append(block)
        tail = b"".join(reversed(blocks))
        try:
            json.loads(tail)
        except (ValueError, UnicodeDecodeError):
            descriptor, quarantine = tempfile.mkstemp(
                prefix=f".{path.name}.interrupted-", suffix=".bin", dir=path.parent
            )
            with os.fdopen(descriptor, "wb") as saved:
                saved.write(tail)
                saved.flush()
                os.fsync(saved.fileno())
            stream.truncate(start)
            stream.flush()
            os.fsync(stream.fileno())
            logging.getLogger(__name__).warning(
                "Recovered interrupted result tail; rejected bytes preserved at %s",
                quarantine,
            )
        else:
            # A valid final document without a newline is supported. Complete
            # its delimiter before another append rather than joining JSONs.
            stream.seek(end)
            stream.write(b"\n")
            stream.flush()
            os.fsync(stream.fileno())


def tail_lines(path: Path, limit: int, *, block_size: int = 64 * 1024) -> list[str]:
    """Read only the file suffix needed for N physical lines, in file order.

    Capture the end offset once: appends during the read belong to the next
    request. Decode after joining blocks so UTF-8 characters split across a
    block boundary remain intact. An extra newline handles both terminated
    and unterminated final lines without counting a phantom trailing row.
    """
    if limit < 1 or block_size < 1:
        raise ValueError("limit and block_size must be positive")
    blocks: list[bytes] = []
    newlines = 0
    with path.open("rb") as stream:
        position = stream.seek(0, 2)
        while position and newlines <= limit:
            length = min(position, block_size)
            position -= length
            stream.seek(position)
            block = stream.read(length)
            blocks.append(block)
            newlines += block.count(b"\n")
    # bytes.splitlines handles CRLF but does not split on Unicode characters
    # such as U+2028 that may legitimately occur inside a JSON string.
    return [
        line.decode("utf-8")
        for line in b"".join(reversed(blocks)).splitlines(keepends=True)[-limit:]
    ]
