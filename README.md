# BV 4CAM — Final Application

This folder is the working source for browser development, native desktop
development, and Windows/Linux installer builds. The original release folder
is unchanged. All app paths are resolved from this checkout, including when
its directory name contains spaces.

## Develop on Linux

Use Python 3.12/3.13 and Node.js 22+ (Rust is needed for desktop preview).

```bash
cd '/media/k/ML-PROJECTS1/BV-4CAM-APPLICATION/Final Application'
./Develop-Linux.sh setup       # once, installs isolated dependencies
./Develop-Linux.sh browser     # Chrome + hot-reload backend/frontend
```

To see the same running application in Chrome **and** a native desktop window:

```bash
./Develop-Linux.sh desktop
```

Run one launcher at a time. Closing the development desktop or pressing Ctrl+C
stops its owned services; it does not kill unrelated servers. Logs are in
`data/logs/development-*.log`. Default URL: <http://127.0.0.1:3000>.
An OS-owned workspace lock rejects a second development/setup session, even on
different ports. Development uses `.next-development`, separately from normal
Next and installer output. This prevents missing image routes/chunks caused by
two compilers overwriting the same build files. After a crash, the OS releases
the lock automatically; there is no stale PID to delete or unrelated process to kill.
Use `python scripts/develop.py --help` for different ports, data directories,
an explicit Node executable, or `--no-browser`.

## Develop on Windows

