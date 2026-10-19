# Windows build — 19 October 2026

Copy this entire folder to `D:\BV-4CAM-Export`. Do not copy only FRONTEND or
BACKEND. This is source for building an installer, not a prebuilt Windows EXE.

## 1. Install build tools once

Install Python 3.12 x64 (include Python Launcher), Node.js 22 LTS x64, Rust using
rustup with the MSVC x64 toolchain, and Visual Studio 2022 Build Tools with
**Desktop development with C++** and a Windows SDK. Use the official installers
if winget is unavailable. Install WebView2 Runtime and HALCON 26.05 Progress x64
on the receiving inspection PC. HALCON requires a valid licence for that PC.

Restart PowerShell after installing the tools. Run:

```powershell
cd D:\BV-4CAM-Export
py -3.12 --version
node -p "process.platform + ' ' + process.arch"
npm --version
rustup default stable-x86_64-pc-windows-msvc
rustc -vV
```

Node must report `win32 x64`; Rust host must be `x86_64-pc-windows-msvc`.

## 2. Validate and build

```powershell
py -3.12 scripts/check_release.py
py -3.12 scripts/build_desktop.py --target windows
```

The build installs project dependencies, builds the frontend, freezes the backend,
bundles Node and compiles the Tauri desktop installer. Internet access is needed
for the initial dependency installation. Do not copy Linux node_modules or build
caches into this folder. The included Windows HALCON bridge DLL is already built;
rebuilding it is not required for this UI change.

## 3. Find and install the result

```powershell
Get-ChildItem .\DESKTOP\src-tauri\target\release\bundle\nsis\*-setup.exe
$setup = Get-ChildItem .\DESKTOP\src-tauri\target\release\bundle\nsis\*-setup.exe | Select-Object -First 1
Start-Process -FilePath $setup.FullName -Wait
```

The installer is unsigned. Verify it is your own build before accepting Windows
security warnings. Run the app once, then close it before editing configuration:

```powershell
notepad "$env:LOCALAPPDATA\com.emage.bv4cam\data\config.json"
```

Set `halcon_root` to your actual Windows HALCON installation. Retain
`halcon_arch: "x64-win64"`, `halcon_bridge_lib: "halcon/lens_halcon_dsm_bridge.dll"`
and `dsm_algo_dir: "halcon/algorithms"`. Put the authorised licence at
`%LOCALAPPDATA%\com.emage.bv4cam\data\halcon\licenses\license.dat`, or configure
`halcon_license_file` with its actual absolute Windows path. No licence is supplied
in this export. Follow README_WINDOWS.md for initial account provisioning or a
safe private account-database migration; there are no bundled default accounts.

## 4. Check the requested operation

Sign in, upload a dataset and finish inspection. Switch to Setup operation, then
select Automatic operation: the currently loaded dataset starts again without
another upload. An already queued/running job is not started a second time.

HALCON raw source and optional bridge rebuild instructions are in HALCON-EXPORT.
Do not replace a manifest-locked DLL with a rebuilt DLL without intentionally
reviewing and updating its native manifest. Validate one known four-illumination
lens before production operation.
