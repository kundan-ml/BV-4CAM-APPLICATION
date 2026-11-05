"""Compare old/new history reads and catalog summaries using temporary data.

No live jobs, models, licence initialization, or workstation data changes.
Run with the backend Python environment: python benchmark_backend_io.py.
These are warm filesystem microbenchmarks, not end-to-end inference timings.
"""

from __future__ import annotations

import json
import statistics
import tempfile
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from app.models.datasets import DatasetManifest, FilenameMetadata, SampleRecord
from app.persistence.manifest_cache import ManifestCache
from app.persistence.results import tail_lines


def median_ms(callback, repeats: int = 9):
    callback()
    elapsed = []
    for _ in range(repeats):
        started = time.perf_counter()
        callback()
        elapsed.append((time.perf_counter() - started) * 1000)
    return round(statistics.median(elapsed), 3)


def main():
    with tempfile.TemporaryDirectory(prefix="bv4cam-io-benchmark-") as temporary:
        root = Path(temporary)
        path = root / "results.jsonl"
        count = 200000
        limit = 250
        with path.open("w", encoding="utf-8") as stream:
            for index in range(count):
                stream.write(
                    json.dumps(
                        {
                            "sample_id": str(index),
                            "status": "NOK",
                            "defects": [
                                {
                                    "name": "Surface Imperfection",
                                    "confidence": 0.9,
                                    "bbox_xywh_norm": [0.2, 0.3, 0.1, 0.1],
                                }
                            ],
                            "measurements": {"diameter_px": 1536},
                        }
                    )
                    + "\n"
                )

        def forward_read():
            with path.open(encoding="utf-8") as stream:
                return [json.loads(row) for row in deque(stream, maxlen=limit)]

        def reverse_read():
            return [json.loads(row) for row in tail_lines(path, limit)]

        assert forward_read() == reverse_read()
        catalog = root / "catalog.json"
        sample_count = 2048
        model = DatasetManifest(
            id="benchmark",
            name="Synthetic benchmark only",
            source_type="upload",
            source_path="synthetic",
            created_at=datetime.now(timezone.utc),
            sample_count=sample_count,
            image_count=0,
            categories={"synthetic": sample_count},
            channels={},
            samples=[
                SampleRecord(
                    id=str(index),
                    category="synthetic",
                    base_name=f"lens-{index}",
                    metadata=FilenameMetadata(),
                    images={},
                )
                for index in range(sample_count)
            ],
        )
        catalog.write_text(model.model_dump_json(indent=2), encoding="utf-8")
        cache = ManifestCache()

        def parse_summary():
            return DatasetManifest.model_validate_json(catalog.read_bytes()).model_dump(
                mode="json", exclude={"samples"}
            )

        def cached_summary():
            return cache.summary(catalog)

        assert parse_summary() == cached_summary()
        print(
            json.dumps(
                {
                    "scope": "temporary synthetic data; warm filesystem cache; nine repeats",
                    "history_rows": count,
                    "history_mib": round(path.stat().st_size / 1024**2, 2),
                    "requested_rows": limit,
                    "forward_history_median_ms": median_ms(forward_read),
                    "reverse_history_median_ms": median_ms(reverse_read),
                    "catalog_samples": sample_count,
                    "parse_catalog_summary_median_ms": median_ms(parse_summary),
                    "cached_catalog_summary_median_ms": median_ms(cached_summary),
                    "outputs_identical": True,
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
