# HALCON bridge release inputs

This directory contains existing, platform-native **bridge binaries**, not the
HALCON SDK or runtime. The accompanying `NATIVE_MANIFEST.json` records their
SHA-256 hashes and inspected dependencies. Neither binary was rebuilt for this
release. Native runtime execution must be verified on each deployment machine.

| Platform | Bridge | Matching HALCON |
| --- | --- | --- |
| Windows x64 | `windows-x64/lens_halcon_dsm_bridge.dll` | HALCON 26.05 Progress, x64-win64 |
| Linux x64 | `linux-x64/liblens_halcon_dsm_bridge.so` | HALCON 26.05 Progress, x64-linux |

Do not rename a Linux `.so` to `.dll` or interchange the two files. Both expose
the backend's existing `bridge_version`, `bridge_health_json`, and
`inspect_lens_quad_json` C ABI. Use backend health to identify the actual loaded
HALCON version; the legacy bridge version label is not authoritative.

## Deployment prerequisites

1. Install the matching HALCON runtime using the vendor's authorized installer
   and deployment procedure. The HALCON runtime/SDK is **not included** here.
2. Install the Microsoft Visual C++ x64 runtime on Windows if required by the
   HALCON installation. The Windows bridge imports `halconcpp.dll`,
   `hdevenginecpp.dll`, `MSVCP140.dll`, `VCRUNTIME140.dll`, and
   `VCRUNTIME140_1.dll`, plus Windows system/UCRT libraries.
3. On Linux, this existing bridge requires glibc **2.35 or newer** and a C++
   runtime providing **GLIBCXX_3.4.26**. It links
   `libhalconcpp.so.26.05.0` and `libhdevenginecpp.so.26.05.0`; HALCON has further
   transitive dependencies. Rebuild from `HALCON-EXPORT` on the oldest supported
   deployment distribution when older Linux compatibility is required.
4. Keep `DSM_BV.hdev` and `DSM_BV.hdpl` together under
   `data/halcon/algorithms`. Set `dsm_algo_dir` to `halcon/algorithms` in the
   external data configuration. The launcher must set `DSM_ALGO_DIR` before
   loading the bridge, rather than relying on the compiled machine-specific
   fallback path.
5. Install the bridge for the selected platform under the application's
   `data/halcon` directory, or point `halcon_bridge_lib` at the chosen bridge.
   The build/assembly process may perform that copy; keep the platform inputs
   in this directory separate.

### Linux library search path

The staged Linux binary is unmodified. `patchelf` was unavailable, so its
existing RUNPATH still refers to the original build machine. Do not depend on
that path. Configure `halcon_root` for the target installation and have the
launcher add its `lib/x64-linux` directory to `LD_LIBRARY_PATH` **before starting
the backend process**. For a manual shell launch:

```sh
export HALCONROOT=/actual/path/to/HALCON-26.05-Progress
export HALCONARCH=x64-linux
export LD_LIBRARY_PATH="$HALCONROOT/lib/x64-linux${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
```

The external configuration's `halcon_root` and this environment must identify
the same installed version. On Windows, the launcher must add the HALCON
`bin/x64-win64` directory to the DLL search path before loading the bridge.

## Runtime licence: deployment action required

No production runtime licence was found in the supplied project files. A copy
of the supplied **evaluation** licence is retained privately at:

`data/halcon/licenses/evaluation/license_eval_halcon_progress_2026_10.dat`

Its inspected expiry date is **1 November 2026**. It is not a production RT
licence and does not establish production or redistribution entitlement. Its
presence does not prove validity on another machine or on both platforms.

Place the deployment machine's valid, appropriately licensed HALCON runtime
licence at `data/halcon/licenses/license.dat`, or configure an authorized licence
server using the vendor's supported procedure. Set `halcon_license_file` to
`halcon/licenses/license.dat` when using the local file. The application must
not silently fall back to an evaluation licence for a production release.

The evaluation file is not installed at the production path automatically.
For a permitted evaluation-only test, explicitly point `halcon_license_file` at
the private evaluation path above and run backend health plus a real
four-illumination inspection. Rebuilding the bridge does not fix an expired or
missing licence.

## Source control and CI

- Never commit or upload `data/halcon/licenses`, private configuration, user
  databases, inspection history, or runtime state to a public repository or
  release artifact.
- CI may consume the bridge inputs in this directory and the algorithm source
  files, subject to the project owner's distribution permissions. This does
  not grant redistribution rights to third-party HALCON software.
- Rebuilding the bridge requires the corresponding platform HALCON development
  headers and libraries on an appropriately licensed build machine. Use a
  private/self-hosted runner or another authorized SDK provisioning process;
  do not embed a licence key in a workflow.
- The general release workflow must not copy the private `data` tree wholesale.
  Seed public defaults and algorithm files explicitly; provide the production
  licence separately on each deployment machine.

Before handover, verify backend health, all four illuminations, defect output,
storage paths, and the native licence on the actual Windows and Linux targets.
