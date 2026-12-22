"""Safe application, configuration, and runtime identities for results and Info."""

from datetime import datetime, timezone
from functools import lru_cache
from hashlib import file_digest
from threading import Lock

from app.core.build_identity import NOT_REPORTED, build_identity
from app.core.config import settings
from app.engines.pipeline import _configuration_snapshot
from app.engines.registry import engines

_MODELS = {
    "rule-based": "halcon",
    "detection": "yolov8",
    "classification": "classification",
}
_seen: dict[str, tuple[str, str]] = {}
_cache_lock = Lock()
_algorithm_digest: tuple[tuple, str] | None = None


def _algorithm_signature() -> tuple:
    root = settings.algorithm_path
    if root is None:
        return ()
    paths = [root / name for name in ("DSM_BV.hdev", "DSM_BV.hdpl")]
    return tuple(
        (path, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        for path in paths
        for stat in [path.stat()]
    )


@lru_cache(maxsize=4)
def _read_algorithm_digest(signature: tuple) -> str:
    from hashlib import sha256

    digests = []
    for path, size, *_ in signature:
        if size > 64 * 1024 * 1024:
            return NOT_REPORTED
        with path.open("rb") as stream:
            digests.append(file_digest(stream, "sha256").digest())
    return sha256(b"".join(digests)).hexdigest() if digests else NOT_REPORTED


def algorithm_identity(*, refresh: bool = False) -> str:
    global _algorithm_digest
    try:
        signature = _algorithm_signature()
        if refresh:
            digest = _read_algorithm_digest(signature)
            if signature == _algorithm_signature():
                _algorithm_digest = signature, digest
        stored = _algorithm_digest
        return stored[1] if stored and stored[0] == signature else NOT_REPORTED
    except OSError:
        return NOT_REPORTED


def result_measurements(engine: str, raw: dict) -> dict[str, str]:
    measurements = raw.get("measurements", {})
    result = dict(build_identity())
    if engine == "pipeline":
        stages = [
            name
            for name in _MODELS
            if measurements.get(f"{name}_execution") == "executed"
        ]
    elif engine == "both":
        stages = [
            "rule-based",
            "classification" if "classification_model" in measurements else "detection",
        ]
    else:
        stages = [name for name, adapter in _MODELS.items() if adapter == engine]
    timestamp = datetime.now(timezone.utc).isoformat()
    for name in stages:
        if name == "rule-based":
            from app.services.halcon_adapter import BRIDGE

            library = getattr(BRIDGE, "version", None)
            runtime = getattr(BRIDGE, "halcon_version", None)
            if isinstance(library, str) and library != "dsm-halcon-unavailable":
                result["native_bridge_version"] = library
            if isinstance(runtime, str):
                result["halcon_runtime_version"] = runtime
            revision = algorithm_identity()
            if revision != NOT_REPORTED:
                result["configured_dsm_program_sha256"] = revision
        else:
            snapshot = _configuration_snapshot(name)
            revision = snapshot.get("configuration_sha256", NOT_REPORTED)
            if measurements.get(f"{name}_configuration_state") == "model-mismatch":
                revision = NOT_REPORTED
            if revision != NOT_REPORTED:
                result[f"{name}_configuration_sha256"] = revision
        with _cache_lock:
            _seen[name] = (revision, timestamp)
    return result


def version_details() -> dict:
    from app.services.halcon_adapter import BRIDGE
    from app.services.workstation_diagnostics import selected_pipeline

    algorithm = algorithm_identity(refresh=True)
    selected = selected_pipeline()
    reports = []
    for name, adapter in _MODELS.items():
        runtime = BRIDGE if name == "rule-based" else engines.existing(adapter)
        loaded = getattr(runtime, "runtime_loaded", None)
        if name == "rule-based":
            revision = algorithm
            configured = (
                "DSM_BV.hdev + DSM_BV.hdpl"
                if revision != NOT_REPORTED
                else NOT_REPORTED
            )
        else:
            snapshot = _configuration_snapshot(name)
            revision = snapshot.get("configuration_sha256", NOT_REPORTED)
            configured = snapshot.get("configured_model", NOT_REPORTED)
        with _cache_lock:
            last = _seen.get(name)
        reports.append(
            {
                "stage": name,
                "selected": name in selected,
                "configured": configured,
                "configuration_id": revision,
                "loaded": loaded if isinstance(loaded, bool) else None,
                "last_completed_inspection": last[1]
                if last and last[0] == revision and revision != NOT_REPORTED
                else None,
            }
        )
    library = getattr(BRIDGE, "version", None)
    return {
        **build_identity(),
        "native_bridge_version": library
        if isinstance(library, str) and library != "dsm-halcon-unavailable"
        else NOT_REPORTED,
        "halcon_runtime_version": getattr(BRIDGE, "halcon_version", None)
        or NOT_REPORTED,
        "stages": reports,
    }
