# BV 4CAM — Final Application

## Inspecting fewer illuminations

ML detection, classification and ML-only pipelines can inspect one, two or
three illumination images. Configure each selected model's required channels
in Settings → Inspection model → Configure model to match the trained modality.
Every configured channel must be present; a multi-stage pipeline needs the union
of its models' required channels. Missing required inputs fail explicitly.

Folder uploads and `/api/v1/inspect/frame` accept partial sets. Frame multipart
fields retain their existing mapping: `bright_field` = h (Telecentric),
`dark_field` = d, `spot` = n (Diffuse), `phase_contrast` = p. At least one image
is required. No missing image is copied, synthesized or renamed. Results from
partial sets record their available/unavailable channels and inspection scope;
they are not proof of four-illumination coverage. The current DSM HALCON bridge,
Both mode and any pipeline containing HALCON still require all four real inputs.

## Storage location and model ranking

New Windows installations ask for the workstation data folder in setup. Linux
packages ask on first launch (AppImage users need `zenity`). This folder holds
the configuration, account/history database, uploads, previews, snapshots,
inspection image copies, recordings, reports and logs. Only a small
`storage-location.txt` locator remains in the OS application-data directory.
An unavailable chosen drive stops startup instead of silently saving elsewhere.
Updates preserve the existing location and data; relocating old data requires a
separate, backed-up migration. `LENS_DATA_DIR` and existing portable deployments
remain supported. New installs seed exports to the selected data folder;
existing customized export destinations are not overwritten.

In **Settings → Inspection model**, select any one, two or all three of
ML detection, classification and HALCON rule-based inspection. Use the arrow
buttons to order selected models, then Apply. **Run selected models in parallel**
starts each engine on its own worker for the same lens. The listed order controls
result display. **Run all selected models in order** executes stages sequentially.
**Filter chain** stops at the first NOK and reports later stages as skipped.
Any NOK takes precedence over WARN. Engine errors fail inspection. Each mode
preserves findings and records each executed stage's timing. Settings cannot
change during active inspection. A pipeline containing
HALCON still requires its authorized runtime; both ML families validate their
own configured local model files. Existing deployments without explicit
pipeline settings retain their previous single/parallel-combined behavior.

## Workstation tools

**Settings → Workstation** adds the following local/offline tools:

- **Inspection recipes:** Administrator snapshots in idle Setup save the applied
  pipeline, portable model settings and supported parameters from connected
  cameras. Version 1 pipeline-only imports still work. Version 2 exports record
  a weights checksum while leaving the model file, Python executable and device
  selection on the receiving PC. Configure the corresponding local model first.
  Use **Preview**, review the differences, then **Activate recipe**. Camera
  parameters apply to connected head/illumination assignments for the current
  session. The station keeps previous active model/camera settings under
  `storage/recipe-rollbacks/` for reviewed recovery. The ZIP metadata restore
  tools do not restore or activate recipes automatically.
- **Health & storage:** read-only five-second snapshots show configuration
  readiness, inference execution/queue times, recording backlog/failures,
  connected-camera count and configured disk destinations. A configured model
  is not necessarily loaded or accuracy-validated. Service/Admin users in Setup
  can test write access and retry retained failed recordings after correcting
  the original destination. Retries never change the frozen destination or
  count successfully stored lenses twice.
  Retention planning previews older catalog/result/preview metadata only; it
  protects recently reinspected datasets and does not delete shared source
  images, recordings, snapshots or history. Automatic deletion is not enabled.
- **History & reports:** filter recorded results by dataset, WT, result, defect,
  engine and timezone-aware date interval. An incremental, rebuildable SQLite
  read index leaves canonical JSONL result commits unchanged. CSV export covers
  the applied filters, not just the visible page, and explicitly rejects incomplete
  history or exports over 50,000 rows/16 MiB rather than silently truncating.
- **Metadata backup:** Administrator-only, idle Setup creates a private ZIP of
  supported configuration, account and inspection-history metadata. It is not an
  image backup: raw images, previews, recordings, model weights, HALCON runtime
  and licences are excluded. Validation verifies a package without replacing
  workstation files. Full image backup and destructive restore remain separate
  maintenance procedures.
- **My password:** a signed-in user can change their own password using their
  current password. Strong passwords are required; other sessions are revoked.
  Account roles and existing default provisioning are not changed.