Install Python 3.12 x64, Node.js 22+, and (for desktop preview) native Rust and
the Windows Tauri build prerequisites. From this folder in PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File .\Develop-Windows.ps1 -Mode setup
powershell -ExecutionPolicy Bypass -File .\Develop-Windows.ps1 -Mode browser
# Or Chrome + desktop:
powershell -ExecutionPolicy Bypass -File .\Develop-Windows.ps1 -Mode desktop
```

Linux desktop compilation requires GTK 3 / WebKitGTK 4.1 development packages.
If missing, see the Linux prerequisites in `.github/workflows/desktop-build.yml`.
This workstation also has an ignored, locally extracted header cache under
`build-cache/linux-dev`; other machines must install their own prerequisites.

## What to edit

| Folder | Purpose |
| --- | --- |
| `FRONTEND/NEW/src` | React/Next UI; hot-reloads in Chrome and the desktop preview |
| `BACKEND/app` | FastAPI routes, services, algorithms and persistence; hot-reloads |
| `DESKTOP/src-tauri/src` | Native Tauri shell; debug builds can attach to local development services |
| `HALCON-EXPORT` | Raw HALCON algorithms, bridge C++ and CMake build instructions |
| `NATIVE/windows-x64`, `NATIVE/linux-x64` | Verified Windows DLL and Linux SO bridge inputs |
| `scripts/build_desktop.py` | Production installer build entry point |
| `.github/workflows/desktop-build.yml` | Native Windows and Linux GitHub builds |
| `data` | Ignored private local settings, accounts, results and licence selection |

Developer desktop preview is windowed and closable, with normal development
shortcuts. **Release builds ignore developer attachment variables** and retain
fullscreen/admin-only exit. Browser routes and backend contracts are unchanged.

## Inference and background image storage

HALCON keeps its dedicated, ordered inference worker. Each completed lens commits
its result and a small queue record before publishing live output. Copying raw
frames, drawing overlays on all four illuminations, PNG encoding and sidecars run
on a separate `bv4cam-image-writer` thread with lower OS scheduling priority
(best effort on Windows/Linux). No decoded image arrays accumulate in the queue.
Overlay PNGs use fast, lossless compression; raw image bytes are unchanged.

The existing Image Filter / Storage controls still select the destination,
positions, classes and quotas. Pending frames reserve quotas immediately, so a
slow disk cannot overfill a quota. Each request freezes its destination, metadata
and inspection result. **Stop storage** stops accepting new frames; accepted
requests finish in the background. An inspection job can complete while image
saving is still catching up. Saved counters reflect completed exports, and
System Messages reports queue completion and failures.

Queue records live in `recording_queue.sqlite3` inside the configured backend
storage directory. Normal shutdown drains the writer; interrupted or failed
requests are retained and retried on backend restart. Keep their source images
available until saving finishes. Clearing history is blocked while recordings
still own those sources. Correct disk/path/source errors shown in System Messages
before restarting to retry failed requests.

The disk-backed queue accepts at most 2,048 outstanding lens sets, including
failed requests. If storage cannot keep up indefinitely, a full queue explicitly
fails the inspection job instead of silently losing selected frames or growing
memory without limit. Inference no longer waits for image export, but the two
workers still share physical CPU, memory and disk bandwidth; identical native
inference timings cannot be guaranteed on a saturated machine. A separate fast
storage drive is useful for sustained recording.

## Accounts and HALCON

An empty local development account store receives `admin` / `admin123`
(Administrator) and `operator` / `operator123` (Operator), matching the requested
release defaults. Existing accounts are never overwritten. These shared passwords
are weak; do not expose this local workstation to an untrusted network.

Set local HALCON installation/licence paths in ignored `data/config.json`, or
use `HALCONROOT` / `HALCON_ROOT` and `HALCON_LICENSE_FILE`. Valid saved selections
in `data/halcon-setup.json` are supported. The local native bridge and raw algorithm
paths are initialized automatically. Normal Chrome/desktop launch first checks
the installation and licence paths. Missing or invalid paths open a native setup
popup. If HALCON reports an expired/rejected licence, the popup reopens to select
a renewed licence. **Save and retry** saves the paths privately and starts a fresh
backend to validate the replacement. Cancel stops startup without opening the UI.

For deliberate UI-only development without a ready licence, use
`./Develop-Linux.sh desktop --ui-only` (or `browser --ui-only`); on Windows add
`-UiOnly` to `Develop-Windows.ps1`. This explicit developer option does not fake
HALCON readiness or enable real inference, and does not weaken release startup.
No dummy inference is substituted. The previously supplied evaluation licence
was identified as expiring on 1 November 2026; select a renewed authorized licence.

No inspection history or licence is copied into the public source/installer.
Your original release's private data remains in its original folder. Back up
and deliberately migrate an existing database if that history is needed here.

## Push and get Windows/Linux applications

This checkout retains its history and the GitHub remote
`git@github.com:kundan-ml/BV-4CAM-APPLICATION.git`.

```bash
git status
git add README.md Develop-Linux.sh Develop-Windows.ps1 scripts DESKTOP BACKEND .github .gitignore .vscode
git commit -m "Add unified browser and desktop development workspace"
git push -u origin HEAD
```

Every branch push triggers **Build unsigned desktop applications** in GitHub
Actions. The independent Windows and Linux jobs validate, test and build native
installers. Download artifacts from that run:

- `BV-4CAM-windows-x64-unsigned`: Windows NSIS `*-setup.exe`.
- `BV-4CAM-linux-x64-unsigned`: Linux `.deb` and `.AppImage`.

GitHub builds do not run licensed HALCON inference or publish public Releases.
Private `data/`, licence files, histories, caches and dependencies stay ignored
and are excluded from installer resources. Only the native bridge is included;
each destination needs the matching HALCON runtime and its own valid licence.

Local installer builds (on the target OS) use
`python scripts/build_desktop.py --target linux` or `--target windows`.
Ubuntu cannot natively produce the Windows installer: the GitHub Windows runner
does that part. For packaging details see [README_RELEASE.md](README_RELEASE.md),
and for production fullscreen behavior see [KIOSK.md](KIOSK.md).

## Verified in this folder — 2 November 2026

- Backend: 214 tests ran, 2 expected skips; all remaining tests passed.
- Native debug shell: 10 tests passed; desktop window opened under an isolated
  display and a normal window-close request stopped its owned development services.
- Frontend page, API proxy, both default account logins and live inspection
  WebSocket connection passed against the running development environment.
- Source/native hash checks and TypeScript checks passed. The original release
  folder was not modified. No commit, push or GitHub build was performed here.
- Actual runtime health reports HALCON `#2042: Feature has expired`; select a
  valid renewed licence before real inspection. No inference success is claimed.
- The existing frontend lockfile install reports 4 dependency vulnerabilities
  (3 high, 1 critical). Versions were not force-upgraded during this workspace
  move. Review `npm audit` and test a separate dependency security update before
  exposing the application beyond a trusted local workstation.

### Image rendering recovery — 3 November 2026

The backend returned valid inspection images while the development frontend's
compiled `/api/image` route was missing and returned an HTML 404 page. The route
was recompiled without rerunning inference or modifying completed results.
All four illumination channels now serve full PNG and thumbnail WebP images.
A read-only Chrome check confirmed `canvas-ready`, visible painted pixels,
71 successful image responses, no failed image requests and no JavaScript errors.
The preview/image-proxy regression checks pass. The separate development output
and workspace session lock prevent managed sessions overwriting the same build
files; those prevention changes take effect on the next launcher start.
