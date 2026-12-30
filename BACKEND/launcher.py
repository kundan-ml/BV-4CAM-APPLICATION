"""One launcher for the existing API and production Next.js application."""
from __future__ import annotations

import argparse
import ctypes
import importlib
import json
import logging
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from contextlib import contextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

from app.core.inspection_mode import ml_only
from app.core.launcher_control import LauncherControl, stop_previous_instances
from app.core.runtime_paths import (
    application_root,
    data_directory,
    ensure_config_file,
    resolve_runtime_path,
    resource_file,
    resource_root,
)

if TYPE_CHECKING:
    from app.core.config import Settings

LOG = logging.getLogger("lens.launcher")


class HalconSetupError(RuntimeError):
    pass


def show_halcon_setup_error(details: str) -> None:
    if os.name == "nt":
        ctypes.windll.user32.MessageBoxW(
            None, "Please Install HALCON and setup it before running this application.\n\n"
            "Check the HALCON installation environment and a valid license for this PC.\n\n" + details,
            "LensInspection - HALCON setup required", 0x10 | 0x10000,
        )


def configure_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Emage Group inspection API + UI launcher")
    parser.add_argument("--data-dir", help="Permanent data folder (default: data beside executable)")
    parser.add_argument("--config", help="External JSON or .env file; relative paths are based in data")
    parser.add_argument("--backend-only", action="store_true", help="Run only the inspection API")
    parser.add_argument("--no-browser", action="store_true", help="Do not automatically open the browser")
    parser.add_argument("--desktop-managed", action="store_true", help="Stop all owned services when the desktop parent closes stdin")
    parser.add_argument("--ready-file", type=Path, help="Desktop-only startup handshake file; must not already exist")
    parser.add_argument("--provision-user", help="Interactively create the first privileged account without starting servers")
    parser.add_argument("--provision-role", choices=("Superuser", "Administrator"), default="Superuser")
    parser.add_argument("--check-config", action="store_true", help="Check paths/ports without starting servers or HALCON")
    parser.add_argument("--init-config", action="store_true", help="Create a starter data folder without replacing existing files")
    args = parser.parse_args(argv)
    # This must precede importing settings or app.main (native initialization).
    root = Path(args.data_dir).expanduser() if args.data_dir else data_directory()
    root = (root if root.is_absolute() else application_root() / root).resolve()
    os.environ["LENS_DATA_DIR"] = str(root)
    if args.desktop_managed:
        os.environ["LENS_DESKTOP_MANAGED"] = "1"
    if args.ready_file:
        if not args.desktop_managed or not args.ready_file.is_absolute():
            parser.error("--ready-file requires --desktop-managed and an absolute path")
        os.environ["LENS_DESKTOP_READY_FILE"] = str(args.ready_file)
    if args.config:
        file = Path(args.config).expanduser()
        file = (file if file.is_absolute() else root / file).resolve()
        if not file.is_file():
            parser.error(f"Configuration file does not exist: {file}")
        if file.suffix.lower() == ".json":
            os.environ["LENS_CONFIG_FILE"] = str(file)
            os.environ.pop("LENS_ENV_FILE", None)
        elif file.suffix.lower() == ".env" or file.name in {"env", ".env"}:
            os.environ["LENS_ENV_FILE"] = str(file)
            os.environ.pop("LENS_CONFIG_FILE", None)
        else:
            parser.error("--config must be a JSON or .env file")
    return args


def initialize_data() -> Path:
    root = data_directory()
    root.mkdir(parents=True, exist_ok=True)
    for folder in ("logs", "images", "halcon", "halcon/algorithms", "halcon/licenses"):
        (root / folder).mkdir(parents=True, exist_ok=True)
    if not any((root / name).is_file() for name in ("config.json", "config.env", ".env")) and not any(
        os.environ.get(name) for name in ("LENS_CONFIG_FILE", "LENS_ENV_FILE")
    ):
        source = resource_file("config.example.json")
        if not source.is_file() and not getattr(sys, "frozen", False):
            source = application_root() / "packaging" / "config.example.json"
        if source.is_file():
            with source.open("rb") as original, (root / "config.json").open("xb") as output:
                shutil.copyfileobj(original, output)
    for name in ("status-symbol-legend.json", "tray-layout.json"):
        ensure_config_file(name)
    seed = resource_root() / "frontend" / "config" / "ui-preferences.json"
    target = root / "ui-preferences.json"
    if seed.is_file() and not target.exists():
        with seed.open("rb") as original, target.open("xb") as output:
            shutil.copyfileobj(original, output)
    return root


