# BV-4CAM desktop release

For private GitHub builds that include model weights and offline Python/ML
setup, see the [offline deployment guide](OFFLINE_DEPLOYMENT.md).

Release workspace: **15 October 2026**. Includes source and verified existing
Windows/Linux HALCON bridge inputs. For the completed local Linux builds, launch
instructions and test results, see [README_LINUX.md](README_LINUX.md) and
[VALIDATION.md](VALIDATION.md). A Windows bridge DLL is not a Windows application
installer; that application still needs a native Windows build and validation.

## What this folder contains

| Folder | Purpose |
| --- | --- |
| `FRONTEND/NEW` | Existing Next.js UI, routes and server-side API proxies |
| `BACKEND` | Existing FastAPI service, native adapter and portable service builder |
| `DESKTOP` | Tauri desktop shell; starts and owns the packaged local service |
| `HALCON-EXPORT` | Bridge C++/CMake source and the two algorithm procedure files |
| `NATIVE/windows-x64` | Existing real Windows x64 bridge DLL |
| `NATIVE/linux-x64` | Existing real Linux x64 bridge SO |
| `scripts` | Native build orchestration and read-only release checks |
| `data` | Private local deployment material; never a GitHub/CI source input |

The packaged service retains the production Next server, bundled native Node,
FastAPI and existing contracts. It is not a static-site export. Tauri launches
that service, waits for its ready-file handshake, and displays the local UI.
Closing the desktop application ends the child services it owns.
The native webview fits the dashboard to the current display, without changing
the saved layout JSON or applying a CSS transform to interactive canvases.
The frontend loopback port is saved privately to preserve browser-local canvas
state across restarts. Existing processes are never taken over.

Only immutable public defaults, algorithm files and the matching bridge are
seeded into an initially empty writable data directory. Existing data/config
files are not overwritten. Back up deployment data before any upgrade.

## 1. Check the release inputs

From this folder:

```sh
python scripts/check_release.py
```

This verifies source files, SHA-256 checksums, platform binary headers and
licence classification without loading HALCON or printing licence contents.
The supplied evaluation file remains private and is not selected for production.

## 2. Prepare the build machine

Build Windows on Windows x64 and Linux on Linux x64. Cross-compilation is not
supported by the Python/Next/native bridge packaging chain.

Shared requirements: **Python 3.12 or 3.13 x64**, **Node.js 22+ x64 with npm**,
and **stable native Rust**. The script creates an isolated Python build
environment under `build-cache` by default. Keep several GB of free space;
production Next, Python and Node resources are packaged into a one-file sidecar.
Temporary work is directed to this release folder's `build-cache/tmp`.

