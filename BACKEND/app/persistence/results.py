"""Existing JSONL result format with bounded-memory tail reads."""

import json
from collections import deque
from pathlib import Path

from app.core.config import settings
from app.models.inspection import SampleInspection


def result_path(dataset_id: str) -> Path:
    folder = settings.storage_path / "results"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{dataset_id}.jsonl"


def append_result(path: Path, result: SampleInspection) -> None:
    with path.open("a", encoding="utf-8") as stream:
        stream.write(result.model_dump_json() + "\n")


def read_results(dataset_id: str, limit: int = 1000) -> list[dict]:
    path = result_path(dataset_id)
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as stream:
        # Preserve historical zero/negative-limit slicing behavior; positive
        # limits retain only N rows instead of loading a whole inspection run.
        lines = deque(stream, maxlen=limit) if limit > 0 else list(stream)[-limit:]
    return [json.loads(line) for line in lines if line.strip()]
