# Windows export: build once, launch with one executable

For repeat builds that keep only `EXPORT\Latest`, use `-LatestExport` and see
[BUILD_COMMANDS.md](BUILD_COMMANDS.md). Older exports are moved outside EXPORT
to `.build-cache\export-archive`. Local `.dat` licenses in
`RELEASE\data\halcon\licenses` are included in this latest-only runnable export.
At runtime, a single `.dat` in `data\halcon\licenses` is discovered automatically
when no explicit license path is configured; `license.dat` takes precedence
among local files. HALCON_LICENSE_FILE overrides local discovery.

This export contains the existing frontend, backend, HALCON bridge C++ source,
and DSM HALCON algorithm source. The Windows build script compiles the bridge,
builds the frontend, and packages the two servers with Python and Node inside
`RELEASE\LensInspection.exe`. Running that executable opens the application in
your browser; this is not a new native desktop UI.

Build and test on a Windows x64 PC. Linux `.so` files, virtual environments,
`node_modules`, and Linux executables cannot be reused for the Windows build.
HALCON installers, vendor runtime binaries, licenses, inspection images, private
environment credentials, and existing inspection databases/history are
deliberately not exported. Existing application default-user behavior is
unchanged; review and change default credentials before a production deployment.

## Transfer builds and dynamic paths

The builder now reads HALCONROOT (or HALCON_ROOT) from the current PC environment;
-HalconRoot remains an optional build-only override. HALCON_LICENSE_FILE is
optional when the installed HALCON uses its normal licensing; -LicenseFile is
still accepted for a build-only license override. Neither vendor path is written
into RELEASE/data/config.json. The receiving PC supplies its own HALCON environment.

Bridge, algorithm, preferences, storage and logs use paths relative to the EXE's
data folder. Runtime path values also expand environment variables. Copy the
whole application folder to any writable drive/folder; no build-PC paths are needed.

Every successful build creates EXPORT/LensInspection-Windows-x64 (or a new dated
folder if that export already exists), its transfer ZIP/checksum, and a clean
source ZIP/checksum. The transfer includes Application, Source, startup/config
checks and a PowerShell real-inference test. Supply -SampleDir with a real
#1/#2/#3/#4 TIFF folder to include one complete test sample. License files and
HALCON vendor runtime are not bundled. Existing release users/history are preserved
locally; transfer exports start with fresh users/history and preserve UI preferences,
ports, tray configuration and defect legend. See the transfer README.md.

Example with HALCON environment already configured:

```powershell
.\Build-Windows.ps1 -PythonExe 'C:\Python313\python.exe' -SampleDir 'D:\InspectionSamples'
```

## 1. Copy and extract the complete export

Extract to a writable directory, for example `D:\KUNDAN\OAKLIN-EXPORT`:

```text
OAKLIN-EXPORT/
  README_WINDOWS.md
  Build-Windows.ps1
  Build-Windows.cmd
  BACKEND/
    app/
    portable.py
    build_portable.py
    requirements-build.txt
    packaging/
  FRONTEND/
    NEW/
      src/
      package.json
      package-lock.json
      config/ui-preferences.json
  HALCON-EXPORT/
    CMakeLists.txt
    include/
    src/
    DSM BV 4Cam/
      DSM_BV.hdev
      DSM_BV.hdpl
```

After extraction, open the folder containing `Build-Windows.ps1`; if the ZIP
created another nested folder, rename/move that folder to the example location.
Do not move just the PowerShell script: it uses these sibling folders. Keep a
backup of any existing working installation and its `data` folder separately.
If a ZIP checksum or export manifest accompanies your transfer, verify it before
building. PowerShell's `Get-FileHash 'D:\Downloads\your-export.zip' -Algorithm SHA256`
must match the supplied checksum for that same ZIP.

## 2. Install prerequisites on the build PC

Use Windows 10/11 x64 or Windows Server 2019 x64, with a browser and sufficient
free space for the selected HALCON installation, compiler tools, dependency
downloads, and temporary packaging output. Installer disk estimates are more
reliable than assuming the final executable's size is the required build space.

