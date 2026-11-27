# Portable Lens Inspection application

The portable launcher starts the FastAPI backend and the existing Next.js
frontend together and opens the UI in your browser. Python and Node are bundled
inside the application; neither needs to be installed on the inspection PC.
The PC still needs a browser, the matching HALCON runtime and a valid HALCON
license. The native bridge and HALCON algorithm remain editable external files.

Build Windows and Linux releases separately on their respective operating
systems. A Windows `.exe` cannot run natively on Linux, and a Linux build cannot
produce a Windows executable. Python, Node, HALCON and the bridge must use the
same architecture. This follows [PyInstaller's native build requirements](https://pyinstaller.org/en/stable/).

## Build on Windows

Install Python and the official Node distribution including npm on the build
PC. Use a clean virtual environment so unrelated development packages are not
included in the executable. From `BACKEND`, run in PowerShell:

```powershell
py -3 -m venv .build-venv
.\.build-venv\Scripts\python.exe -m pip install -r requirements-build.txt
Push-Location ..\FRONTEND\NEW
npm ci
Pop-Location
.\.build-venv\Scripts\python.exe build_portable.py --target windows
```

For an x64 build, the executable is
`dist\portable-windows-x64\LensInspection.exe`. Build from x64 Python and use
x64 Node and HALCON. If the frontend lives elsewhere, pass
`--frontend "C:\path\to\NEW"`. To choose the bundled Node explicitly, pass
`--node "C:\Program Files\nodejs\node.exe"`.

## Build on Linux

Install Python, a C runtime compatible with your target distribution, and Node
including npm on the build PC. From `BACKEND`:

```bash
python3 -m venv .build-venv
.build-venv/bin/python -m pip install -r requirements-build.txt
(cd ../FRONTEND/NEW && npm ci)
.build-venv/bin/python build_portable.py --target linux
```

For x64, the executable is `dist/portable-linux-x64/LensInspection`.
Build on the oldest Linux distribution you intend to support. A binary built
with a newer glibc is not guaranteed to run on an older distribution; see
[PyInstaller's Linux compatibility guidance](https://pyinstaller.org/en/stable/usage.html#making-gnu-linux-apps-forward-compatible).

The build creates a fresh `.next-portable` standalone frontend, adds its public
and static assets, bundles the selected Node executable, and packages Python
with PyInstaller. The regular `.next`/`.next-build` development output is
separate. Build output contains a platform/architecture manifest.

`--skip-frontend` reuses a frontend produced by this builder on the same OS and
architecture. `--algorithm-dir "../HALCON-EXPORT/DSM BV 4Cam"` optionally copies
only `.hdev`, `.hdvp` and `.hdpl` files into the external algorithm folder. It
does not copy HALCON binaries, licenses, `.env` files, image data or history.

## Folder layout on the inspection PC

Copy the executable and keep a writable `data` folder beside it:

```text
LensInspection.exe                    # Windows; LensInspection on Linux
halcon-worker/                        # Required dedicated worker; copy the whole directory
  halcon-worker.exe                   # Windows; halcon-worker on Linux
  _internal/                         # Worker Python runtime; no HALCON SDK/licence bundled
data/
  config.json                         # Machine settings, or use config.env
  halcon/
    lens_halcon_dsm_bridge.dll         # Windows bridge
    liblens_halcon_dsm_bridge.so       # Linux bridge, instead of the DLL
    runtime/                          # Optional local HALCON runtime
    licenses/
      license.dat                     # Your valid runtime license
    algorithms/
      DSM_BV.hdev
      DSM_BV.hdpl
  config/
    status-symbol-legend.json
    tray-layout.json
  ui-preferences.json
  storage/                            # Created for inspection data/history
  logs/                               # Launcher and server logs
```

The builder seeds editable defaults without replacing existing configuration.
Keep `data` when updating the executable and its `halcon-worker` directory. Mutable files are never written into
PyInstaller's temporary extraction directory. The install location must be
writable, or use `--data-dir` to select a writable persistent directory.

Existing dataset catalogs and storage records can contain absolute paths to
their source images. When moving data to another PC or location, keep those
images reachable at their recorded paths or re-import the datasets. Relative
machine configuration paths are portable; existing history paths are not
automatically migrated.

Place the bridge compiled for that platform in `data/halcon`. The default
configuration discovers the matching DLL or `.so` there. Both bridge libraries
implement the existing four-camera inspection API; merely renaming a DLL to
`.so` does not convert it. Rebuild the bridge using the supplied HALCON-EXPORT
source against the HALCON version installed on the target machine.

## JSON or environment configuration

Edit the generated `data/config.json` before production inspection. All relative
paths in machine settings resolve inside `data`, independent of the current
working directory. An example using a runtime kept inside `data/halcon/runtime`:

```json
{
  "app_host": "127.0.0.1",
  "app_port": 8000,
  "frontend_enabled": true,
  "frontend_host": "127.0.0.1",
  "frontend_port": 3000,
  "frontend_open_browser": true,
  "storage_root": "storage",
  "halcon_bridge_lib": "",
  "halcon_root": "halcon/runtime",
  "halcon_license_file": "halcon/licenses/license.dat",
  "dsm_algo_dir": "halcon/algorithms",
  "default_job_delay_ms": 0,
  "auto_create_demo": false
}
```

`halcon_root` can instead be an absolute installed HALCON location. The bridge
also needs the runtime libraries matching its build and the required OS runtime
dependencies. Supply runtime files and the license according to your HALCON
installation. The executable does not include a HALCON installation or license.

Alternatively, put the same settings in `data/config.env` or `data/.env` using
uppercase names:

```dotenv
APP_HOST=127.0.0.1
APP_PORT=8000
FRONTEND_ENABLED=true
FRONTEND_HOST=127.0.0.1
FRONTEND_PORT=3000
FRONTEND_OPEN_BROWSER=true
STORAGE_ROOT=storage
HALCON_BRIDGE_LIB=
HALCON_ROOT=halcon/runtime
HALCON_LICENSE_FILE=halcon/licenses/license.dat
DSM_ALGO_DIR=halcon/algorithms
DEFAULT_JOB_DELAY_MS=0
AUTO_CREATE_DEMO=false
```

OS environment variables override the env file; the env file overrides JSON;
JSON overrides built-in defaults. JSON accepts lowercase or uppercase setting
names. Restart the launcher after changing machine settings. Frontend API,
authentication, image proxy and live WebSocket addresses are derived from the
backend settings at runtime, so changing ports does not require rebuilding the UI.

## Run and troubleshoot

On Windows, double-click `LensInspection.exe` or run:

```powershell
.\LensInspection.exe --check-config
.\LensInspection.exe
```

On Linux:

```bash
chmod +x ./LensInspection
./LensInspection --check-config
./LensInspection
```

The browser opens at `http://127.0.0.1:3000` with the defaults above. Use
`--no-browser` for an unattended/headless launch, or change the JSON setting.
Use Ctrl+C for a clean shutdown of both servers. Keep the console open while
inspecting: closing a Windows console can forcibly terminate its processes.
Each loaded frontend tab keeps both servers running. Closing the last tab stops
both after a 10-second grace period; refreshing or reopening during that period
cancels shutdown. Before any browser tab connects, servers remain available for
manual opening, including with `--no-browser`.

`--data-dir "/path/to/machine-data"` selects another persistent data folder.
`--config "/path/to/config.json"` selects a JSON file explicitly. Configuration
validation checks settings and paths; actual inference additionally requires a
working HALCON bridge, its compatible runtime, algorithm and license. Logs are
kept in the selected data directory.

The launcher uses one backend worker, preserving synchronized four-channel
inspection and the existing native algorithm cache. Ports are checked before
startup; stop another application using a configured port or choose different
ports. The default bind addresses serve only the local PC. For network access,
configure bind addresses and CORS origins for your deployment.

One-file mode is the default and produces the requested single executable.
It extracts the bundled frontend and runtimes at launch. To reduce repeated
startup extraction, use `build_portable.py --onedir`; this still has one launcher
but you must copy its complete `LensInspection` output folder, including
`_internal`, alongside `data`. Existing machine data is preserved when rebuilding
either format. PyInstaller explains the
[startup behavior of one-file bundles](https://pyinstaller.org/en/stable/operating-mode.html#how-the-one-file-program-works).

Windows output must be verified on a Windows machine with its own HALCON DLL
and runtime. Linux launcher checks do not validate Windows native dependencies
or prove inspection accuracy; run a known four-camera sample on each target PC.