The Current Lens header in both layouts has a **Model results and timings** action.
New ordered-pipeline results retain each stage's verdict, execution and queue time,
findings, skipped reason and configuration fingerprint. A configuration fingerprint
is not a checksum of model weights; legacy records never gain invented timings.
Support bundles contain allowlisted counters/version information, not raw logs,
accounts, machine paths, images or licence contents. Real camera/PLC operation,
accuracy, performance targets and full-shift endurance still require acceptance
testing on the inspection workstation.

Packaged builds include a small `halcon-worker` resource directory containing
the isolated native worker and its Python runtime. Always install/copy the
complete package; replacing only `lens-service.exe` is insufficient. Native
workers no longer extract and restart the full backend/frontend archive.
The build runs a real frozen-worker IPC check (without loading HALCON or a
licence) before making the installer. HALCON and licence checks remain mandatory
on the inspection PC; this bootstrap check does not certify inference.

On Windows the worker launch temporarily clears inherited standard input and
restores it after spawning, leaving the backend's shutdown pipe open and usable.
The frozen build check recreates that open shutdown pipe to catch startup hangs.
The managed Windows backend also loads NumPy before starting its shutdown reader,
so the first camera connection does not perform that initialization against a
pipe already being read. These changes do not relax HALCON licence validation.

This folder is the working source for browser development, native desktop
development, and Windows/Linux installer builds. The original release folder
is unchanged. All app paths are resolved from this checkout, including when
its directory name contains spaces.

## Dataset imports and inspection runs

Dataset imports require an Operator-level session. The desktop application and
the loopback development server can read local folders directly. For a backend
served to other computers, set `DATASET_IMPORT_ROOTS` to a JSON list of absolute
directories. For example, in the backend's environment:

```dotenv
DATASET_IMPORT_ROOTS='["D:/Inspection Data","E:/Incoming Lenses"]'
```

Use the same allowlist when exposing a loopback backend through a proxy or
tunnel. In the standalone JSON configuration, use the `dataset_import_roots`
key. Set `ALLOW_ARBITRARY_LOCAL_PATHS=false` to disable server-folder browsing
and direct reads entirely. Browser folder and ZIP uploads remain available to
signed-in operators.

Each batch has its own run ID and result file. **Stop inspection** finishes
the current lens. **Resume inspection** continues that stopped run from its
next lens, including after an application restart. **Reinspect dataset**
starts a separate run from the first lens. Open **Runs** to download past
completed results or start over instead of resuming. A rerun replaces the
dataset's default results only after it completes successfully.

## Develop on Linux

Use Python 3.12/3.13 and Node.js 22+ (Rust is needed for desktop preview).

```bash
cd '/media/k/ML-PROJECTS1/BV-4CAM-APPLICATION/Final Application'
./Develop-Linux.sh setup       # once, installs isolated dependencies
./Develop-Linux.sh browser     # Chrome + hot-reload backend/frontend
```

To see the same running application in Chrome **and** a native desktop window:

```bash
./Develop-Linux.sh desktop
```

Starting browser/desktop development automatically stops the previous development
session and orphaned frontend/backend servers belonging to **this checkout**.
Unrelated applications using the requested ports are left alone and reported.
Closing the development desktop or pressing Ctrl+C
stops its owned services; it does not kill unrelated servers. Logs are in
`data/logs/development-*.log`. Default URL: <http://127.0.0.1:3000>.
OS-owned workspace/restart locks prevent two development compilers or setup tasks
from writing the same workspace simultaneously, even on different ports.
Development uses `.next-development`, separately from normal
Next and installer output. This prevents missing image routes/chunks caused by
two compilers overwriting the same build files. After a crash, the OS releases
the lock automatically; there is no stale PID to delete or unrelated process to kill.
Use `python scripts/develop.py --help` for different ports, data directories,
an explicit Node executable, or `--no-browser`.

## Develop on Windows

