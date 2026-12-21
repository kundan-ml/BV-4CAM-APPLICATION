# Build BV 4CAM on the Windows inspection PC

Paste the prompt below into Codex on Windows after copying the entire source folder.

---

Work in this BV 4CAM source folder on the Windows x64 PC. Build, install and verify the desktop application using the included source, native inputs and ML assets. Keep the current data folder, accounts, history and licences intact. Do not push source or weights to GitHub.

1. Read `WINDOWS_HANDOFF.md`. Verify the files against `SOURCE-MANIFEST.json` and run `py -3.12 scripts/check_release.py`. Inspect native Node.js 22 x64, Python 3.12 and 3.11 x64, Rust MSVC x64, C++ Build Tools (with a Windows SDK), and WebView2. Use the workstation's actual paths and fix confirmed prerequisites. Use a valid locally installed HALCON 26.05 Progress x64 runtime and authorised licence.
2. Run `powershell -NoProfile -ExecutionPolicy Bypass -File .\Build-Windows.ps1`. Use the supplied Windows bridge if it matches the installed HALCON runtime. If it must be rebuilt, use the MSVC x64 toolchain and `HALCON-EXPORT/README.md`. Preserve the native release validation.
3. Locate the successfully built NSIS `*-setup.exe`, run it and use the user-selected workstation data folder. Close the app through its authorized Exit before writing model settings to that folder.
4. Run `Setup-ML-Windows.ps1` from this source folder. If a working CUDA environment exists, use its `python.exe` through `-DetectionPython`. Otherwise use `-Device cuda` and ask for the environment location before creating it. Verify a CUDA tensor actually runs using the pinned Torch runtime. If there is no working CUDA GPU, ask whether to supply a different environment or to use CPU explicitly. Set up the independent native Windows CPU classification environment. Use the provided checkpoints and matching class order and thresholds. Exercise real inference or report the exact reason it cannot be verified.
5. Prepare a portable handoff directory beside the source. Create the offline Windows wheelhouse using `Setup-ML-Windows.ps1 -Device cuda -Wheelhouse <destination> -WheelhouseOnly`. Use `Build-Windows.ps1 -DeploymentFolder <new folder> -MLWheelhouse <destination>` to assemble the verified installer, setup helper, requirements, model assets, guide and wheels. You can combine this with step 2 by preparing the wheelhouse first. Include the approved x64 Python prerequisites and workstation driver installers separately if available. Each receiving PC creates its own environment.
6. Verify the packaged app on this Windows PC. Start and stop a loaded inspection using the same button, confirm already-completed lens results remain, paste a file URL with Ctrl+V, choose a folder on a second drive in the native picker, minimize and restore, and load a sample containing different camera marker formats. Verify a complete four-channel lens, a repeated inspection after cancellation, and a real CUDA detection if the machine supports it. Leave the configured application and handoff folder ready.
7. Report the actual installer path, handoff path, verified engine/device, test results and any remaining blocker. Keep any Windows-specific source fixes as a Git patch or a separate list of changed files I can merge back.

---