def frontend_paths(config: Settings) -> tuple[Path, Path]:
    frontend = (resolve_runtime_path(config.frontend_server_dir) if config.frontend_server_dir.strip()
                else resource_root() / "frontend")
    if config.frontend_node_path.strip():
        node = resolve_runtime_path(config.frontend_node_path)
    else:
        node = resource_root() / "node" / ("node.exe" if os.name == "nt" else "node")
        if not node.is_file() and not getattr(sys, "frozen", False):
            found = shutil.which("node")
            if found:
                node = Path(found)
    return node, frontend / "server.js"


def check_configuration(config: Settings, *, backend_only: bool = False) -> list[str]:
    errors = []
    if config.frontend_enabled and not backend_only:
        node, server = frontend_paths(config)
        if not node.is_file():
            errors.append(f"Node runtime is missing: {node}")
        if not server.is_file():
            errors.append(f"Standalone frontend is missing: {server}. Run build_portable.py first.")
        if config.app_port == config.frontend_port:
            errors.append("APP_PORT and FRONTEND_PORT must be different")
    if ml_only(config):
        from app.core.inspection_mode import saved_inspection_settings
        from app.engines.selection import validate_selected_ml
        try:
            saved = saved_inspection_settings(config)
            for model in saved.get("inspection_pipeline") or [saved.get("ml_model_type", "detection")]:
                validate_selected_ml(model, detection_profile=saved.get("detection_profile", "standard"))
        except (OSError, ValueError) as error:
            errors.append(str(error))
        return errors
    library = config.halcon_bridge_path
    requires_halcon = library is not None or getattr(sys, "frozen", False)
    if library is not None or requires_halcon:
        from halcon_setup import configuration_errors
        errors.extend(configuration_errors(config))
    if requires_halcon and config.halcon_root_path is None:
        errors.append("HALCONROOT (or HALCON_ROOT) is not set on this PC. Use the matching HALCON installation environment.")
    if requires_halcon and library is None:
        errors.append("HALCON bridge is missing from data/halcon.")
    if os.name == "nt" and requires_halcon and config.halcon_root_path is not None:
        runtime = config.halcon_root_path / "bin" / (config.halcon_arch.strip() or "x64-win64")
        for name in ("halcon.dll", "halconcpp.dll", "hdevenginecpp.dll"):
            if not (runtime / name).is_file():
                errors.append(f"HALCON runtime DLL is missing: {runtime / name}")
    if library is not None:
        if not library.is_file():
            errors.append(f"HALCON bridge does not exist: {library}")
        elif library.suffix.lower() != (".dll" if os.name == "nt" else ".so"):
            errors.append("HALCON bridge must match this OS (.dll on Windows, .so on Linux)")
    for label, path in (("HALCON root", config.halcon_root_path), ("HALCON license", config.license_path),
                        ("DSM algorithms", config.algorithm_path)):
        if path is not None and not path.exists():
            errors.append(f"{label} path does not exist: {path}")
    if library is not None and config.algorithm_path is not None:
        for name in ("DSM_BV.hdev", "DSM_BV.hdpl"):
            if not (config.algorithm_path / name).is_file():
                errors.append(f"DSM algorithm file is missing: {config.algorithm_path / name}")
    return errors


def clean_child_environment() -> dict[str, str]:
    """Do not inject PyInstaller's Python libraries into bundled Node."""
    env = dict(os.environ)
    if getattr(sys, "frozen", False) and sys.platform.startswith("linux"):
        original = env.get("LD_LIBRARY_PATH_ORIG", "")
        if original:
            env["LD_LIBRARY_PATH"] = original
        else:
            env.pop("LD_LIBRARY_PATH", None)
    return env