Install Python 3.12 x64, Node.js 22+, and (for desktop preview) native Rust and
the Windows Tauri build prerequisites. From this folder in PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File .\Develop-Windows.ps1 -Mode setup
powershell -ExecutionPolicy Bypass -File .\Develop-Windows.ps1 -Mode browser
# Or Chrome + desktop:
powershell -ExecutionPolicy Bypass -File .\Develop-Windows.ps1 -Mode desktop
```

Linux desktop compilation requires GTK 3 / WebKitGTK 4.1 development packages.
If missing, see the Linux prerequisites in `.github/workflows/desktop-build.yml`.
This workstation also has an ignored, locally extracted header cache under
`build-cache/linux-dev`; other machines must install their own prerequisites.

## What to edit

| Folder | Purpose |
| --- | --- |
| `FRONTEND/NEW/src` | React/Next UI; hot-reloads in Chrome and the desktop preview |
| `BACKEND/app` | FastAPI routes, services, algorithms and persistence; hot-reloads |
| `DESKTOP/src-tauri/src` | Native Tauri shell; debug builds can attach to local development services |
| `HALCON-EXPORT` | Raw HALCON algorithms, bridge C++ and CMake build instructions |
| `NATIVE/windows-x64`, `NATIVE/linux-x64` | Verified Windows DLL and Linux SO bridge inputs |
| `scripts/build_desktop.py` | Production installer build entry point |
| `.github/workflows/desktop-build.yml` | Native Windows and Linux GitHub builds |
| `data` | Ignored private local settings, accounts, results and licence selection |

Developer desktop preview is windowed and closable, with normal development
shortcuts. **Release builds ignore developer attachment variables** and retain
fullscreen/admin-only exit. Browser routes and backend contracts are unchanged.

## Inference and background image storage

The `bv4cam-inference` coordinator serializes each complete lens transaction.
It dispatches to lazy, persistent, single-owner lanes for HALCON
(`bv4cam-rule-based`), detection (`bv4cam-ml`) and classification
(`bv4cam-classification`). Parallel mode waits for every selected model to finish
before merging results, committing history and publishing live output. Failure
and cancellation also drain accepted branches before temporary inputs are removed.

Each lane admits at most one running and one queued callback. Native/model
instances are not accessed concurrently. `EngineWorkers` owns queue backpressure,
context propagation, branch timings and lifecycle in one module. Registry reset
waits for active engine calls, pauses new admissions, closes all model resources
and stops their worker threads before a clean lazy restart. A failed cleanup
blocks inference until cleanup succeeds or the service restarts, rather than
starting a second model beside a potentially orphaned instance. Recording drain
and executor cleanup still run if model cleanup fails during normal shutdown.

`/api/v1/health` includes `inference_workers` (per-lane running/queued/waiting,
completed/failed callbacks and last execution/queue times). Both-mode measurements
include `rule_based_ms`, `ml_engine_ms`, `combined_wall_ms`, `rule_queue_ms` and
`ml_queue_ms`. These are measured wall times, not sums of concurrent branches.
Existing per-lens UI timings still cover the whole inspection call.

The persistent ML subprocess uses serialized request/reply access, bounded IPC,
an 8 MiB reply limit and the configured request timeout. A crashed/timed-out
worker fails that lens explicitly; it is recreated before the **next** lens, not
silently retried on the current frame. Model errors do not turn into OK results.
Reader threads and child processes are stopped on cleanup, including with full
reply queues. YOLO's CPU thread budget defaults to **2**, adjustable under
Settings → Configure model or `cpu_threads` in `ml-inspection.json`; OpenCV uses
one preprocessing thread. Classification retains its own CPU-thread setting.
Framework cold initialization and HALCON's internal native parallelism can use
additional resources; separate lanes do not reserve dedicated physical cores.

For production, run **one backend process per station**: its frame coordinator,
native bridge and live event state are process-local. Multiple Uvicorn workers
would create independent coordinators and models, not a safe shared camera queue.
Use the packaged launcher/`run.py` defaults. Validate sustained recording, target
hardware, licence recovery and emergency shutdown on the actual workstation
before production acceptance. HALCON now executes in a supervised process, so a
native timeout can be contained without trying to kill an ordinary Python thread.
No long-duration soak or hardware certification is
implied by unit tests or a small local timing comparison.

HALCON keeps its dedicated, ordered inference worker. Each completed lens commits
its result and a small queue record before publishing live output. Copying raw
frames, drawing overlays on all four illuminations, PNG encoding and sidecars run
on a separate `bv4cam-image-writer` thread with lower OS scheduling priority
(best effort on Windows/Linux). No decoded image arrays accumulate in the queue.
Overlay PNGs use fast, lossless compression; raw image bytes are unchanged.
When an output directory is configured, `Inspection Images` groups each run by
UTC timestamp and result class. Passed lenses go in `good`. Failed lenses go
in their defect class folders, with bounding boxes for defects that report a
location. Multi-class results also appear as links under `_combinations`.
Dataset and camera inspections use the durable writer for these copies. They do
not count toward Image Filter quotas. The standalone frame upload saves before
returning so its temporary source images can be cleaned up.
Image Filter recordings use the same class folders and keep their `raw` and
`defects` subfolders, including inspection metadata.

The existing Image Filter / Storage controls still select the destination,
positions, classes and quotas. Pending frames reserve quotas immediately, so a
slow disk cannot overfill a quota. Each request freezes its destination, metadata
and inspection result. **Stop storage** stops accepting new frames; accepted
requests finish in the background. An inspection job can complete while image
saving is still catching up. Saved counters reflect completed exports, and
System Messages reports queue completion and failures.

Queue records live in `recording_queue.sqlite3` inside the configured backend
storage directory. Older queue schemas upgrade automatically in a transaction;
a `recording_queue.pre-v2-*.sqlite3` backup is preserved before upgrading.
Normal shutdown drains the writer; interrupted or failed
requests are retained and retried on backend restart. Keep their source images
available until saving finishes. Clearing history is blocked while recordings
still own those sources. Correct disk/path/source errors shown in System Messages
before restarting to retry failed requests.

The disk-backed queue accepts at most 2,048 outstanding save requests, including
failed requests and `Inspection Images` copies. If storage cannot keep up indefinitely, a full queue explicitly
fails the inspection job instead of silently losing selected frames or growing
memory without limit. Inference no longer waits for image export, but the two
workers still share physical CPU, memory and disk bandwidth; identical native
inference timings cannot be guaranteed on a saturated machine. A separate fast
storage drive is useful for sustained recording.

## Epoch-54 paired detection

New offline packages carry the 27-class Epoch 54 checkpoint. The deployment
INI applies separate thresholds to ILL #1 (`h`) and ILL #4 (`p`) of the
same lens. See [configuration, validation and rollback](BACKEND/EPOCH54_INTEGRATION.md).

### Legacy Epoch-49 detection

Backend resource limits, completed-job archival, upload isolation, large-history
reads and production acceptance checks are documented in
[BACKEND/PRODUCTION.md](BACKEND/PRODUCTION.md). No algorithm accuracy settings are
changed by these infrastructure optimizations.

In **Setup**, sign in as Service/Administrator and open **Settings → Inspection
model**. Choose **ML detection**, **Classification**, and **Rule-based**. Select
**Run selected models in parallel**, then Apply. The applied selection covers batch,
single-lens and camera inspection. HALCON requires all four illuminations.

Epoch-49 uses only numbered TIFF illumination `#1` (`h`, Telecentric) at
1536 × 1536 with square padding, FP32 and test-time augmentation off. The result
keeps all available illumination views. YOLO boxes appear on `h`. AB (Air bubble),
CS (Cuvette scratch), DC (Dirty cuvette), FL (Folder Lens), and TM (Toric mark)
are OK and use green boxes. All other configured classes are NOK and use
red boxes. A detection at or above its configured threshold is accepted. Any
accepted NOK class makes the detector NOK. Accepted OK classes alone make it OK.
The detector returns WARN when it accepts no boxes. The final lens verdict also
includes the other selected engines.