1. **HALCON 26.05 Progress x64:** install the development components, including
   C++ headers/libraries and HDevEngine. Use the actual HALCON installation
   directory, not the installer directory. Check that these files exist:

   ```text
   <HALCON root>/include/halconcpp/HalconCpp.h
   <HALCON root>/include/hdevengine/HDevEngineCpp.h
   <HALCON root>/lib/x64-win64/halconcpp.lib
   <HALCON root>/lib/x64-win64/hdevenginecpp.lib
   ```

   Use a currently valid license for that HALCON edition/version, required
   features, and PC. A Linux- or machine-bound license is not automatically
   valid on another Windows PC. Open HDevelop and test the license before
   building. Do not reuse an expired evaluation file just because its path is
   correct. See [MVTec's installation and system requirements](https://www.mvtec.com/products/halcon/documentation).

2. **Visual Studio 2022 or 2026 C++ Build Tools:** use either installed version,
   or download Microsoft's
   [VS 2022 Build Tools installer](https://aka.ms/vs/17/release/vs_buildtools.exe).
   In the installer select **Desktop development with C++**, including:

   - MSVC C++ x64/x86 build tools for the selected version (v143 for VS 2022);
   - a Windows SDK compatible with your Windows version;
   - C++ CMake tools for Windows.

   You do not need the full Visual Studio IDE, .NET/mobile workloads, or
   `winget`. Choose an installation location on a drive with space, while
   allowing for shared components/system-drive requirements shown by the
   installer. The script prefers VS 2022 with the **Visual Studio 17 2022**
   CMake generator, then falls back to VS 2026 with **Visual Studio 18 2026**.
   CMake must support the selected generator; the matching Visual Studio CMake
   component can provide it.
   Microsoft's [command-line build guide](https://learn.microsoft.com/en-us/cpp/build/building-on-the-command-line?view=msvc-170)
   explains the Build Tools and developer prompt.

3. **Python 3.12 or 3.13, x64:** use a normal installation with pip and venv,
   not the embeddable ZIP. Enable its PATH option or supply its absolute
   `python.exe` path to the build script. Download from the
   [official Windows releases](https://www.python.org/downloads/windows/).

4. **Node.js 22 LTS, x64, with npm:** use the official Windows installer or
   official ZIP distribution containing npm. The checked-in lockfile requires
   Node **20.9.0 or newer** for Sharp; Node 22 LTS is recommended rather than
   the now end-of-life Node 20 series. Select Windows/x64 at the
   [official Node.js download page](https://nodejs.org/en/download).

The first build needs internet access for Python/npm dependencies, unless those
dependencies have already been provisioned. Open a new terminal after installing
tools so updated PATH settings are picked up. Python, Node, CMake, and MSVC must
all build for x64, matching HALCON.

## 3. Build the HALCON DLL and the executable

Open **Windows PowerShell** in the extracted export directory. These examples
work with Windows PowerShell 5.1; each command is on one line. Replace the
HALCON/license paths with your real Windows paths:

```powershell
Set-Location 'D:\KUNDAN\OAKLIN-EXPORT'
python --version
node --version
node -p "process.platform + ' ' + process.arch"
python -c "import struct; print(struct.calcsize('P') * 8)"
powershell -NoProfile -ExecutionPolicy Bypass -File .\Build-Windows.ps1 -HalconRoot 'D:\KUNDAN\MVTec\Programs\HALCON-26.05-Progress' -LicenseFile 'D:\HALCON-Licenses\license.dat'
```

The architecture checks should report `win32 x64` and `64`. If `python` or
`node` is not found, use explicit paths:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\Build-Windows.ps1 -HalconRoot 'D:\KUNDAN\MVTec\Programs\HALCON-26.05-Progress' -LicenseFile 'D:\HALCON-Licenses\license.dat' -PythonExe 'C:\Python313\python.exe' -NodeExe 'C:\Program Files\nodejs\node.exe'
```

Alternatively, from Command Prompt use double quotes around paths:

```bat
Build-Windows.cmd -HalconRoot "D:\KUNDAN\MVTec\Programs\HALCON-26.05-Progress" -LicenseFile "D:\HALCON-Licenses\license.dat"
```

It calls the same PowerShell build script. Do not use Linux `\` line
continuations in either Windows shell.

The script performs these steps in order:

1. Validate HALCON paths from the environment/optional arguments, any supplied license file, and build tools.
2. Prepare `BACKEND\.build-venv` and install Python build dependencies.
3. Run `npm ci` on Windows, so Sharp/Next native dependencies match Windows.
4. Configure/build `HALCON-EXPORT\build-windows-x64` in x64 Release mode.
5. Build the production standalone frontend and bundle its assets, Node, and
   the Python backend into one Windows executable.
6. Put the compiled bridge and algorithm files beside the executable under
   `RELEASE\data`, and write portable relative paths to its configuration.

The license is **referenced at the supplied path**, not copied into the export
or executable. No HALCON vendor runtime is bundled automatically.

After success:

```text
RELEASE/
  LensInspection.exe
  PORTABLE_DEPLOYMENT.md
  data/
    config.json
    ui-preferences.json
    config/
      status-symbol-legend.json
      tray-layout.json
    halcon/
      lens_halcon_dsm_bridge.dll
      algorithms/
        DSM_BV.hdev
        DSM_BV.hdpl
    storage/                         # Created when running
    logs/                            # Created when running
```

## 4. Check configuration and launch

```powershell
Set-Location 'D:\KUNDAN\OAKLIN-EXPORT\RELEASE'
.\LensInspection.exe --check-config
.\LensInspection.exe
```

With the default configuration, both servers start and your browser opens at
`http://127.0.0.1:3000`. The backend is `http://127.0.0.1:8000`. Double-clicking
`LensInspection.exe` also launches both servers. Keep its console open; use
**Ctrl+C** there to stop both cleanly. Closing the last frontend tab stops both
servers after 10 seconds. Other open application tabs keep them running;
refreshing or reopening during that grace period cancels shutdown. If no tab
has connected yet, the servers remain available for manual opening.
Closing the Windows console forcibly is not the recommended shutdown method.

`--check-config` checks settings and paths; it does **not** execute HALCON or
prove license validity. After launch, use another PowerShell window:

```powershell
Invoke-RestMethod 'http://127.0.0.1:8000/api/v1/health'
```

Then log in, load one known lens with **all four corresponding illumination
images**, and run inspection. Confirm that a real result and defect information
arrive in the UI and that no HALCON error appears in the logs. A successful
build/health response alone does not certify inspection accuracy.

Starting a second copy automatically stops a previous managed LensInspection
instance using those ports, waits for clean shutdown, then starts fresh servers.
Unrelated or unmanaged servers are never killed; stop their owning application
or edit `data\config.json` to resolve the conflict. For example, set `app_port` to
`18080`, `frontend_port` to `18081`, and `cors_origins` to
`http://localhost:18081,http://127.0.0.1:18081`. Restart the executable, open
`http://127.0.0.1:18081`, and test health on port `18080`. Runtime API/WebSocket
addresses follow the configuration; no frontend rebuild is needed for this.

## 5. Keep settings and run on another Windows PC

`data\config.json` is the machine configuration. HALCON paths come from the receiving PC
environment (HALCONROOT/HALCON_ROOT and optional HALCON_LICENSE_FILE). Other editable
files in `data` preserve tray sizing, status icons, UI colors, history, uploads,
and logs. Relative machine paths are resolved from `data`, not from the current
working directory. Backend source `.env` files and Linux absolute paths are not
the release configuration.

Environment variables already set on Windows take priority over `config.json`.
Remove or update stale `APP_*`, `FRONTEND_*`, `HALCON_*`, `DSM_*`, or `LENS_*`
settings before launching the executable normally. The build script temporarily
ignores conflicting inherited settings for its build/check process and restores
the caller's environment; it does not permanently clean your Windows settings.

On another Windows PC:

1. Copy **the whole `RELEASE` folder**, including `data`.
2. Install the matching licensed HALCON 26.05 Progress runtime and its required
   features. Match the bridge build's HALCON version/architecture; do not mix a
   22.11 runtime with a bridge built against 26.05.
3. Install the [Microsoft Visual C++ x64 Redistributable](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist?view=msvc-170)
   if required by the compiler/runtime dependencies.
4. Use that PC's HALCONROOT (or HALCON_ROOT) environment variable and optional
   HALCON_LICENSE_FILE. The exported bridge, algorithms and data paths remain
   relative; leave the HALCON root/license fields empty in config.json.
5. Run the configuration check, start the executable, and repeat the known
   four-illumination inspection test.

The final run PC does **not** need Python, Node/npm, CMake, or Visual Studio Build
Tools. It still needs a browser, HALCON's compatible runtime/dependencies, a
valid license, and write access to `data`. The executable cannot remove HALCON
licensing requirements. If the receiving PC has too little space for build tools,
build on another suitable Windows x64 PC, then copy `RELEASE` as above.

Rebuilding preserves existing UI preferences and storage rather than resetting
them to defaults. Keep `data` when updating the executable; back it up first.
Rebuilding clears machine HALCON paths from JSON so the receiving PC environment is used.
If an existing `RELEASE\data` contains `.env` or `config.env`, the Windows build
stops rather than letting those files silently override its JSON settings. Back
them up, transfer their needed settings to `config.json`, and remove the old env
files from the active release data directory before rebuilding. Do not delete
the remaining data/history to resolve this configuration conflict.
The source UI configuration provides initial appearance only for a new release
data directory. Existing dataset/history records may contain absolute image
paths: keep those paths reachable or re-import the datasets after moving PCs.

## Optional: build just the bridge manually

This is for diagnosing the native build; the complete script already does it.
Open **x64 Native Tools Command Prompt for VS 2022 or VS 2026** from Start, then run the
following **Command Prompt**, not PowerShell, commands:

```bat
cd /d D:\KUNDAN\OAKLIN-EXPORT\HALCON-EXPORT
set "HALCONROOT=D:\KUNDAN\MVTec\Programs\HALCON-26.05-Progress"
set "HALCONARCH=x64-win64"
cmake -S . -B build-windows-x64 -G "Visual Studio 17 2022" -A x64 -DHALCON_ROOT="%HALCONROOT%"
cmake --build build-windows-x64 --config Release --parallel
dir build-windows-x64\Release\lens_halcon_dsm_bridge.dll
```

Never copy the Linux `.so` and rename it `.dll`. If this build directory already
uses another generator/HALCON installation, choose a fresh build-directory name
instead of deleting an unknown directory.
For VS 2026, replace `Visual Studio 17 2022` with `Visual Studio 18 2026` in the
configure command and use CMake that supports that generator.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| `cmake` or MSVC compiler not found | Install VS 2022 or VS 2026 C++ Build Tools and its CMake component; reopen the terminal. For manual CMake, use its x64 Native Tools prompt and matching generator. |
| Missing `HalconCpp.h`, `HDevEngineCpp.h`, or import library | `-HalconRoot` must point to a development installation, not just a runtime or copied DLL. |
| Missing DLL / Windows error 126 or 193 | Check x64 everywhere, HALCON runtime dependencies, Visual C++ Redistributable, and `data/config.json`. |
| HALCON #2036 or #2042 | Missing/inaccessible license or expired feature. Correct the license/version; rebuilding does not fix an expired entitlement. |
| No browser / startup failure | Check `data/logs/launcher.log`, `backend.log`, and `frontend.log`; run from PowerShell so errors stay visible. Check configured ports are free. |
| Frontend dependencies missing | Run the normal build with internet access; do not copy Linux `node_modules`. |
| UI works but inspection fails | Confirm `data/halcon/lens_halcon_dsm_bridge.dll`, DSM algorithm files, matching HALCON runtime, license, and a complete four-image sample. |

`-SkipDependencies` is only for repeat builds with the existing build venv and
Windows `node_modules`. `-SkipFrontend` additionally requires a successful prior
portable frontend build for this same OS/architecture. Do not use either flag
for the first build on a freshly copied Windows PC.

Windows output must be built and verified on Windows; this export prepared on
Linux does not claim that the Windows executable or HALCON DLL was already run.
