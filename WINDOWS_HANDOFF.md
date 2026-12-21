# BV 4CAM Windows handoff

Copy the entire source folder to a Windows x64 PC. Open the folder in Codex and paste the instructions in `WINDOWS_CODEX_BUILD_PROMPT.md`.

## Build and install

Install or locate Node.js 22 x64, Python 3.12 x64, Python 3.11 x64, the Rust MSVC x64 toolchain, Visual Studio C++ Build Tools with a Windows SDK, and WebView2. The source includes the audited native bridges and HALCON algorithm. HALCON 26.05 Progress and a valid licence come from the receiving PC. Use the paths requested by the application's HALCON setup popup.

From PowerShell in the copied source folder:

```powershell
py -3.12 scripts/check_release.py
powershell -NoProfile -ExecutionPolicy Bypass -File .\Build-Windows.ps1
Get-ChildItem '.\DESKTOP\src-tauri\target\release\bundle\nsis\*-setup.exe'
```

Run the generated installer and remember the workstation data folder selected in setup. If a bridge rebuild is required, run the CMake commands from `HALCON-EXPORT/README.md` using the actual SDK path. Keep release manifest verification enabled.

## Prepare ML on the receiving PC

Close the app before configuring model files. Run this with the chosen data directory and with an optional environment location:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\Setup-ML-Windows.ps1 -Device cuda -DataDirectory 'D:\BV4CAM-Data'
```

Setup accepts `-EnvironmentRoot` to create the environments in a chosen directory. `-DetectionPython` and `-ClassificationPython` accept full paths to existing interpreters. The setup verifies a real CUDA tensor and copies the matching model configurations and files to the workstation. It prompts before replacing model configuration unless `-ReplaceModelConfig` is chosen explicitly. It preserves account and inspection data. For CPU operation choose `-Device cpu` explicitly. Native Windows TensorFlow 2.15.1 classification uses CPU.

To prepare offline installs, create the wheelhouse on a Windows PC with internet access, then place it beside the installer, requirements, helper and `ML-ASSETS`. Do not transplant a virtual environment because it contains machine-specific Python paths.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\Setup-ML-Windows.ps1 -Device cuda -Wheelhouse '.\ML-Wheels' -WheelhouseOnly
powershell -NoProfile -ExecutionPolicy Bypass -File .\Setup-ML-Windows.ps1 -Device cuda -Wheelhouse '.\ML-Wheels' -DataDirectory 'D:\BV4CAM-Data'
```

The first command downloads packages and the second uses local Windows wheels. Run the second command on each target after installing the matching x64 Python prerequisites, a CUDA-capable NVIDIA driver, and the application. Model runtimes are installed in a companion environment rather than embedding several gigabytes of machine-specific packages in NSIS. See the [PyTorch wheel matrix](https://pytorch.org/get-started/previous-versions/) and [TensorFlow native Windows requirements](https://www.tensorflow.org/install/pip#windows-native).

To collect the installer and offline runtime alongside each other in one Windows deployment folder:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\Build-Windows.ps1 -DeploymentFolder 'D:\BV4CAM-Deployment' -MLWheelhouse '.\ML-Wheels'
```

## Inspect a dataset

In the packaged app, choose a native folder, paste a file URL or local/UNC path, or upload from a different PC. HTTP(S) links must point directly to a downloadable ZIP whose server allows browser access. Supported files are BMP and TIFF. Use `.h` or `.b` for telecentric, `.d` for dark field, `.n` for diffuse, and `.p` for phase contrast. Existing numbered files retain `#1=h, #2=d, #3=n, #4=p`. This is the saved-file convention and does not change hardware serial assignments. Prefer the marker immediately before the file extension.

Click **Inspect dataset** to start, then **Stop inspection** to finish the in-flight lens and stop. Use the minimize icon to leave the inspection service running in the background. Restore from the taskbar.
