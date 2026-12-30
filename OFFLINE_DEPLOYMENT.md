# BV 4CAM offline deployment

GitHub Actions builds Windows x64 and Linux x64 on push. The public repository
produces the standalone installer artifacts. The workflow only assembles the
full model bundle when it runs in a **private** repository.

## Set up the private build once

1. Use a private GitHub repository for workstation builds. On the existing
   repository, change visibility before adding any private deployment inputs.
   Keep trained weights, runtime archives, licences and workstation data outside Git.
2. In that private repository, publish a release tagged
   `bv4cam-deployment-inputs`. Attach `MODELS/epoch54.pt`,
   `MODELS/detection_tilling/last.pt`, and
   `MODELS/new_classification/Checkpoint-0148.hdf5`. The bundle builder checks
   all three against their approved hashes. Use a published release so Actions
   can read it with its default read-only repository token.
3. Optionally attach `halcon-26.05-progress-windows-x64.tar.gz` and/or
   `halcon-26.05-progress-linux-x64.tar.gz`. Use the corresponding MVTec runtime
   distribution only if authorised to redistribute it. Place `version.txt` and
   the runtime tree directly at the archive root. Windows requires
   `bin/x64-win64`; Linux requires `lib/x64-linux` with the 26.05.0 sonames
   and supported links. Exclude licence folders and licence files. The
   application already includes the project bridge and algorithms.
4. Push to the private repository or run **Build desktop and private offline
   deployments** from **Actions**. Download the matching
   `BV-4CAM-<platform>-x64-offline` artifact from that run. These artifacts are
   several GB and use the private repo's Actions storage. They expire in 3 days.

## Install on a workstation

**Windows.** Extract the Actions ZIP completely, then run
`Install-BV4CAM.cmd`. The installer uses the selected data folder and sets up
both ML environments before the finish screen. Leave the installer and
`Runtime` folder together. Setup failures are logged under
`logs/offline-runtime-setup.log` in the data folder. To retry with the app
closed, pass the data folder to `Repair-ML-Windows.cmd` or drag it onto the file.
If Windows is missing the Microsoft Visual C++ runtime required by TensorFlow,
install the official [x64 Visual C++ Redistributable](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist)
and retry.

**Linux.** Extract the Actions ZIP and the contained TAR. Run
`./Install-BV4CAM.sh` from the extracted folder. The script provisions the
environments and launches the AppImage. It uses the selected workstation
data folder. The included DEB is available for system installation. AppImage
and DEB still need their normal Linux system prerequisites. The folder picker
uses `zenity`.

The bundle carries Python 3.12 for YOLO and Python 3.11 for TensorFlow. It can
provision both environments without an existing Python installation or
internet connection. A working configured environment is reused. YOLO's
CUDA 12.8 build runs a GPU tensor test before selection. If automatic CUDA setup
fails or there is no compatible NVIDIA driver, setup selects the CPU build and
logs the result. TensorFlow 2.15 classification uses CPU in these packages.
The installer does not change the active inspection pipeline.

If an authorised HALCON runtime was supplied, it is unpacked under
`halcon/runtime` in the selected workstation data folder and the launcher
detects it. The first launch still requires a valid HALCON 26.05 Progress
runtime licence for that workstation. If the bundle has no runtime archive,
use the MVTec runtime-only distribution and select its folder when prompted.
`HDevelop` is unnecessary for deployment. A saved working HALCON selection
takes precedence over the bundled runtime.