Windows additionally requires Microsoft C++ Build Tools with the Windows SDK
for the Rust MSVC toolchain, and WebView2. The already supplied HALCON bridge
means the HALCON development SDK is not needed unless rebuilding the bridge.
See [Tauri prerequisites](https://v2.tauri.app/start/prerequisites/) for the
authorized prerequisite installers and current platform requirements.

Ubuntu 22.04 build prerequisites:

```sh
sudo apt-get update
sudo apt-get install -y libwebkit2gtk-4.1-dev build-essential curl wget file libxdo-dev libssl-dev libayatana-appindicator3-dev librsvg2-dev patchelf
```

These are build prerequisites, not a HALCON runtime installation. The supplied
Linux bridge requires glibc **2.35+** and **GLIBCXX_3.4.26+**. Builds and testing
on older distributions require a separately qualified compatible bridge.

## 3. Build the desktop application

Windows, from PowerShell:

```powershell
py -3.12 scripts/build_desktop.py --target windows
```

Linux:

```sh
python3.12 scripts/build_desktop.py --target linux
```

The script installs isolated Python requirements and runs `npm ci` for both
projects, builds the production frontend, packages the native service with
PyInstaller, stages strict allowlisted resources, and builds Tauri installers.
It replaces only generated staging files, never private deployment data.

Output directory: `DESKTOP/src-tauri/target/release/bundle`.
Windows produces an **unsigned NSIS setup EXE**. Linux produces **DEB and
AppImage** packages. A code-signing certificate and platform acceptance testing
are separate production release tasks; unsigned packages may trigger OS warnings.

To build/stage the full service while deliberately skipping Tauri compilation:

```sh
python scripts/build_desktop.py --prepare-only
```

From `DESKTOP`, the equivalent explicit command is `npm run desktop:prepare`.
Do not name this script `prepare`: npm runs that lifecycle automatically during
`npm ci`, which would recursively reinstall tooling and restart the build.

This still needs native Python, Node, Rust and the application build
dependencies, but not WebKit/MSVC compilation for the Tauri shell. It does not
produce a finished installer.

To compile the native desktop shell but skip DEB/AppImage/NSIS installer work:

```sh
python scripts/build_desktop.py --no-bundle
```

This mode does require the native Tauri compiler/system prerequisites. Its
output is under `DESKTOP/src-tauri/target/release`; it is not an installed or
self-contained one-file desktop distribution by itself.

Useful repeat-build options:

```sh
python scripts/build_desktop.py --skip-dependencies --skip-frontend
python scripts/check_release.py --prepared --platform linux
```

`--skip-dependencies` uses the **invoking Python** and requires its build
dependencies plus both existing `npm ci` installs. If the first build used the
automatic isolated environment, run this option with that environment's
`build-cache/venv/<platform>/bin/python` (Linux) or `Scripts/python.exe`
(Windows). `--skip-frontend` accepts only a previous native portable Next build;
the portable builder rejects another platform's build cache.

## 4. Build both platforms using GitHub Actions

1. Intended destination: `https://github.com/kundan-ml/BV-4CAM-APPLICATION`.
   Confirm that the repository is private and contains this release folder's
   contents at repository root. Review `.gitignore` before adding files. Do not upload the
   whole private folder as a ZIP, and never force-add the `data` folder.
2. Include both `NATIVE` bridge inputs, the native manifest, source files,
   package lockfiles, and `.github/workflows/desktop-build.yml`.
3. In GitHub, open **Actions > Build unsigned desktop applications > Run
   workflow**, or push to `main` / a `release/**` branch. The workflow uses separate Windows 2022 and Ubuntu 22.04
   hosted runners with Python 3.12, Node 22 and native stable Rust.
4. Download the two Actions artifacts when their jobs pass. They contain only
   the explicit installer/package outputs, not a repository or private data
   archive. No public GitHub Release is published automatically.
5. Install/test each package on its actual target machine with matching HALCON
   runtime and a valid licence. CI does not execute native inspection or
   validate a HALCON entitlement.

No GitHub push, remote repository creation, workflow execution or public
publication is performed by these local scripts. A repository owner must do
those steps explicitly. Current action usage is documented by the official
[checkout](https://github.com/actions/checkout),
[setup-python](https://github.com/actions/setup-python),
[setup-node](https://github.com/actions/setup-node) and
[upload-artifact](https://github.com/actions/upload-artifact) projects.

## 5. Configure the deployment machine

Install **HALCON 26.05 Progress** for the correct platform using an authorized
runtime installation and entitlement. HALCON itself is not redistributed in
these packages. See `NATIVE/README.md` and `NATIVE_MANIFEST.json` for dependencies.

Configure the application's writable `data/config.json`:

```json
{
  "halcon_root": "/actual/installation/HALCON-26.05-Progress",
  "halcon_license_file": "halcon/licenses/license.dat",
  "dsm_algo_dir": "halcon/algorithms"
}
```

Merge these fields into the generated configuration rather than replacing the
whole file. On Windows use its actual installation directory, for example
`D:/MVTec/HALCON-26.05-Progress`. Preserve the platform's generated
`halcon_bridge_lib` and `halcon_arch` values. Keep API/frontend bindings on
loopback for the desktop application.

Place the deployment machine's valid production RT licence at
`data/halcon/licenses/license.dat`, or configure an authorized licence server
using the vendor's supported setup. No production RT licence was supplied.
The privately retained evaluation file expires **1 November 2026**; it is not a
production runtime licence and is never packaged or automatically selected.

The shell's actual writable data folder is reported by the desktop/service
log. Use that path for configuration and provisioning. Do not edit the
read-only installed resources or assume that a system installation directory
is writable. Restart the application after changing native runtime settings.

## 6. Initial accounts and optional Superuser provisioning

The packaged desktop initializes an entirely empty account store with the
requested `admin` / `admin123` (Administrator) and `operator` / `operator123`
(Operator) accounts, without terminal commands. Existing accounts, including
disabled accounts, prevent factory seeding; no passwords are reset on upgrade.
These passwords are weak, shared deployment defaults, not appropriate for an
untrusted workstation. Ordinary UI signup retains its strong-password policy.
The desktop starts logged out and exits only via the verified admin Exit action.
See [KIOSK.md](KIOSK.md) for application/OS kiosk boundaries.

Optional Superuser provisioning remains available. Close the application before
local provisioning. Use the prepared native service and the same absolute writable
data directory used by the installed application. Passwords are prompted
interactively; never place them in a command line or workflow.

Windows, from this source/build folder:

```powershell
& .\DESKTOP\src-tauri\binaries\lens-service-x86_64-pc-windows-msvc.exe --data-dir 'D:\BV4CAM-Data' --provision-user 'site-superuser' --provision-role Superuser
```

Linux:

```sh
./DESKTOP/src-tauri/binaries/lens-service-x86_64-unknown-linux-gnu --data-dir /absolute/BV4CAM-Data --provision-user site-superuser --provision-role Superuser
```

Use `--provision-role Administrator` to create a normal administrator instead.
Only **Superuser** receives UI adjustment controls. Administrator retains the
existing permitted operational/administrative actions but not those controls.
Provisioning does not overwrite an existing account. Protect local filesystem
access: anyone allowed to modify the application's user database/configuration
is trusted by the local deployment model.

## 7. Handover checks

- Verify the installer launches one desktop window and its owned local
  frontend/backend; closing it must stop those child processes.
- Validate login roles, upload and direct local dataset loading, sequential
  four-illumination inference, storage, image previews and live synchronization.
- Confirm actual HALCON health/version/licence and inspect a known reference
  lens. A successful build or path check alone does not prove inference works.
- Exercise 720p, 1080p and 1440p at 100%, 125% and 150% OS scaling. The UI's
  effective CSS viewport changes with scaling, so verify fitting/readability
  rather than asserting physical pixel-identical rendering across monitors.
- Preserve inspection/history/config data through an upgrade, test both light
  and dark modes, and check the permissions for Superuser/Administrator/Operator.
- Run `python scripts/check_release.py --prepared --platform <linux-or-windows>`
  before packaging. Use `--artifact-dir` for output path/archive checks. Opaque
  installer contents rely on the strict pre-bundle resource allowlist; the
  checker does not claim to decrypt or fully audit arbitrary executable files.

Hardware commissioning, runtime licence entitlement, code signing and target
machine acceptance remain explicit handover requirements, not outcomes claimed
by a successful CI build.

For a generated Tauri `bundle` directory, add `--bundles-only` to the artifact
check so it validates the finished installer files rather than `.AppDir`/NSIS
build intermediates. Leave that flag off when auditing a clean distributable
directory or archive; never distribute the local runnable folder's private
runtime `data` tree.
