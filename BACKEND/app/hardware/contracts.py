"""Replace one device adapter without changing HTTP/inference coordination."""

from dataclasses import dataclass
from typing import Protocol


class CameraError(RuntimeError):
    pass


@dataclass(frozen=True)
class CapturedImage:
    png: bytes
    width: int
    height: int
    pixel_format: str
    captured_at: str


class CameraDriver(Protocol):
    def discover(self) -> list[dict]: ...
    def connect(self, serial: str) -> dict: ...
    def status(self, serial: str) -> dict: ...
    def export_pfs(self, serial: str) -> tuple[str, bytes]: ...
    def configure(
        self,
        serial: str,
        exposure_us: float | None,
        gain: float | None,
        **parameters: float | int | bool,
    ) -> dict: ...
    def capture(self, serial: str, timeout_ms: int = 3000) -> CapturedImage: ...
    def capture_head(
        self, master: str, followers: tuple[str, ...], timeout_ms: int, max_bytes: int
    ) -> dict[str, CapturedImage]: ...
    def disconnect(self, serial: str) -> None: ...
    def close(self) -> None: ...
