"""Delegate to the current native bridge without changing its four-frame ABI."""

from collections.abc import Callable, Mapping

from app.engines.contracts import InspectionEngine


class HalconEngine:
    def __init__(self, provider: Callable[[], InspectionEngine]):
        self._provider = provider

    @property
    def version(self) -> str:
        return self._provider().version

    def inspect_lens(self, images: Mapping[str, str]) -> dict[str, object]:
        return self._provider().inspect_lens(dict(images))

    def close(self) -> None:
        close = getattr(self._provider(), "close", None)
        if close is not None:
            close()
