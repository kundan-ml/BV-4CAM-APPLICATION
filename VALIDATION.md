# Release verification — 15 October 2026

## Completed local Linux builds

Under `dist/linux`:

- `BV-4CAM-Linux/`: complete portable desktop folder with its bundled frontend,
  backend, Python/Node service, Linux HALCON bridge and public defaults.
- `BV-4CAM-Linux-x64.tar.gz`: clean portable distribution; no private data.
- `BV-4CAM_6.0.0_amd64.deb`: unsigned DEB installer.
- `BV-4CAM_6.0.0_amd64.AppImage`: unsigned AppImage.
- `SHA256SUMS`: checksums for the three distribution files.

The local target is Ubuntu 24.04 x64, glibc 2.39+. These are real compiled
artifacts, not placeholders or Windows executables renamed for Linux.
Windows source, workflow and verified native DLL are present, but a Windows
application build/acceptance result has not been verified in this environment.

## Verification results

| Check | Result |
| --- | --- |
| Production Next build, route generation and TypeScript checking | Passed |
| Backend unittest suite | 159 tests; successful, 2 expected skips |
| Native Rust viewport, saved-port, AppImage path and navigation checks | 7 passed |
| Prepared service: health, anonymous role, API proxy, assets, Sharp image optimization, stdin-EOF shutdown | 8 checks passed |
| Classic dashboard: nine resolution/DPI combinations in both light and dark | 18 browser layouts passed |
| Classic setup popups across those display/theme combinations | 108 visibility/fit checks passed |
| Modern supplemental resolution/DPI layouts | 9 browser layouts passed |
| Privileged controls: Classic/Modern × NoUser/Operator/Tester/Administrator/Superuser | Access/visibility/drag checks passed |
| Native portable GUI launch and actual WebKit rendering under Xvfb | Passed |
| Native Superuser Interface Studio pop-out and main-window survival after closing child | Passed |
| Linux manual download | Complete 6,731,680-byte PDF; download completion logged |
| Classic Exit → confirmation → native close | Exit 0; owned API/frontend ports and processes stopped; unrelated process unaffected |
| Standalone AppImage GUI launch and title-bar shutdown | Passed |
| AppImage with the private local HALCON configuration | Bridge reports ready; same persisted frontend port reused |
| Public resource/native hash allowlist and distribution/archive privacy checks | Passed |
| Saved UI preferences versus the user's latest source snapshot | Byte-for-byte unchanged |

The production build performs its configured checks; the repository has no
separate dedicated ESLint command. No lint/type errors were reported by the
production build. Browser layout fitting emulates the requested scaling; native
GUI smoke tests use a virtual X11 screen. Actual physical multi-monitor DPI,
touch input, Wayland and Windows acceptance are still required.

## Desktop integration safeguards

- Uses the existing Next server and FastAPI APIs rather than a static frontend
  rewrite. Routes, inspection business logic and HALCON algorithm files remain.
- Only Superuser can customize the shared interface; Administrator is not
  silently promoted. Existing account hashes/roles migrate without replacement.
- New deployments start signed out, with no common default passwords. Initial
  privileged users are provisioned locally using a secure password prompt.
- Each desktop instance owns private loopback services and an exclusive ready
  file. The handshake handles PyInstaller's supervisor/worker PID separation.
- The frontend port is saved to preserve local browser state across restarts.
  A busy port is reported, not taken over and not silently replaced.
- The main window uses native webview zoom to fit the existing 1536×864
  composition. No CSS transform is applied to canvas pointer coordinates.
- Managed pop-outs share the parent browser environment and have restricted
  local/blank/blob navigation. They do not inherit the main dashboard fit.
- Closing via the title bar or the application's close action supervises
  shutdown of owned services only. Popup closure does not stop the backend.
- WebKitGTK PDF preview is replaced with a functional download on Linux;
  ordinary browser and Windows preview behavior is retained.

## Private local setup and remaining acceptance

`Start-Linux.sh` uses this release's private `data` directory and places temporary
service extraction on that data drive. The local configuration points at the
existing HALCON 26.05 Progress installation and the user's supplied evaluation
licence. That licence expires on **1 November 2026**; it is not a production RT
licence. No licence or machine-specific configuration enters the distributable
resources, archive or Git workflow.

The configured bridge successfully initialized, but **no inspection inference
was requested during these build smoke tests**. Bridge-ready status does not
certify defect detection accuracy, image export accuracy, throughput or hardware
operation. Validate with a known four-illumination reference lens before a
production handover. Camera/PLC commissioning and production RT entitlement are
separate acceptance requirements.

The original project/export and their history were not replaced. New local test
accounts were confined to isolated QA databases; no default production account
was created. The ready local release must be provisioned with your chosen
Superuser password as described in `README_LINUX.md`.

Detailed local evidence is under `build-cache` (excluded from Git):

- `packaged-service-smoke.json`
- `display-qa/report.json` and `display-qa/modern-report.json`
- `native-smoke/desktop-actions/result.json` and screenshots
- `native-smoke/local-config/result.json`
- `native-smoke/appimage/result.json`
- `native-smoke/appimage-configured/result.json`

