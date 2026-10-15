# DSM BV four-camera HALCON bridge

Build this bridge on the target operating system using the same HALCON version
that will run the inspection. A Linux `.so` cannot be loaded on Windows: rebuild
the Windows x64 DLL from these sources. The original HDevelop files were exported
with HALCON 22.11.4; that does **not** mean this CMake project requires 22.11.
For the intended deployment, build against your licensed HALCON 26.05 Progress
development installation and keep that version installed for execution.

## Required sources and runtime files

```text
CMakeLists.txt
include/lens_halcon_bridge.h
src/dsm_halcon_bridge.cpp
DSM BV 4Cam/DSM_BV.hdev
DSM BV 4Cam/DSM_BV.hdpl
```

`DSM_BV.cpp` and `DSM_BV_Reference.cpp` are supplied reference exports, not CMake
build inputs. The actual bridge uses HDevEngine to call the local `Inspection`
procedure in `DSM_BV.hdev`, with procedures resolved from `DSM_BV.hdpl`.
The interactive HDevelop main program and its folder-selection workflow are
not executed by the backend. Keep **both** HDevelop files together at runtime.

## Windows x64: build the DLL

Install these build-machine prerequisites:

- A licensed HALCON development installation, including HALCON/C++ and
  HDevEngine headers and import libraries; a runtime-only installation cannot
  compile the bridge.
- Visual Studio 2022 **Build Tools**, with the **Desktop development with C++**
  workload, MSVC v143 x64 tools, and a Windows SDK. The full Visual Studio IDE
  is not required.
- CMake 3.18 or newer, available in `PATH` (or the CMake component in Build Tools).

Open **x64 Native Tools Command Prompt for VS 2022**. The following commands use
CMD syntax, not PowerShell. Substitute your actual HALCON installation path:

```bat
cd /d D:\KUNDAN\OAKLIN\HALCON-EXPORT
set "HALCONROOT=D:\KUNDAN\MVTec\Programs\HALCON-26.05-Progress"
set "HALCONARCH=x64-win64"
dir "%HALCONROOT%\include\halconcpp\HalconCpp.h"
dir "%HALCONROOT%\include\hdevengine\HDevEngineCpp.h"
dir "%HALCONROOT%\lib\x64-win64\halconcpp.lib"
dir "%HALCONROOT%\lib\x64-win64\hdevenginecpp.lib"
cmake -S . -B build-windows-x64 -G "Visual Studio 17 2022" -A x64 -DHALCON_ROOT="%HALCONROOT%"
cmake --build build-windows-x64 --config Release --parallel
dir build-windows-x64\Release\lens_halcon_dsm_bridge.dll
```

Do not copy an old Linux CMake cache or `build-*` directory to reuse on Windows.
If the selected generator or architecture changes, use a different, fresh build
directory. Build errors such as `cmake is not recognized` or a missing Visual
Studio generator mean a prerequisite is not installed or the command prompt
needs reopening after installation.

The resulting DLL has C exports `bridge_version`, `bridge_health_json`, and
`inspect_lens_quad_json`, compatible with the backend's existing x64 ctypes API.
MSVC-specific compilation settings enable `M_PI`, avoid Windows `min`/`max`
macro collisions, and preserve UTF-8 position-label text; inspection logic is
unchanged.

## Linux x64: build the shared library

Install a C++17 compiler, CMake 3.18+, and the matching licensed HALCON
development installation. Use its actual installation path:

```bash
export HALCONROOT=/path/to/HALCON-26.05-Progress
export HALCONARCH=x64-linux
cmake -S . -B build-linux-x64 \
  -DCMAKE_BUILD_TYPE=Release \
  -DHALCON_ROOT="$HALCONROOT"
cmake --build build-linux-x64 --parallel
```

Output: `build-linux-x64/liblens_halcon_dsm_bridge.so`.

## Connect the bridge to the portable application

For the portable executable, the deployment layout is:

```text
LensInspection.exe                     # Linux: LensInspection
data/
  config.json
  halcon/
    lens_halcon_dsm_bridge.dll          # Linux: liblens_halcon_dsm_bridge.so
    algorithms/
      DSM_BV.hdev
      DSM_BV.hdpl
    licenses/
      license.dat                      # Your valid license, not supplied here
```

Set these values in `data/config.json`; relative paths resolve from `data`,
and forward slashes are convenient in JSON on both platforms:

```json
{
  "halcon_bridge_lib": "halcon/lens_halcon_dsm_bridge.dll",
  "halcon_root": "D:/KUNDAN/MVTec/Programs/HALCON-26.05-Progress",
  "halcon_arch": "x64-win64",
  "halcon_license_file": "halcon/licenses/license.dat",
  "dsm_algo_dir": "halcon/algorithms"
}
```

Merge those fields into the application's full configuration, rather than
discarding its other settings. On Linux use the `.so` file, the Linux HALCON
installation path, and `x64-linux`.

The portable launcher adds the bridge directory and the installed HALCON
runtime's platform `bin`/`lib` directories to the native-library search path.
Install the matching Microsoft Visual C++ x64 runtime on Windows if needed by
your HALCON installation or bridge. Do not mix a DLL built against one HALCON
version with a different runtime, or replace a Windows DLL with a Linux `.so`.

The runtime `DSM_ALGO_DIR` environment setting takes precedence over the
fallback path embedded at compile time. The portable launcher sets it from
`dsm_algo_dir`, so the exported folder can be moved without rebuilding merely
to change the algorithm location.

`bridge_version()` retains a legacy `22.11` compatibility identifier. Use
`bridge_health_json()` / backend health for the **actual loaded HALCON version**.
Compiling the DLL does not validate a license or certify algorithm compatibility:
check backend health and run a real four-illumination test after deployment.

## Four-illumination input contract

Each call inspects one lens using its four raw files, then returns the output
before the next lens is processed:

- `#1` / `h`: bright field
- `#2` / `d`: dark field
- `#3` / `n`: spot
- `#4` / `p`: phase contrast

HALCON reads these image paths directly. The launcher and backend do not bypass
HALCON licensing: a valid license for the installed version and required
features is still necessary. License errors `2036` / `2042` are not fixed by
rebuilding the DLL.

## Official references

- [MVTec HALCON Programmer's Guide: HDevEngine/C++ compilation and linking](https://www.mvtec.com/fileadmin/Redaktion/mvtec.com/products/halcon/documentation/manuals/programmers_guide.pdf)
- [MVTec HALCON system requirements and documentation](https://www.mvtec.com/products/halcon/documentation)
- [Microsoft C/C++ math constants and `_USE_MATH_DEFINES`](https://learn.microsoft.com/en-us/cpp/c-runtime-library/math-constants)