To configure Epoch-49 on a workstation, copy
[the saved Epoch 49 detection template](BACKEND/config/ml-inspection.epoch49.ini) to
`config/ml-inspection.ini` inside the workstation data folder. Put the trusted
checkpoint at `models/ml/epoch49.pt` in that folder or set `model_path` to its
absolute path. Set `python_executable` to the workstation's ML Python if needed.
When this INI is present, detection uses it. Existing installations without it
use their `config/ml-inspection.json`.

While inspection is idle, update `model_path` or replace the weights file to swap
the model. Edit each `[classes]` row as `class = threshold, OK` or
`class = threshold, NOK`. Keep the rows in the replacement checkpoint's class
order. The next inspection reads the INI and picks up replaced weights. The
global `confidence` must be at or below the lowest class threshold. **Configure
model** in Settings reads and saves the same active configuration file.

An external `python_executable` must have PyTorch, Ultralytics and Pydantic.
Packaged apps bundle the worker adapter. Install the runtime and weights on the
workstation. The worker receives image paths and returns JSON. Weights remain
loaded across lenses, and the worker closes with the backend. Diagnostics
are in `data/logs/ml-worker.log`. An empty `python_executable` uses the backend's
own environment when its optional ML dependencies are installed.

For another Windows/Linux workstation, create a suitable Python environment,
install the appropriate [PyTorch CPU/CUDA wheels](https://pytorch.org/get-started/previous-versions/),
then `python -m pip install -r BACKEND/requirements-ml.txt`, and set the absolute
Python path in its local ML config. [Ultralytics prediction options](https://docs.ultralytics.com/modes/predict/)
describe the inference flags. Copy the weights separately; replacing them or
editing ML config reloads the model on the next lens. Only load trusted checkpoints.

### Classification and model management

**Settings → Inspection model → Model configuration** selects which model to
edit. Use the model checkboxes and **Apply** to activate a pipeline.

**Configure model** manages model/Python paths on the backend computer, device,
timeout, illuminations, thresholds and class OK/NOK outcomes. It also exposes
YOLO inference options and classification preprocessing. **Save model
configuration** saves that model's settings separately from the active engine choice.
Setup + Service/Administrator permission is required to save. Changes during an
inspection and stale edits from another session are rejected. Model workers reload
after a successful configuration save; the ordered inference lane and background
recording queue remain separate. Relative model paths use `data/`.

In **Settings → Inspection model**, enable **ML Detection**, choose **Without
tiling** or **With tiling** inside its card, then click **Apply**. The pipeline has
one detection stage. The **Configure** button on the card opens the selected
method’s settings. Standard uses `config/ml-inspection.ini` and `models/ml/`;
Tiled uses `config/ml-inspection-tiled.ini` and `models/ml-tiled/last.pt`.
The tiled profile processes #1 and #4 by default, with four overlapping
1120 × 1344 crops per image and same-class suppression at IoU 0.50.

`Checkpoint-0148.hdf5` uses only illumination **#1 (`h`, Telecentric)**. The
configuration follows the supplied threshold script with PIL grayscale,
TensorFlow area resize to
576 × 672, mean 63.367997287092855 and standard deviation 79.58048885600807.
The Non Circular Lens threshold is 0.90. The other thresholds are 0.50, with argmax fallback when no class meets its threshold. **Good Lens** at index 7
is OK. The other 11 classes are NOK. Classification reports a class and score
for #1, while detection supplies the bounding boxes.

The shipped classification profile expects the trusted checkpoint at
`models/classification/Checkpoint-0148.hdf5` relative to the workstation data
folder. The active settings live in `config/classification-inspection.json`.
Set the model and Python paths in Configure model. Use a separate **Python 3.11**
environment with `BACKEND/requirements-classification.txt`. TensorFlow and model
weights are installed separately from the app.

Frozen TensorFlow models use float32 tensors `x:0` and `Identity:0`. The loader
also accepts Keras checkpoints. When swapping models, enter the replacement's
trained output order and preprocessing in Configure model and confirm the
mapping before activating the classifier. Existing station settings are seeded
only when the configuration file is absent.

## Storage location and Focus Check

In **Setup**, open **Settings → General & storage** and set **Output folder**
to an absolute path on the inspection PC. New inspection originals, lens
snapshot ZIPs, image-storage recordings, Focus exports and desktop downloads
use subfolders there. The station keeps its accounts and result catalogs in its
existing data directory. Existing images stay readable at their saved paths.

Use **Focus Check** on the selected lens, or **Open snapshot ZIP** in Focus.
Focus also accepts individual BMP, TIFF and camera PNG images, and can snap
a connected head in Setup. Run a check on the available illuminations. A
Service or Administrator can edit shared or per-camera evaluation limits
and apply exposure and gain to connected cameras in Setup. Calibrated jig
measurements require the station's ImageComparingTool procedure and calibration.

## Offline hardware commissioning

The camera and backend run on the **same Windows/Linux PC**. Open **Settings →
Hardware**, sign in as Service/Administrator and switch to **Setup**. Nothing
connects or triggers automatically on startup.

1. Install Basler pylon and the transport/device drivers on the camera PC.
   Source development uses `BACKEND/requirements-hardware.txt`; the development
   setup and new installer builds include the pinned pypylon/NumPy dependencies.
   Application operation does not download software or require internet access.
2. Close the camera connection in pylon Viewer. Press **Discover**, choose the
   discovered serial and save its assignment. For the supplied Camera 1 use
   serial **25510735**, Head 1, **Diffuse Bright Field (n)**. Discovery order is
   never used as camera identity.
3. Press **Connect** to open the camera for test acquisition. Existing ROI and pixel format
   are retained; the complete acquired image is displayed without CSS cropping.
   Exposure/gain use the camera's actual limits; unsupported/read-only features
   are disabled. **Apply to camera** changes the current device, not its persistent
   power-on user set or a PFS backup. Disconnect before editing assignments.
   Mono8/Mono16 keep their samples; other monochrome formats are encoded as
   16-bit PNG, while color/Bayer previews are converted to RGB8. Validate pixel
   format/preprocessing against the trained model before accepting decisions.
4. **Snap** shows a bounded-memory PNG preview without adding a dataset/tray.
   **Snap & inspect** acquires a fresh frame and performs an explicit ML test on
   its true illumination. It saves the source, result and scope metadata, uses
   the existing inference/recording lanes, and publishes through the same live
   dashboard stream. Positions fill the configured tray capacity before the next
   camera test tray starts; its cursor is saved across service restarts.
5. **Disconnect** releases the SDK handle. Each snapshot restores its temporary
   acquisition settings. Shutdown also closes owned cameras.

### Four-camera head test

The supplied station wiring is available through **Load 4-camera setup**. This
loads an editable **draft**, not a connection or automatic configuration change.
Review it, then press **Save assignments**. Existing saved settings are untouched
until you save; controller assignments and other heads are retained. No camera/NIC
IP is changed.

| Camera | Serial | Illumination | Channel | Reference camera IP |
| --- | --- | --- | --- | --- |
| 1 | 25510735 | Diffuse Bright Field | n | 192.168.11.2 |
| 2 | 25502117 | Telecentric | h | 192.168.12.2 |
| 3 | 25634402 | Phase Contrast | p | 192.168.13.2 |
| 4 | 25502118 | Dark Field | d | 192.168.14.2 |

1. Select **4-camera head**, then **Connect head**. All four enabled illumination
   assignments must exist for the selected head. A connection failure releases
   only connections opened by that action, preserving pre-existing connections.
   Close pylon Viewer's camera connection first (Camera 1 was shown as “In use”).
2. **Snap head** arms Telecentric, Phase Contrast and Dark Field with
   **Trigger Mode On**, rising-edge Frame Start at Line 1. It then starts one
   Diffuse exposure with **Trigger Mode Off** and **Acquisition Mode SingleFrame**. Diffuse must
   already have non-inverted **Exposure Active** output on **Line 2**. The
   station wiring must deliver the exposure and lighting triggers to the other
   cameras. The preview appears only when the entire set arrives.
3. **Inspect head** takes a fresh set and invokes the configured **Station engine**
   (HALCON, ML or Both), or the explicitly selected ML model. Four source images
   form **one lens and one WT position**. The configured tray capacity, durable
   history, background recording queue and existing live dashboard stream apply.
   Individual camera controls remain available through **Single camera**; select
   a camera chip to edit its exposure/gain.
4. **Inspect in loop** starts a fresh four-image inspection after the previous
   one finishes. Each completed inspection saves one WT position. **Stop loop**
   lets the current inspection finish and prevents another capture. The loop
   also stops on an inspection error or when you leave the Hardware panel.

Keep the lens stationary during these camera-triggered tests. Results include a
group ID, per-camera software receive timestamps, serials and total
acquisition/encoding span. PLC/trigger integration and timing validation are
still required for a moving production line. A four-image preview set must fit
the shared 96 MiB cache, otherwise capture fails explicitly without partial output.
HALCON remains subject to a valid installation, bridge and licence on the camera PC.

### Automatic camera inspection

Sign in, open **Dashboard**, and select **Start Automatic**. The backend connects
the lowest-numbered head with four enabled illumination assignments. It captures a
fresh four-camera set for each inspection using the selected station engine and
publishes each completed lens to the live dashboard and WT History. The run
continues when you leave the Dashboard. **Stop Automatic** finishes the current
inspection and switches the station to Setup. A capture or engine error stops the
run and appears on the Dashboard. The landing page displays the operating mode.

Rebuild the Windows application to include these source changes; no existing
installer is modified by editing this checkout.

The selected ML model must be trained/configured for the acquired modality. The
**single-camera** test action restricts its configured channels to those actually
available; no image is duplicated, relabelled, or substituted. Normal uploaded
ML datasets can also contain a single illumination when the model configuration
requires only that illumination. The existing classifier is configured for **h**,
not **n**, and still requires a confirmed class mapping. A mismatched/absent model
fails explicitly. Model thresholds, class verdicts and input preprocessing are
unchanged. Partial-test metadata must not be mistaken for four-camera coverage.

**HALCON and Both still require h/d/n/p.** The exported native DSM algorithm has
a four-image ABI; single-illumination rule inspection needs an actual supported
algorithm/export, not placeholder copies of one frame. A single-camera station
test reports missing inputs rather than manufacturing an OK result; the complete
head test supplies all four real images.

**Controllers** records PLC, lighting and trigger-box assignments, but reports
`adapter-required`. No PLC writes, LED currents, trigger pulses, emergency-stop
logic or synchronized production acquisition are implemented by this first camera
commissioning step. These require the real device protocols, PLC symbol/register
map and machine safety interlocks before connection/control can be enabled.
Registration, Focus and BV Test support uploaded-image workflows;
their old setup JSON is not silently treated as physical camera configuration.

**BV Test** can Snap or Grab from a connected head in Setup. Connect it from
Settings ? Hardware first. Previewing neither creates a tray nor adds history.
Stop Grab and press Evaluate to pass the complete captured set through the
existing BV Test inspection path. Closing BV Test leaves existing station
connections available to their owner.

### Camera registration

Choose a head in Registration, switch to Setup, and load one four-image
square-grid set. Use the image slots, or open **Load** with the grid folder
path. The supplied 12 December 2026 dataset has numbered sets under
`Registration/oklin`. Files `#1` through `#4` correspond to telecentric,
dark field, diffuse, and phase contrast. The telecentric image is the
alignment reference.

**Optical correction** fits a lens-like model. **Global geometry** selects
a rigid, similarity, affine, or projective transform. Both show residuals
on grid boxes held out from fitting. **Aligned** renders the corrected
previews, and **Overlay** shows the telecentric reference in red and the
aligned illumination in cyan. Wheel zoom, drag, and the linked zoom
buttons move all four images together.

For a connected head, **Start live** displays the camera frames while
**Register live grid** fits a captured set. **Verify live** measures
residuals from a fresh capture using the saved alignment. Compare those
errors with the station's acceptance tolerance. The corrected previews and
Inbox/Outbox files are for review. Production inspection continues to use
its original image geometry.

In **Settings ? Hardware ? Single camera**, **Camera PFS backup** exports the
SDK's native feature stream with an identity comment. Validate an unmodified
BV 4CAM export for the same camera and review the requested changes before
applying. The application applies only supported live numeric/boolean camera
features. Unavailable, network, trigger and persistent user-set features are
excluded. The previous native stream is saved under `storage/camera-pfs-backups/`.
Use pylon Viewer for a reviewed vendor-specific feature import or persistent
user-set operation. Release that application's camera connection before testing.

**Auto-logoff** in General & storage is enforced per browser/client alongside
the absolute server session lifetime. An automatic database migration adds an
activity timestamp for existing sessions. Polling and background jobs do not
renew sessions. Accepted inspection and recording work continues after logout.

Assignments live in private backend `storage/hardware.json`; captured inspection
frames use the existing `storage/uploads`, catalogs and results. Previews are
bounded to 96 MiB total; individual captures are capped at 32 megapixels/64 MiB.
Camera SDK work runs on its own bounded worker, separate from inference and
recording. Basler's official documentation is at
<https://docs.baslerweb.com/python-prog-guide> and the pinned binding distribution
at <https://pypi.org/project/pypylon/26.10/>. Retain vendor notices and validate
the new Windows/Linux packages on the target workstation before deployment.

Regression coverage uses disposable data, fake model outputs and the Basler
SDK emulator, not a claim of physical camera or licensed HALCON acceptance.

## Accounts and HALCON

An empty local development account store receives `admin` / `admin123`
(Administrator) and `operator` / `operator123` (Operator), matching the requested
release defaults. Existing accounts are never overwritten. These shared passwords
are weak; do not expose this local workstation to an untrusted network.

Set local HALCON installation/licence paths in ignored `data/config.json`, or
use `HALCONROOT` / `HALCON_ROOT` and `HALCON_LICENSE_FILE`. A valid explicit popup
selection in private `data/halcon-setup.json` takes precedence on later launches,
so another installed HALCON version cannot silently replace that selection.
Missing or moved saved paths fall back to the receiving PC environment. The local native bridge and raw algorithm
paths are initialized automatically. Normal Chrome/desktop launch first checks
the installation and licence paths. Missing or invalid paths open a native setup
popup. If HALCON reports an expired/rejected licence, the popup reopens to select
a renewed licence. **Save and retry** saves the paths privately and starts a fresh
backend to validate the replacement. Cancel stops startup without opening the UI.

Startup timeouts are not proof of licence expiry. If HALCON cannot initialize,
inspect `logs/halcon-worker.log` under the application data directory (normally
`%LOCALAPPDATA%\com.emage.bv4cam\data\logs` on Windows). The bounded, rotated log
records worker startup, DLL loading, native export checks, HALCON health checking
and readiness. Windows workers load `halcon.dll`, `halconcpp.dll` and
`hdevenginecpp.dll` by absolute path from the selected installation before loading
the bridge, retain the DLL handles and verify/log the actual mapped paths. An
already loaded conflicting runtime is rejected with its path; no DLL is forcibly
unloaded and no machine-wide environment setting is changed. Other HALCON
versions can remain installed. `backend.log` and `launcher.log` also retain the startup failure.
Paths may be logged; licence contents and image pixels are never read for these
diagnostics. Startup progress does not extend the configured timeout or bypass
HALCON health. A startup timeout means no image was inspected; an inspection
timeout fails that frame and reaps the worker rather than inventing an OK result.
When sharing support logs, keep them out of Git and do not attach the licence.

The native spawn target imports only standard-library code and IPC definitions
until it acknowledges `worker-started`. Application settings and the native
adapter are then imported lazily with distinct progress stages. If the worker
never acknowledges, `logs/process-bootstrap.log` records frozen Python entry and
entry into `freeze_support`, separate from HALCON/licence validation. No entry
there suggests the child did not reach this Python entrypoint; it does not prove
which OS/bootloader/security component prevented it.

Desktop builds run `lens-service --check-worker-bootstrap` on the actual frozen
Windows/Linux sidecar before packaging. This isolated check uses a temporary data
directory and an intentionally absent bridge: it must reach the native adapter's
missing-file error and reap the child. It requires no SDK/licence, never performs
inspection and never reports HALCON ready. Source unit tests alone are not a
substitute for this packaged check or licensed hardware acceptance on the PC.

For deliberate UI-only development without a ready licence, use
`./Develop-Linux.sh desktop --ui-only` (or `browser --ui-only`); on Windows add
`-UiOnly` to `Develop-Windows.ps1`. This explicit developer option does not fake
HALCON readiness or enable real inference, and does not weaken release startup.
No dummy inference is substituted. The previously supplied evaluation licence
was identified as expiring on 1 November 2026; select a renewed authorized licence.

No inspection history or licence is copied into the public source/installer.
Your original release's private data remains in its original folder. Back up
and deliberately migrate an existing database if that history is needed here.

## Push and get Windows/Linux applications

This checkout retains its history and the GitHub remote
`git@github.com:kundan-ml/BV-4CAM-APPLICATION.git`.

```bash
git status
git add README.md Develop-Linux.sh Develop-Windows.ps1 scripts DESKTOP BACKEND .github .gitignore .vscode
git commit -m "Add unified browser and desktop development workspace"
git push -u origin HEAD
```

Every branch push triggers **Build unsigned desktop applications** in GitHub
Actions. The independent Windows and Linux jobs validate, test and build native
installers. Download artifacts from that run:

- `BV-4CAM-windows-x64-unsigned`: Windows NSIS `*-setup.exe`.
- `BV-4CAM-linux-x64-unsigned`: Linux `.deb` and `.AppImage`.

GitHub builds do not run licensed HALCON inference or publish public Releases.
Private `data/`, licence files, histories, caches and dependencies stay ignored
and are excluded from installer resources. Only the native bridge is included;
each destination needs the matching HALCON runtime and its own valid licence.

Local installer builds (on the target OS) use
`python scripts/build_desktop.py --target linux` or `--target windows`.
Ubuntu cannot natively produce the Windows installer: the GitHub Windows runner
does that part. For packaging details see [README_RELEASE.md](README_RELEASE.md),
and for production fullscreen behavior see [KIOSK.md](KIOSK.md).

## Verified in this folder — 2 November 2026

- Backend: 214 tests ran, 2 expected skips; all remaining tests passed.
- Native debug shell: 10 tests passed; desktop window opened under an isolated
  display and a normal window-close request stopped its owned development services.
- Frontend page, API proxy, both default account logins and live inspection
  WebSocket connection passed against the running development environment.
- Source/native hash checks and TypeScript checks passed. The original release
  folder was not modified. No commit, push or GitHub build was performed here.
- Actual runtime health reports HALCON `#2042: Feature has expired`; select a
  valid renewed licence before real inspection. No inference success is claimed.
- The existing frontend lockfile install reports 4 dependency vulnerabilities
  (3 high, 1 critical). Versions were not force-upgraded during this workspace
  move. Review `npm audit` and test a separate dependency security update before
  exposing the application beyond a trusted local workstation.

### Image rendering recovery — 3 November 2026

The backend returned valid inspection images while the development frontend's
compiled `/api/image` route was missing and returned an HTML 404 page. The route
was recompiled without rerunning inference or modifying completed results.
All four illumination channels now serve full PNG and thumbnail WebP images.
A read-only Chrome check confirmed `canvas-ready`, visible painted pixels,
71 successful image responses, no failed image requests and no JavaScript errors.
The preview/image-proxy regression checks pass. The separate development output
and workspace session lock prevent managed sessions overwriting the same build
files; those prevention changes take effect on the next launcher start.