def backend_environment(config: Settings) -> dict[str, str]:
    env = clean_child_environment()
    env["LENS_MANAGED_CHILD"] = "1"
    # An older HALCON installation may own the machine-wide HALCONARCH. The
    # supported application targets are x64; only an explicit app setting
    # should override that target, never an unrelated inherited installation.
    architecture = config.halcon_arch.strip() or ("x64-win64" if os.name == "nt" else "x64-linux")
    env["HALCONARCH"] = architecture
    folders = [data_directory() / "halcon", data_directory()]
    if config.halcon_bridge_path is not None:
        folders.insert(0, config.halcon_bridge_path.parent)
    if config.halcon_root_path is not None:
        env["HALCON_ROOT"] = env["HALCONROOT"] = str(config.halcon_root_path)
        folders.extend(config.halcon_root_path / part / architecture for part in ("lib", "bin"))
        if os.name == "nt":
            # Prefer the selected installation over bridge-adjacent DLLs and
            # inherited paths. Native loading further verifies DLL locations.
            folders.insert(0, config.halcon_root_path / "bin" / architecture)
    if config.license_path is not None:
        env["HALCON_LICENSE_FILE"] = str(config.license_path)
    if config.algorithm_path is not None:
        env["DSM_ALGO_DIR"] = str(config.algorithm_path)
    key = "PATH" if os.name == "nt" else "LD_LIBRARY_PATH"
    paths = list(dict.fromkeys(str(folder) for folder in folders if folder.is_dir()))
    previous = env.get(key, "")
    env[key] = os.pathsep.join([*paths, *([previous] if previous else [])])
    return env


def frontend_environment(config: Settings) -> dict[str, str]:
    env = clean_child_environment()
    backend_host = browser_host(config.app_host)
    base = f"http://{url_host(backend_host)}:{config.app_port}/api/v1"
    env.update({
        "NODE_ENV": "production", "PORT": str(config.frontend_port),
        "HOSTNAME": config.frontend_host, "BACKEND_API_URL": base,
        "LENS_BACKEND_WS_URL": base, "NEXT_TELEMETRY_DISABLED": "1",
        "LENS_UI_CONFIG_FILE": str(resolve_runtime_path(config.frontend_ui_config or "ui-preferences.json")),
    })
    return env


def browser_host(host: str) -> str:
    return "127.0.0.1" if host in {"0.0.0.0", ""} else "::1" if host == "::" else host


def url_host(host: str) -> str:
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


@contextmanager
def system_dll_search():
    if os.name == "nt" and getattr(sys, "frozen", False):
        kernel = ctypes.windll.kernel32
        kernel.SetDllDirectoryW(None)
        try:
            yield
        finally:
            kernel.SetDllDirectoryW(str(resource_root()))
    else:
        yield


def backend_command() -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, "--backend-only"]
    return [sys.executable, str(application_root() / "portable.py"), "--backend-only"]


