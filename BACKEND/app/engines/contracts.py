"""Provider boundary shared by native and future ML inspection engines."""

from typing import Protocol


class InspectionEngine(Protocol):
    @property
    def version(self) -> str: ...

    def inspect_lens(self, images: dict[str, str]) -> dict[str, object]:
        """Return status, defects and measurements for one H/D/N/P frame set."""
        ...
