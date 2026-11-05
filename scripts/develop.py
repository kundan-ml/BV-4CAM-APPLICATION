#!/usr/bin/env python3
"""One local environment for hot-reload Chrome and native desktop development."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import venv
import webbrowser
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "BACKEND"
FRONTEND = ROOT / "FRONTEND/NEW"
DESKTOP = ROOT / "DESKTOP"
CACHE = ROOT / "build-cache/development"


class WorkspaceSession:
    """An OS-owned lock prevents two compilers corrupting one Next workspace.

    The OS releases the lock after a crash; the persistent file is not a PID
    or stale marker. Verified old servers stop before a replacement takes it.
    """

    def __init__(self, path: Path):
        self.path = path
        self.stream = None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        stream = self.path.open("a+b")
        try:
            if os.name == "nt":
                import msvcrt

                stream.seek(0, os.SEEK_END)
                if stream.tell() == 0:
                    stream.write(b"\0")
                    stream.flush()
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            stream.close()
            raise RuntimeError(
                "This workspace already has a running development/setup session. "
                "Wait for setup/cleanup to finish, or stop it with Ctrl+C. "
                "Different ports do not isolate its build files. "
                "No existing service was stopped."
            ) from error
        self.stream = stream

    def close(self) -> None:
        stream, self.stream = self.stream, None
        if stream is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        finally:
            stream.close()


def python_executable() -> Path:
    return CACHE / ("venv/Scripts/python.exe" if os.name == "nt" else "venv/bin/python")


def choose_node(explicit: str | None = None) -> Path:
    candidates = [explicit, shutil.which("node")]
    for value in (os.environ.get("HALCON_ROOT"), os.environ.get("HALCONROOT")):
        if value:
            candidates.append(str(Path(value) / "HDevelopEVOWeb/node"))
    # Optional local vendor runtime discovery; no workstation path is embedded.
    runtimes = ROOT.parent.parent / "HALCON/MVTec"
    if runtimes.is_dir():
        candidates.extend(
            str(p / "HDevelopEVOWeb/node")
            for p in sorted(runtimes.iterdir(), reverse=True)
        )
    for value in candidates:
        if not value or not Path(value).is_file():
            continue
        candidate = Path(value).resolve()
        version = subprocess.run(
            [str(candidate), "-p", "process.versions.node"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        if int(version.split(".")[0]) >= 22:
            return candidate
        if explicit:
            break
    raise ValueError("Install Node.js 22+ or pass --node /absolute/path/to/node.")


def npm_command(node: Path) -> list[str]:
    options = [
        node.parent / "node_modules/npm/bin/npm-cli.js",
        node.parent.parent / "lib/node_modules/npm/bin/npm-cli.js",
    ]
    found = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if found:
        executable = Path(found).resolve()
        options.extend(
            [executable, executable.parent / "node_modules/npm/bin/npm-cli.js"]
        )
    for path in options:
        if path.is_file() and path.suffix == ".js":
            return [str(node), str(path)]
    raise ValueError("npm-cli.js is missing; install Node.js with npm.")


def read_object(path: Path) -> dict:
    if not path.is_file():
        return {}
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise TypeError(f"Expected a JSON object: {path}")
    return value


def seed_file(source: Path, target: Path) -> None:
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as output, source.open("rb") as original:
            shutil.copyfileobj(original, output)


def initialize_data(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    if not (directory / "config.json").exists():
        defaults = read_object(BACKEND / "packaging/config.example.json")
        platform_folder, library = (
            ("windows-x64", "lens_halcon_dsm_bridge.dll")
            if os.name == "nt"
            else ("linux-x64", "liblens_halcon_dsm_bridge.so")
        )
        defaults.update(
            halcon_bridge_lib=str(ROOT / "NATIVE" / platform_folder / library),
            dsm_algo_dir=str(ROOT / "HALCON-EXPORT/DSM BV 4Cam"),
            frontend_open_browser=False,
        )
        with (directory / "config.json").open("x", encoding="utf-8") as output:
            json.dump(defaults, output, indent=2)
    seed_file(
        FRONTEND / "config/ui-preferences.json", directory / "ui-preferences.json"
    )
    for name in ("tray-layout.json", "status-symbol-legend.json", "ml-inspection.json", "classification-inspection.json"):
        seed_file(BACKEND / "config" / name, directory / "config" / name)


def development_environment(
    directory: Path,
    node: Path,
    backend_port: int,
    frontend_port: int,
    selected_setup: dict[str, str] | None = None,
) -> dict[str, str]:
    env = os.environ.copy()
    settings = read_object(directory / "config.json")
    saved = read_object(directory / "halcon-setup.json")
    selected = selected_setup or {}
    runtime = (
        selected.get("halcon_root")
        or env.get("HALCON_ROOT")
        or env.get("HALCONROOT")
        or saved.get("halcon_root")
        or settings.get("halcon_root", "")
    )
    if runtime:
        runtime_path = Path(os.path.expandvars(str(runtime))).expanduser()
        runtime_path = (
            runtime_path if runtime_path.is_absolute() else directory / runtime_path
        )
        env.update(HALCON_ROOT=str(runtime_path), HALCONROOT=str(runtime_path))
        arch = "x64-win64" if os.name == "nt" else "x64-linux"
        env["HALCONARCH"] = str(
            selected.get("halcon_arch") or settings.get("halcon_arch") or arch
        )
        runtime_libraries = (
            runtime_path / ("bin" if os.name == "nt" else "lib") / env["HALCONARCH"]
        )
        key = "PATH" if os.name == "nt" else "LD_LIBRARY_PATH"
        env[key] = str(runtime_libraries) + os.pathsep + env.get(key, "")
    licence = (
        selected.get("halcon_license_file")
        or env.get("HALCON_LICENSE_FILE")
        or saved.get("halcon_license_file")
        or settings.get("halcon_license_file", "")
    )
    if licence:
        path = Path(str(licence)).expanduser()
        env["HALCON_LICENSE_FILE"] = str(
            path if path.is_absolute() else directory / path
        )
    temporary = directory / "tmp"
    temporary.mkdir(exist_ok=True)
    env.update(
        LENS_DATA_DIR=str(directory),
        LENS_CONFIG_FILE=str(directory / "config.json"),
        APP_HOST="127.0.0.1",
        APP_PORT=str(backend_port),
        FRONTEND_HOST="127.0.0.1",
        FRONTEND_PORT=str(frontend_port),
        FRONTEND_ENABLED="false",
        LENS_DESKTOP_MANAGED="0",
        CORS_ORIGINS=f"http://127.0.0.1:{frontend_port},http://localhost:{frontend_port}",
        BACKEND_API_URL=f"http://127.0.0.1:{backend_port}/api/v1",
        NEXT_PUBLIC_API_URL=f"http://127.0.0.1:{backend_port}/api/v1",
        LENS_BACKEND_WS_URL=f"ws://127.0.0.1:{backend_port}/api/v1",
        LENS_UI_CONFIG_FILE=str(directory / "ui-preferences.json"),
        LENS_BROWSER_LIFECYCLE="0",
        NEXT_TELEMETRY_DISABLED="1",
        NEXT_DIST_DIR=".next-development",
        TMPDIR=str(temporary),
        TEMP=str(temporary),
        TMP=str(temporary),
        PIP_CACHE_DIR=str(ROOT / "build-cache/pip"),
        npm_config_cache=str(ROOT / "build-cache/npm"),
        CARGO_TARGET_DIR=str(ROOT / "build-cache/cargo-development"),
    )
    for key in (
        "LENS_MANAGED_CHILD",
        "LENS_LAUNCHER_CONTROL",
        "LENS_DESKTOP_READY_FILE",
        "LENS_PORTABLE_BUILD",
        "LENS_ENV_FILE",
        "LENS_DESKTOP_DEV_URL",
        "LENS_DESKTOP_DEV_BACKEND_PORT",
    ):
        env.pop(key, None)
    env["PATH"] = str(node.parent) + os.pathsep + env.get("PATH", "")
    # Optional locally extracted Linux dev headers, never distributed or required by CI.
    sysroot = ROOT / "build-cache/linux-dev/sysroot/usr"
    if os.name != "nt" and sysroot.is_dir():
        env["PKG_CONFIG_PATH"] = os.pathsep.join(
            [
                str(sysroot / "lib/x86_64-linux-gnu/pkgconfig"),
                str(sysroot / "share/pkgconfig"),
                env.get("PKG_CONFIG_PATH", ""),
            ]
        )
        for key, folder in (
            ("LIBRARY_PATH", "lib/x86_64-linux-gnu"),
            ("C_INCLUDE_PATH", "include"),
            ("CPLUS_INCLUDE_PATH", "include"),
        ):
            env[key] = str(sysroot / folder) + os.pathsep + env.get(key, "")
    return env


def assert_free_port(port: int) -> None:
    with socket.socket() as listener:
        if os.name != "nt":
            # Closed HTTP connections may remain in TIME_WAIT after Ctrl+C.
            # Match Node/Uvicorn's reusable bind without allowing an active
            # listener to be displaced (SO_REUSEPORT is deliberately not set).
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind(("127.0.0.1", port))
        except OSError as error:
            raise ValueError(
                f"Port {port} is busy. Stop your existing development session or choose different --backend-port/--frontend-port values. No unrelated service was stopped."
            ) from error


def wait_ready(url: str, process: subprocess.Popen, timeout: float = 180) -> dict:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(
                f"Service exited ({process.returncode}) before ready: {url}. See data/logs/development-*.log."
            )
        try:
            with opener.open(url, timeout=1) as response:
                if response.status == 200:
                    return (
                        json.load(response)
                        if "application/json"
                        in response.headers.get("Content-Type", "")
                        else {}
                    )
        except (OSError, urllib.error.URLError, ValueError):
            pass
        time.sleep(0.15)
    raise TimeoutError(f"Timed out starting {url}. See data/logs/development-*.log.")


def open_chrome(url: str) -> None:
    candidates = [
        shutil.which(name)
        for name in (
            "google-chrome",
            "google-chrome-stable",
            "chromium",
            "chromium-browser",
        )
    ]
    if os.name == "nt":
        candidates.extend(
            str(Path(os.environ.get(key, "")) / "Google/Chrome/Application/chrome.exe")
            for key in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")
        )
    executable = next(
        (str(path) for path in candidates if path and Path(path).is_file()), None
    )
    if executable:
        subprocess.Popen(
            [executable, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
    else:
        webbrowser.open(url)


def configure_halcon(
    python: Path, env: dict[str, str], reason: str = ""
) -> dict[str, str] | None:
    result = subprocess.run(
        [str(python), str(BACKEND / "configure_halcon.py"), "--reason", reason],
        cwd=BACKEND,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if result.returncode == 2:
        return None
    if result.returncode:
        raise RuntimeError(
            result.stderr.strip()
            or "HALCON setup could not open. For UI-only development use --ui-only."
        )
    selection = json.loads(result.stdout)
    if isinstance(selection, dict) and selection.get("inspection_model_type") == "ml":
        return selection
    if not isinstance(selection, dict) or not all(
        isinstance(selection.get(key), str) and selection[key]
        for key in ("halcon_root", "halcon_license_file")
    ):
        raise ValueError("HALCON setup did not return valid installation/licence paths")
    return selection


def start_halcon_backend(
    start: Callable[[], subprocess.Popen],
    prompt: Callable[[str], bool],
    health_url: str,
    *,
    ui_only: bool = False,
) -> subprocess.Popen | None:
    """Each repair gets a fresh native runtime process, never a cached bridge."""
    while True:
        backend = start()
        health = wait_ready(health_url, backend)
        if health.get("inspection_model_type") == "ml":
            if health.get("inspection_ready"):
                return backend
            stop_owned(backend)
            raise RuntimeError(str(health.get("inspection_error") or "ML runtime is not configured"))
        if health.get("halcon_ready") is True:
            return backend
        reason = str(health.get("halcon_error") or "HALCON runtime is not ready.")
        if ui_only:
            print(
                f"UI-only preview: {reason}. Real inference is unavailable.", flush=True
            )
            return backend
        stop_owned(backend)
        if not prompt(reason):
            return None


def stop_owned(process: subprocess.Popen) -> None:
    if os.name == "nt":
        if process.poll() is not None:
            return
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            return
    try:
        process.wait(timeout=15)
    except subprocess.TimeoutExpired:
        if os.name != "nt":
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        process.wait(timeout=5)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "mode",
        choices=("setup", "browser", "desktop", "check"),
        nargs="?",
        default="browser",
    )
    parser.add_argument("--node", help="Node.js 22+ executable")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    parser.add_argument("--backend-port", type=int, default=8000)
    parser.add_argument("--frontend-port", type=int, default=3000)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--no-reload", action="store_true")
    parser.add_argument(
        "--ui-only",
        action="store_true",
        help="Explicitly preview UI without requiring a ready HALCON runtime",
    )
    args = parser.parse_args()
    processes: list[subprocess.Popen] = []
    logs = []
    session = None
    try:
        if args.backend_port == args.frontend_port or not all(
            1 <= port <= 65535 for port in (args.backend_port, args.frontend_port)
        ):
            raise ValueError("Choose two different ports between 1 and 65535.")
        if args.mode != "check":
            restart_guard = None
            try:
                if args.mode in {"browser", "desktop"}:
                    # Two simultaneous clicks must not stop each other's new
                    # launchers before either owns the workspace compiler lock.
                    restart_guard = WorkspaceSession(CACHE / "restart.lock")
                    restart_guard.acquire()
                    from development_processes import stop_previous_development

                    stop_previous_development(ROOT)
                session = WorkspaceSession(CACHE / "session.lock")
                session.acquire()
            finally:
                if restart_guard:
                    restart_guard.close()
        directory = args.data_dir.expanduser().resolve()
        node = choose_node(args.node)
        npm = npm_command(node)
        initialize_data(directory)
        env = development_environment(
            directory, node, args.backend_port, args.frontend_port
        )
        python = python_executable()
        if args.mode == "setup":
            if sys.version_info[:2] not in {(3, 12), (3, 13)}:
                raise ValueError(
                    "Create the environment using 64-bit Python 3.12 or 3.13."
                )
            if not python.is_file():
                venv.create(CACHE / "venv", with_pip=True)
            subprocess.run(
                [
                    str(python),
                    "-m",
                    "pip",
                    "install",
                    "-r",
                    str(BACKEND / "requirements-dev.txt"),
                ],
                env=env,
                check=True,
            )
            for folder in (FRONTEND, DESKTOP):
                subprocess.run([*npm, "ci"], cwd=folder, env=env, check=True)
            print(
                "Setup complete. Run Develop-Linux.sh browser/desktop or Develop-Windows.ps1 -Mode browser/desktop."
            )
            return 0
        if (
            not python.is_file()
            or not (FRONTEND / "node_modules/next/dist/bin/next").is_file()
        ):
            raise ValueError(
                "Run python scripts/develop.py setup first (once per checkout)."
            )
        if args.mode == "check":
            subprocess.run(
                [str(python), str(ROOT / "scripts/check_release.py")],
                env=env,
                check=True,
            )
            print(
                f"Source: {ROOT}\nPython: {python}\nNode: {node}\nData: {directory}\nRuntime: {env.get('HALCONROOT') or 'Configure data/config.json'}"
            )
            return 0
        for port in (args.backend_port, args.frontend_port):
            assert_free_port(port)

        def setup_runtime(reason: str = "") -> bool:
            nonlocal env
            selected = configure_halcon(python, env, reason)
            if selected is None:
                return False
            env = development_environment(
                directory, node, args.backend_port, args.frontend_port, selected
            )
            return True

        if not args.ui_only and not setup_runtime():
            print("HALCON setup cancelled. No application services were started.")
            return 0
        subprocess.run(
            [
                str(python),
                "-c",
                "from account_setup import ensure_first_account; ensure_first_account()",
            ],
            cwd=BACKEND,
            env=env,
            check=True,
        )

        def spawn(command: list[str], cwd: Path, name: str) -> subprocess.Popen:
            log_path = directory / "logs" / f"development-{name}.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            output = log_path.open("w", encoding="utf-8")
            logs.append(output)
            process = subprocess.Popen(
                command,
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                start_new_session=os.name != "nt",
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP
                if os.name == "nt"
                else 0,
            )
            processes.append(process)
            return process

        backend_command = [
            str(python),
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(args.backend_port),
        ]
        if not args.no_reload:
            backend_command += ["--reload", "--reload-dir", str(BACKEND / "app")]
        backend = start_halcon_backend(
            lambda: spawn(backend_command, BACKEND, "backend"),
            setup_runtime,
            f"http://127.0.0.1:{args.backend_port}/api/v1/health",
            ui_only=args.ui_only,
        )
        if backend is None:
            print("HALCON setup cancelled. Application startup stopped.")
            return 0
        frontend = spawn(
            [
                str(node),
                str(FRONTEND / "node_modules/next/dist/bin/next"),
                "dev",
                "--hostname",
                "127.0.0.1",
                "--port",
                str(args.frontend_port),
            ],
            FRONTEND,
            "frontend",
        )
        url = f"http://127.0.0.1:{args.frontend_port}"
        wait_ready(url, frontend)
        print(
            f"\nDevelopment ready: {url}\nData: {directory}\nLogs: {directory / 'logs'}\nEdit FRONTEND/NEW or BACKEND/app: changes reload automatically.\nCtrl+C stops only this session's services.",
            flush=True,
        )
        if not args.no_browser:
            open_chrome(url)
        desktop = None
        if args.mode == "desktop":
            if not shutil.which("cargo"):
                raise ValueError(
                    "Install Rust and the Tauri platform prerequisites to preview the native desktop."
                )
            env.update(
                LENS_DESKTOP_DEV_URL=url,
                LENS_DESKTOP_DEV_BACKEND_PORT=str(args.backend_port),
            )
            configuration = read_object(DESKTOP / "src-tauri/tauri.dev.conf.json")
            configuration.pop("$schema", None)
            configuration["build"]["devUrl"] = url
            desktop = spawn(
                [
                    *npm,
                    "run",
                    "tauri",
                    "--",
                    "dev",
                    "--config",
                    json.dumps(configuration),
                ],
                DESKTOP,
                "desktop",
            )
            print(
                "Compiling the debug desktop; follow data/logs/development-desktop.log. Closing its window stops this development session.",
                flush=True,
            )
        while True:
            if desktop and desktop.poll() is not None:
                if desktop.returncode:
                    raise RuntimeError(
                        f"Desktop preview failed ({desktop.returncode}); check development-desktop.log and platform prerequisites."
                    )
                return 0
            if any(process.poll() is not None for process in (backend, frontend)):
                raise RuntimeError(
                    "A development service stopped. Check the development logs."
                )
            time.sleep(0.25)
    except KeyboardInterrupt:
        return 0
    except (
        OSError,
        TypeError,
        ValueError,
        RuntimeError,
        subprocess.CalledProcessError,
    ) as error:
        print(f"DEVELOPMENT: {error}", file=sys.stderr)
        return 1
    finally:
        for process in reversed(processes):
            stop_owned(process)
        for output in logs:
            output.close()
        if session:
            session.close()


if __name__ == "__main__":
    raise SystemExit(main())
