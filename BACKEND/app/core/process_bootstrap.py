"""Early frozen-child tracing, independent of application configuration/imports."""

from __future__ import annotations

import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path


def record_worker_bootstrap(stage: str) -> None:
    """Record Python entry without logging arguments, credentials or licence data."""
    if stage not in {"python-entry", "entering-freeze-support"}:
        raise ValueError("Unknown frozen worker bootstrap stage")
    configured = os.environ.get("LENS_DATA_DIR", "")
    if not configured or not Path(configured).is_absolute():
        return
    try:
        folder = Path(configured) / "logs"
        folder.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            folder / "process-bootstrap.log",
            maxBytes=1_000_000,
            backupCount=1,
            encoding="utf-8",
        )
        try:
            handler.setFormatter(
                logging.Formatter("%(asctime)s %(levelname)s %(message)s")
            )
            handler.handle(
                logging.LogRecord(
                    "lens.process-bootstrap",
                    logging.INFO,
                    __file__,
                    0,
                    f"pid={os.getpid()}; stage={stage}",
                    (),
                    None,
                )
            )
        finally:
            handler.close()
    except OSError:
        # Optional diagnostics cannot prevent startup on a read-only log folder.
        pass
