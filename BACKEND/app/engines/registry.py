"""Explicit engine registration; no model downloads or hidden fallback to OK."""

from collections.abc import Callable
from threading import RLock

from app.engines.contracts import InspectionEngine


class EngineRegistry:
    def __init__(self) -> None:
        self._factories: dict[str, Callable[[], InspectionEngine]] = {}
        self._instances: dict[str, InspectionEngine] = {}
        self._lock = RLock()

    def register(self, name: str, factory: Callable[[], InspectionEngine]) -> None:
        with self._lock:
            if not name or name in self._factories:
                raise ValueError(f"Duplicate or empty inspection engine: {name}")
            self._factories[name] = factory

    def get(self, name: str) -> InspectionEngine:
        with self._lock:
            if name not in self._factories:
                raise ValueError(f"Unknown inspection engine: {name}")
            if name not in self._instances:
                self._instances[name] = self._factories[name]()
            return self._instances[name]

    def close(self) -> None:
        with self._lock:
            instances = list(self._instances.values())
            self._instances.clear()
        for engine in instances:
            close = getattr(engine, "close", None)
            if close is not None:
                close()


engines = EngineRegistry()