## Update — 16 October 2026

- Failed/NOK ROIs and labels now render red (`#ff3b30`) in Classic/Modern,
  normal/enlarged canvases. Warning colours, gray dashed unselected defects and
  the existing selection/deselection behaviour are preserved. Sixteen browser
  rendering checks passed without runtime exceptions.
- Production frontend build/type checking passed; the refreshed packaged
  frontend/backend service passed all eight startup/proxy/image/shutdown checks.
- The backend suite now runs 164 tests successfully, with two expected skips,
  including five installer-validation regressions.
- Finished NSIS/DEB/AppImage validation now uses the exact CI upload allowlist
  and requires the current platform's package formats. Generated `.AppDir`
  staging symlinks no longer cause false failures; strict archive scanning and
  private-file rejection remain enabled for actual distributables.
- Linux packages/checksums were refreshed. The portable archive includes only
  executable/service, launch instructions, public defaults and native resources.
  Locally generated runtime data in the runnable folder is preserved and is
  never included in that archive.
- The two existing local account passwords were changed at the owner's explicit
  request, with roles unchanged and salted hashing retained. A private database
  backup was made. No password, database or licence was committed or bundled;
  new-user signup validation is unchanged.
- Release source/workflow is pushed to the configured GitHub release branch.
  Windows job completion and the resulting EXE have not been verified because
  the available GitHub API connection cannot access this repository. Follow
  `README_WINDOWS.md` to inspect the run, download its artifact and configure
  the Windows machine, or restore authenticated API access.

ROI evidence: `build-cache/red-roi-qa/report.json` and sixteen screenshots.

### Windows checkout integrity fix — 16 October 2026

- Reproduced the reported HDEV hash mismatch with `core.autocrlf=true`:
  Git checkout converted LF to CRLF. The algorithm itself was unchanged.
- Added `.gitattributes` to preserve exact HALCON source and native binary bytes
  on both Windows and Linux. No manifest hashes or integrity checks were relaxed.
- Added a regression test that performs a Windows-style checkout in an isolated
  Git repository and verifies all five manifest-locked files against their hashes.
- Windows installer completion still requires a successful GitHub Actions run.

### Windows test portability follow-up — 16 October 2026

- Canonicalized temporary fixture roots before path assertions, so Windows short
  (`RUNNER~1`) and expanded user-directory names do not produce false failures.
- Made the statistics deduplication fixture use explicitly distinct inspection
  timestamps rather than assuming successive wall-clock reads differ.
- Allowed 45 seconds for the lifecycle integration test's cold startup, retaining
  its shutdown/orphan checks; timeout failures now include child-service logs.
- Local validation: all 165 tests passed (two expected skips), release inventory
  hashes passed, and `git diff --check` passed. Windows rerun remains necessary.
- No application runtime, inference, authentication or backend API code changed.

### Loopback startup DNS dependency — 16 October 2026

- The remaining supplied failure log is from Windows, not Linux. It shows a
  readiness timeout, not an established native application crash.
- Removed HTTPServer's unnecessary reverse-DNS lookup from the private loopback
  launcher control server and both fake lifecycle-test services. Their bind
  address, authenticated control protocol and process ownership remain unchanged.
- Added a regression that makes DNS resolution fail if control startup calls it.
- All 166 tests pass locally (two expected skips); inventory hashes and whitespace
  checks pass. Windows confirmation requires the next Actions run; the provided
  empty logs do not conclusively establish DNS as the original timeout cause.

### Windows profile fixture and startup diagnostics — 16 October 2026

- The next Windows run exposed a definite fixture error: clearing the environment
  removed both LOCALAPPDATA and USERPROFILE. Tests now supply private temporary
  locations rather than depending on the actual runner's profile.
- Control initialization resolves the registry location before opening its socket,
  avoiding a socket leak if profile resolution fails.
- The separate readiness timeout is not yet proven resolved. Its next failure will
  include launcher logs and a Python thread-stack dump after 20 seconds, in
  addition to child logs, so a blocked parent is no longer invisible.
- Local suite: 166 tests, two expected skips; inventory and whitespace checks pass.

### Explicit frontend input isolation — 19 October 2026

- The supplied Windows stack establishes that API startup succeeded and the main
  launcher was waiting for UI HTTP readiness. It does not establish why the UI
  fixture was not listening; prior DNS/profile fixes did not resolve that wait.
- The UI process now uses DEVNULL stdin instead of inheriting the desktop parent
  control pipe. The backend retains its separate PIPE for graceful shutdown.
- The integration fixture explicitly reads frontend stdin before listening: EOF
  must arrive while the outer desktop pipe stays open. It verifies both bound
  ports, readiness, backend graceful EOF, child termination and unrelated-process
  survival. Mock-spawn coverage also verifies the DEVNULL argument.
- Added child startup/listening records, child stack dumps and event records to
  timeout diagnostics. Neither tests nor shutdown checks were disabled.