@contextmanager
def shutdown_signals():
    """Service-manager termination must run the same cleanup as Ctrl+C."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    previous = {}
    def interrupt(_signal, _frame) -> None:
        raise KeyboardInterrupt
    for name in ("SIGTERM", "SIGHUP"):
        number = getattr(signal, name, None)
        if number is not None:
            previous[number] = signal.signal(number, interrupt)
    try:
        yield
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


def wait_ready(url: str, processes: list[subprocess.Popen], timeout: int, *, require_halcon: bool = False,
               stopping: threading.Event | None = None) -> None:
    opener = build_opener(ProxyHandler({}))
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if stopping is not None and stopping.is_set():
            raise KeyboardInterrupt
        for process in processes:
            if process.poll() is not None:
                raise RuntimeError(f"A service exited during startup (code {process.returncode}); check data/logs")
        try:
            with opener.open(Request(url), timeout=1) as response:
                if response.status == 200:
                    if require_halcon:
                        health = json.load(response)
                        if not health.get("halcon_ready"):
                            reason = str(health.get("halcon_error") or
                                "HALCON could not initialize. Check the runtime and a valid licence for this PC.")
                            LOG.error("HALCON startup health check failed: %s", reason)
                            raise HalconSetupError(reason)
                    return
        except (URLError, OSError, TimeoutError):
            pass
        time.sleep(.15)
    raise RuntimeError(f"Service startup timed out: {url}; check data/logs")


def ensure_port_available(host: str, port: int) -> None:
    # Bind rather than connect: never reuse another application as our API/UI.
    addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE)
    for family, kind, protocol, _, address in addresses:
        with socket.socket(family, kind, protocol) as probe:
            if os.name != "nt":
                # Match Uvicorn/Node's POSIX reuse behavior: a stopped server's
                # TIME_WAIT connections must not prevent an immediate restart.
                # Windows SO_REUSEADDR can bind over a live listener, so avoid it.
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(address)
            except OSError as error:
                raise RuntimeError(f"Port {port} is unavailable on {host}; change it in data/config.json") from error


def stop_process(process: subprocess.Popen, *, managed_backend: bool = False) -> None:
    if process.poll() is not None:
        return
    if managed_backend and process.stdin is not None:
        try:
            process.stdin.close()  # Cross-platform graceful shutdown signal.
        except BrokenPipeError:
            pass
    else:
        process.terminate()
    try:
        process.wait(timeout=25 if managed_backend else 5)
    except subprocess.TimeoutExpired:
        LOG.warning("Service did not stop in time; terminating process %s", process.pid)
        process.kill()
        process.wait(timeout=5)


def serve_backend(config: Settings) -> int:
    import uvicorn
    server = uvicorn.Server(uvicorn.Config(
        "app.main:app", host=config.app_host, port=config.app_port,
        workers=1, reload=False, access_log=config.app_access_log,
        timeout_graceful_shutdown=20,
    ))
    if os.environ.get("LENS_MANAGED_CHILD") == "1":
        if os.name == "nt":
            # pypylon imports NumPy lazily on the camera lane. Load it before
            # the shutdown reader blocks on stdin: OpenBLAS initialization
            # can deadlock on Windows while another thread is reading that pipe.
            try:
                importlib.import_module("numpy")
            except (ImportError, OSError) as error:
                LOG.warning("Camera NumPy dependency could not initialize: %s", error)

        def parent_closed() -> None:
            if sys.stdin is not None:
                sys.stdin.read()
            server.should_exit = True
        threading.Thread(target=parent_closed, name="launcher-shutdown", daemon=True).start()
    try:
        server.run()
    except KeyboardInterrupt:
        # asyncio may re-raise Ctrl+C after Uvicorn finishes graceful shutdown.
        return 0
    return 0 if server.started else 1


def launch_services(config: Settings, no_browser: bool) -> int:
    root = data_directory()
    LOG.setLevel(logging.INFO)
    handler = RotatingFileHandler(root / "logs" / "launcher.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    LOG.addHandler(handler)
    processes: list[subprocess.Popen] = []
    streams = []
    control = None
    try:
        ports = [(config.app_host, config.app_port)]
        if config.frontend_enabled:
            ports.append((config.frontend_host, config.frontend_port))
        replacing = stop_previous_instances([port for _, port in ports])
        deadline = time.monotonic() + (35 if replacing else 0)
        while True:
            try:
                for host, port in ports:
                    ensure_port_available(host, port)
                break
            except RuntimeError:
                if time.monotonic() >= deadline:
                    raise RuntimeError("A configured port is still occupied. Unrelated or unmanaged servers are not terminated; "
                                       "stop their owning application or change the ports in data/config.json.")
                time.sleep(.2)
        control = LauncherControl([port for _, port in ports])
        control.__enter__()
        if os.environ.get("LENS_DESKTOP_MANAGED") == "1":
            def desktop_closed() -> None:
                if sys.stdin is not None:
                    sys.stdin.read()
                control.stopping.set()
            threading.Thread(target=desktop_closed, name="desktop-shutdown", daemon=True).start()
        for name in ("backend", "frontend"):
            log = root / "logs" / f"{name}.log"
            # Bound logs at restarts; inspection's own logs/history are untouched.
            if log.is_file() and log.stat().st_size > 5_000_000:
                log.replace(log.with_suffix(".previous.log"))
        streams.append((root / "logs" / "backend.log").open("a", encoding="utf-8"))
        backend_env = backend_environment(config)
        frontend_env = frontend_environment(config)
        if config.frontend_enabled:
            backend_env["LENS_LAUNCHER_CONTROL"] = json.dumps(control.record)
            backend_env["LENS_FRONTEND_ORIGIN"] = f"http://{url_host(browser_host(config.frontend_host))}:{config.frontend_port}"
            frontend_env["LENS_BROWSER_LIFECYCLE"] = "0" if os.environ.get("LENS_DESKTOP_MANAGED") == "1" else "1"
        with system_dll_search():
            backend = subprocess.Popen(backend_command(), cwd=application_root(), env=backend_env,
                                       stdin=subprocess.PIPE, stdout=streams[0], stderr=subprocess.STDOUT)
        processes.append(backend)
        health = f"http://{url_host(browser_host(config.app_host))}:{config.app_port}/api/v1/health"
        LOG.info("Starting API: %s", health)
        wait_ready(health, processes, config.launcher_startup_timeout_s,
                   require_halcon=config.halcon_bridge_path is not None and not ml_only(config),
                   stopping=control.stopping)
        address = health.replace("/api/v1/health", "/docs")
        if config.frontend_enabled:
            node, server = frontend_paths(config)
            streams.append((root / "logs" / "frontend.log").open("a", encoding="utf-8"))
            with system_dll_search():
                frontend = subprocess.Popen([str(node), str(server)], cwd=server.parent, env=frontend_env,
                                            stdin=subprocess.DEVNULL,
                                            stdout=streams[1], stderr=subprocess.STDOUT)
            processes.append(frontend)
            address = f"http://{url_host(browser_host(config.frontend_host))}:{config.frontend_port}"
            LOG.info("Starting UI: %s", address)
            wait_ready(address, processes, config.launcher_startup_timeout_s, stopping=control.stopping)
        ready_file = os.environ.get("LENS_DESKTOP_READY_FILE")
        if ready_file and os.environ.get("LENS_DESKTOP_MANAGED") == "1":
            with Path(ready_file).open("x", encoding="utf-8") as ready:
                json.dump({"pid": os.getpid(), "url": address}, ready)
        print(f"Lens Inspection ready: {address}\nData: {root}\nPress Ctrl+C to stop both services.", flush=True)
        if config.frontend_open_browser and not no_browser:
            webbrowser.open(address)
        while all(process.poll() is None for process in processes):
            if control.stopping.wait(.3):
                LOG.info("Stopping services: replacement instance or last browser tab closed")
                return 0
        raise RuntimeError("A service stopped unexpectedly; check data/logs")
    except KeyboardInterrupt:
        LOG.info("Stopping inspection services")
        return 0
    finally:
        for process in reversed(processes):
            stop_process(process, managed_backend=process is processes[0])
        for stream in streams:
            stream.close()
        if control is not None:
            control.__exit__()
        handler.close()
        LOG.removeHandler(handler)


def main(argv: list[str] | None = None) -> int:
    args = None
    try:
        args = configure_arguments(argv)
        if args.provision_user:
            initialize_data()
            from provision_user import run_interactive
            return run_interactive(args.provision_user, args.provision_role)
        if args.init_config:
            print(f"Data initialized (existing files preserved): {initialize_data()}")
            return 0
        if not args.check_config and os.environ.get("LENS_MANAGED_CHILD") != "1":
            initialize_data()
        from halcon_setup import apply_saved_setup
        apply_saved_setup()
        from app.core.config import Settings
        settings = Settings()
        if args.backend_only and os.environ.get("LENS_MANAGED_CHILD") == "1":
            return serve_backend(settings)
        while True:
            try:
                errors = check_configuration(settings, backend_only=args.backend_only)
                if args.check_config:
                    print(json.dumps({"data_directory": str(data_directory()), "backend_port": settings.app_port,
                                      "frontend_port": settings.frontend_port, "frontend_enabled": settings.frontend_enabled,
                                      "halcon_bridge": str(settings.halcon_bridge_path) if settings.halcon_bridge_path else None,
                                      "halcon_root": str(settings.halcon_root_path) if settings.halcon_root_path else None,
                                      "halcon_license": str(settings.license_path) if settings.license_path else "HALCON default license discovery",
                                      "errors": errors}, indent=2))
                    return 2 if errors else 0
                if errors:
                    if any("HALCON" in error or "DSM" in error for error in errors):
                        raise HalconSetupError("\n".join(errors))
                    raise RuntimeError("\n".join(errors))
                if args.backend_only:
                    settings = settings.model_copy(update={"frontend_enabled": False})
                if args.desktop_managed and getattr(sys, "frozen", False):
                    from account_setup import ensure_first_account
                    with system_dll_search():
                        if not ensure_first_account():
                            return 1
                with shutdown_signals():
                    return launch_services(settings, args.no_browser)
            except (HalconSetupError, ValueError) as error:
                if not isinstance(error, HalconSetupError) and "HALCON" not in str(error):
                    raise
                if args.check_config or args.backend_only:
                    raise
                from halcon_setup import request_setup
                with system_dll_search():
                    retry = request_setup(settings, str(error))
                if not retry:
                    return 1
                # A failed native runtime is never reused. launch_services has
                # already stopped its owned children before reaching this retry.
                settings = Settings()
    except Exception as error:
        LOG.exception("Launcher failed")
        print(f"Unable to start Lens Inspection: {error}\nCheck your data configuration and data/logs.", file=sys.stderr, flush=True)
        if (isinstance(error, HalconSetupError) or isinstance(error, ValueError) and "HALCON" in str(error)) and not (args and args.check_config):
            show_halcon_setup_error(str(error))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
