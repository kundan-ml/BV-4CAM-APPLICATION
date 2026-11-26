# Test on another Windows x64 PC

Copy this entire folder, or extract the transfer ZIP anywhere writable.

- `Application/` contains LensInspection.exe, bundled Python/Node runtimes, the bridge, algorithms, configuration and UI preferences. No build tools, Python or Node installation is needed to run it.
- `Source/` contains clean source, dependency lockfiles, and Windows build scripts for optional rebuilding.
- `TestImages/` contains one real matching four-camera TIFF sample, when supplied during export.
- `TRANSFER_MANIFEST.json` records every transferred file and SHA256 checksum. A SHA256 file accompanies the transfer ZIP.

## HALCON on the receiving PC

Install licensed **HALCON 26.05 Progress x64**, compatible with the included bridge. The HALCON runtime and its valid license must be installed on that PC; they are not included in this export. Install the Microsoft Visual C++ x64 Redistributable if the runtime requires it.

On first launch the application reads **HALCONROOT** (MVTec's standard installation variable), or **HALCON_ROOT**, from that PC's environment. If both are set, HALCON_ROOT takes precedence. A valid installation selected and saved through the application's HALCON setup popup takes precedence on later launches; it is kept privately on this PC. Missing/moved saved paths fall back to the installed environment. Multiple HALCON versions may remain installed: the Windows inspection worker pins its runtime DLLs to the selected installation and rejects conflicting already-loaded DLLs.

Select an authorised licence through the setup popup, or set **HALCON_LICENSE_FILE** on the receiving PC. A valid saved licence path is retained across launches. HALCON, not file metadata, checks its entitlement and expiry. Do not copy a machine-bound license to another PC without valid entitlement. No application config needs a build-PC path.

Run `Application/Check-Config.cmd`; it prints the resolved HALCON root and relative application paths. A path check alone does not prove licensed inspection.

Double-click `Application/Start.cmd` or `Application/LensInspection.exe`. The backend and frontend start together and the browser opens automatically. The frontend defaults to http://127.0.0.1:3000; configured ports from `Application/data/config.json` are preserved. If another application occupies a port, choose free ports and matching CORS origins there; do not stop unrelated processes.

With the application running, verify licensed inference using:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\Test-Inspection.ps1
```

This reads the included four test images relative to this folder and calls the real inspection endpoint. It does not import a dataset or change history. For UI preview/live-update testing, load the included `TestImages` folder through the application's folder picker and inspect the sample.

Starting the application again gracefully stops the previous LensInspection instance using the configured ports, then starts fresh servers. Unrelated or unmanaged listeners are left running and reported as a port conflict.

Each frontend tab keeps the application running. Closing the last tab automatically stops both servers after 10 seconds; refreshing or reopening a tab within that grace period cancels shutdown. Tabs must have loaded successfully with JavaScript enabled. If no tab has ever connected (for example with `--no-browser`), the servers stay available for manual opening. Ctrl+C in the launch console also performs clean shutdown. Restart the application once to test your receiving PC.

## Dynamic files and updates

Keep `Application/data` alongside the executable. Bridge, algorithm, preferences, storage, uploads, logs and new users/history resolve from this directory, regardless of drive, folder name or working directory. The export starts with fresh users/history; this PC's existing users/history were not copied or deleted. Appearance, tray configuration, defect legend and ports were carried over.

Existing history imported separately can reference original image locations. Re-import moved image folders through the UI rather than assuming old absolute image paths exist on another PC. Old APP_*, FRONTEND_*, LENS_* and DSM_* environment overrides can redirect application paths/ports; ensure those belong to the receiving installation.

For optional rebuilding in `Source`, install compatible Windows Python 3.12/3.13 x64, Node/npm, VS2022 or VS2026 C++ build tools, SDK, CMake and HALCON development components. Run Build-Windows.ps1 with `-PythonExe` if your default Python is incompatible. HALCON paths are taken from the environment; explicit build-only `-HalconRoot` and `-LicenseFile` remain supported. Every successful build creates a new transfer export without overwriting a previous export.
