from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path

from pydantic import Field
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from app.core.runtime_paths import (
    data_directory,
    env_files,
    portable_mode,
    resolve_runtime_path,
    resource_file,
    settings_json_file,
)

BACKEND_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    app_name: str = "Lens Inspection Backend v3"
    app_host: str = "0.0.0.0"
    app_port: int = Field(default=8000, ge=1, le=65535)
    app_access_log: bool = True
    session_ttl_minutes: int = Field(default=480, ge=5, le=10080)
    session_cookie_secure: bool = False
    login_attempts_per_minute: int = Field(default=20, ge=1, le=1000)
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"
    storage_root: str = "./storage"
    halcon_bridge_lib: str = ""
    halcon_root: str = ""
    halcon_license_file: str = ""
    halcon_arch: str = ""
    halcon_request_timeout_s: float = Field(default=30, ge=0.1, le=600)
    halcon_startup_timeout_s: float = Field(default=60, ge=1, le=300)
    dsm_algo_dir: str = ""
    allow_arbitrary_local_paths: bool = True
    dataset_import_roots: list[str] = Field(default_factory=list)
    max_upload_mb: int = 4096
    max_upload_files: int = Field(default=20000, ge=4, le=50000)
    max_frame_mb: int = Field(default=128, ge=1, le=4096)
    max_http_requests: int = Field(default=128, ge=4, le=2048)
    max_websocket_connections: int = Field(default=64, ge=1, le=1024)
    max_concurrent_imports: int = Field(default=8, ge=1, le=64)
    storage_min_free_mb: int = Field(default=256, ge=0, le=1048576)
    request_body_timeout_s: int = Field(default=120, ge=5, le=3600)
    max_active_inspection_jobs: int = Field(default=8, ge=1, le=64)
    completed_job_cache_entries: int = Field(default=64, ge=1, le=1024)
    completed_job_cache_rows: int = Field(default=4096, ge=1, le=100000)
    auto_create_demo: bool = False
    default_job_delay_ms: int = 120
    frontend_enabled: bool = Field(default_factory=portable_mode)
    frontend_host: str = "127.0.0.1"
    frontend_port: int = Field(default=3000, ge=1, le=65535)
    frontend_open_browser: bool = True
    frontend_node_path: str = ""
    frontend_server_dir: str = ""
    frontend_ui_config: str = ""
    manual_file: str = ""
    launcher_startup_timeout_s: int = Field(default=90, ge=5, le=300)
    model_config = SettingsConfigDict(
        env_file=env_files(),
        env_file_encoding="utf-8-sig",
        extra="ignore",
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource | Callable[[], dict[str, object]], ...]:
        def json_settings() -> dict[str, object]:
            path = settings_json_file()
            if not portable_mode() and not os.environ.get("LENS_CONFIG_FILE"):
                return {}
            if not path.exists():
                if os.environ.get("LENS_CONFIG_FILE"):
                    raise ValueError(f"Configuration file does not exist: {path}")
                return {}
            try:
                payload = json.loads(path.read_text(encoding="utf-8-sig"))
            except (OSError, json.JSONDecodeError) as error:
                raise ValueError(
                    f"Unable to read configuration JSON: {path}: {error}"
                ) from error
            if not isinstance(payload, dict):
                raise ValueError(f"Configuration must be a JSON object: {path}")
            return {key.lower(): value for key, value in payload.items()}

        # Explicit overrides, OS environment, dotenv, external JSON, defaults.
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            json_settings,
            file_secret_settings,
        )

    @property
    def storage_path(self) -> Path:
        configured = Path(self.storage_root).expanduser()
        p = self._resolve_path(str(configured))
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def halcon_bridge_path(self) -> Path | None:
        if not self.halcon_bridge_lib.strip():
            if portable_mode():
                filename = (
                    "lens_halcon_dsm_bridge.dll"
                    if os.name == "nt"
                    else "liblens_halcon_dsm_bridge.so"
                )
                for path in (
                    data_directory() / "halcon" / filename,
                    data_directory() / filename,
                ):
                    if path.is_file():
                        return path
            return None
        return self._resolve_path(self.halcon_bridge_lib.strip())

    @staticmethod
    def _resolve_path(value: str) -> Path:
        return resolve_runtime_path(
            value, data_directory() if portable_mode() else BACKEND_ROOT
        )

    @property
    def halcon_root_path(self) -> Path | None:
        # MVTec's standard variable belongs to the receiving PC, never the build PC.
        value = (
            os.environ.get("HALCON_ROOT", "").strip()
            or os.environ.get("HALCONROOT", "").strip()
            or self.halcon_root.strip()
        )
        configured = self._resolve_path(value) if value else None
        if not portable_mode():
            return configured
        bundled = data_directory() / "halcon" / "runtime"
        if not bundled.is_dir():
            return configured
        from halcon_setup import runtime_arch

        expected = "x64-win64" if os.name == "nt" else "x64-linux"
        if configured is not None and runtime_arch(configured) == expected:
            return configured
        return bundled if runtime_arch(bundled) == expected else configured

    @property
    def license_path(self) -> Path | None:
        if self.halcon_license_file.strip():
            return self._resolve_path(self.halcon_license_file.strip())
        if portable_mode():
            folder = data_directory() / "halcon" / "licenses"
            standard = folder / "license.dat"
            if standard.is_file():
                return standard
            candidates = sorted(
                path
                for path in folder.glob("*")
                if path.is_file() and path.suffix.lower() == ".dat"
            )
            if len(candidates) == 1:
                return candidates[0]
            if len(candidates) > 1:
                raise ValueError(
                    "Multiple HALCON licenses found in data/halcon/licenses; "
                    "set HALCON_LICENSE_FILE to select one."
                )
        return None

    @property
    def algorithm_path(self) -> Path | None:
        if self.dsm_algo_dir.strip():
            return self._resolve_path(self.dsm_algo_dir.strip())
        if portable_mode():
            for path in (
                data_directory() / "halcon" / "algorithms",
                data_directory() / "algorithms",
            ):
                if path.is_dir():
                    return path
        return None

    @property
    def default_dataset_path(self) -> Path:
        return (
            data_directory() / "images"
            if portable_mode()
            else BACKEND_ROOT.parent / "DATA"
        )

    @property
    def manual_path(self) -> Path:
        if self.manual_file.strip():
            return self._resolve_path(self.manual_file.strip())
        name = "Oklin3-Handbuch_V8.0_en.pdf"
        if portable_mode():
            for path in (data_directory() / "manuals" / name, data_directory() / name):
                if path.is_file():
                    return path
        return resource_file(name)

    @property
    def cors_origin_list(self) -> list[str]:
        return [x.strip() for x in self.cors_origins.split(",") if x.strip()]


settings = Settings()