- Local suite and source hashes pass. Windows CI must confirm the original
  platform-specific timeout is resolved; GitHub API still returns 404 locally.

### npm lifecycle recursion fix — 19 October 2026

- DESKTOP's `prepare` npm lifecycle called build_desktop.py, whose dependency
  installation called `npm ci` in DESKTOP again. Renamed the explicit helper to
  `desktop:prepare` to remove the recursion, without disabling dependency scripts.
- A real local `npm ci` completed in five seconds, installed three packages and
  reported zero vulnerabilities; it did not launch Python/application packaging.
- Added a regression against install-time packaging lifecycle hooks. All 167
  backend tests pass locally (two expected skips), inventory hashes pass and
  whitespace checks pass. Windows installer success still needs a new CI run.

### Windows HALCON setup dialog — 19 October 2026

- Added environment-first discovery and private persistent runtime/licence paths,
  with native Windows Forms folder/file selectors (no new Python GUI dependency).
- Missing installation/licence paths and HALCON health rejection open the dialog;
  Save & retry launches fresh owned services. Cancel stops startup. HALCON's error
  is carried in an additive health field, including #2036/#2042 licence errors.
- The desktop startup deadline pauses while its owned setup dialog is open;
  process-exit and desktop-close checks remain active. HALCON/algorithm code,
  native DLLs and authentication rules are unchanged.
- Validated 174 backend tests (two expected skips), seven Rust tests, formatting
  and native manifest checks. New tests cover saved paths, environment precedence,
  invalid inputs, expiry messages, cancel and fresh-service retry. Actual Windows
  Forms rendering and licensed runtime acceptance require Windows verification.

### Modular backend refactor — 22 October 2026

- Split HTTP implementations into eleven capability modules and Pydantic models
  into capability files. Legacy model imports and route lookups remain available.
  The complete generated OpenAPI digest matches the pre-refactor baseline:
  `81e46085d4b806d9f90e466ecd13b7216bc4179094436e061d8846b0b279a3d1`.
- Extracted native bridge loading, focus metric functions, registration estimates,
  recording codecs/overlays, filters, recovery journal and JSONL persistence.
- Added bounded dedicated inference, recording, analysis, IO and maintenance
  workers, cancellation-safe drain and job/executor shutdown. Per-frame recording
  still commits before publication/next-frame admission. No uncontrolled parallel
  HALCON calls, dropped recordings or changed live acknowledgement policy.
- SQLite now has WAL/FULL durability, busy timeout, foreign-key enforcement,
  case-insensitive account lookup indexing and idempotent versioned migrations.
  Existing account hashes/roles and history storage formats remain unchanged.
- Added a lazy engine protocol/registry and an explicitly disabled YOLOv8 adapter.
  No model, ML dependency, synthetic detection or automatic fallback was added.
- Added architecture documentation and CI lint/format checks. Local checks cover
  worker isolation, queue backpressure, repeated cancellation, shutdown drain,
  SQLite preservation/indexing, atomic write failure, JSONL tails and API parity.
- No frontend, native HALCON source, DLL/SO, licence or live account/history data
  was changed. A fresh installer build and Windows/real-HALCON acceptance are
  still required; old packaged binaries do not acquire source changes by themselves.
- Final local validation: 185 tests passed with two expected skips; Ruff lint,
  formatting across 85 application modules, compile checks and release inventory
  hashes passed. This does not certify a newly built Windows installer or real
  hardware/inference throughput.

### Linux AppImage external-runtime fix — 22 October 2026

- Reproduced linuxdeploy's failure against a diagnostic COPY of the DSM bridge
  whose build-machine RUNPATH was removed: `libhalconcpp.so.26.05.0` and
  `libhdevenginecpp.so.26.05.0` could not be resolved, as on the unlicensed CI host.
  No manifest-guarded input library was modified.
- Set Linux-only `LINUXDEPLOY_EXCLUDED_LIBRARIES` patterns for `libhalcon*.so*`
  and `libhdevengine*.so*`, preserving other explicit exclusions. The same
  dependency test changed from failure to success without installing HALCON.
  Ordinary missing dependencies still fail; runtime licence checks are unchanged.
- A full local AppImage packaging-only smoke test with an EXISTING Linux binary
  succeeded (204.26 MiB). This is packaging evidence, not a fresh application
  compilation or proof of Ubuntu 22.04/hardware acceptance. The generated AppDir
  contains our bridge but no copied HALCON/HDevEngine runtime libraries.
- Added an AppDir guard to reject accidental HALCON runtime redistribution and
  enabled verbose Linux packaging output. No Windows-specific build path changed.
- 190 tests completed, with two expected skips; source/native hashes, lint,
  whitespace and prepared-package checks passed. GitHub must confirm the fresh
  Ubuntu runner build. Evidence is in ignored
  `build-cache/appimage-diagnostics/missing-runtime-reproduction.json` and
  `build-cache/appimage-diagnostics/fixed-packaging.log`.
