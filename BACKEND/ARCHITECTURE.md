# Backend architecture and extension guide

Updated: 22 October 2026. The production default remains the real DSM HALCON
four-illumination engine. No native algorithm, defect decision, API URL or UI
response schema was replaced during this refactor.

## Deployment model

This is a **modular, single-process backend**, not a collection of network
microservices. That is deliberate for the existing offline desktop application:
one launcher owns one API, one native engine and one ordered recording writer.
Capability modules provide separation without network/broker latency, multiple
installers or distributed transaction failures.

Do not run multiple Uvicorn workers or separate recording/API processes against
the same writable data directory. Inspection streams, frame locks, active jobs
and the existing shared operation/session state are process-local. A future
network-service extraction needs external job ownership, authentication/session
design, durable events and inter-process locking; adding more workers alone is
not a safe scaling mechanism.

## Source organization

```text
app/
  api/
    routes.py                 composition + legacy read-only imports
    dependencies.py           permissions and catalog lookup helpers
    endpoints/                auth, system, camera, configuration, datasets,
                              inspection, history, focus, reports, registration,
                              and WebSocket streams
  models/
    schemas.py                compatibility exports, not duplicate models
    auth.py, camera.py, ...   capability-specific Pydantic contracts
  engines/
    contracts.py              typed InspectionEngine protocol
    registry.py               explicit, lazy provider registration
    native_halcon.py          DLL/SO loading, health, native ABI
    halcon.py                 replaceable production bridge provider
    yolov8.py                 disabled future detection adapter
  algorithms/
    focus/                    brightness, contrast, sharpness and decode dispatch
    registration/             offline compatibility estimate only
  recording/
    filters.py                position/result/class selection
    journal.py                recovery of staged transfers
    images.py                 BMP/TIFF encoding and actual defect overlays
  persistence/
    database.py               per-operation SQLite connections, WAL configuration
    migrations.py             idempotent account schema migrations
    results.py                existing JSONL writer and bounded-memory tail reader
  core/
    workers.py                bounded, dedicated executor lanes
    config.py                 settings and receiving-PC path discovery
    runtime_paths.py          separation of bundled files and machine data
  services/                   workflows, scheduling, storage quotas, live jobs,
                              registration archives, reports and account policy
```

Existing `app.models.schemas` imports still refer to the same model classes via
re-exports. Existing route-function lookups remain readable through
`app.api.routes`; new code and tests should import the owning endpoint module.
Mocks must patch the module that owns an implementation, not its legacy facade.

## Change one capability

| Change | Owning source |
| --- | --- |
| HALCON runtime/ABI loading | `app/engines/native_halcon.py` |
| HALCON image/result orchestration | `app/services/halcon_adapter.py` |
| HDevelop inspection procedure | `HALCON-EXPORT/DSM BV 4Cam/DSM_BV.hdev` and `.hdpl` in release root |
| Focus brightness | `app/algorithms/focus/brightness.py` |
| Focus contrast | `app/algorithms/focus/contrast.py` |
| Focus sharpness | `app/algorithms/focus/sharpness.py` |
| Focus thresholds, role visibility, tabs | `app/services/focus_checks.py`, `app/models/focus.py` |
| Registration calculation | `app/algorithms/registration/offline_estimate.py` |
| Registration current/Inbox/Outbox/archive policy | `app/services/registration_service.py` |
| Recording overlays or image encoding | `app/recording/images.py` |
| Recording selection | `app/recording/filters.py` |
| Recording quotas or automation | `app/services/storage_service.py`, `storage_schedule.py` |
| Account schema | `app/persistence/migrations.py` |
| Future ML provider | `app/engines/yolov8.py` |

Preserve the function signatures and normalized output contract when replacing
an implementation. Stop inspection first, run tests, then restart the backend.
This is not live arbitrary-code loading: Python modules in a frozen Windows EXE
require rebuilding the installer. An HDevelop/native change also requires the
normal native manifest review and any necessary bridge rebuild; do not bypass
the release hashes.

Registration retains its explicitly unverified compatibility estimate and is
not applied to DSM calibration. Focus geometry that the connected algorithm
does not measure remains unavailable; no dummy calibrated results were added.

## Worker and frame lifecycle

| Lane | Threads | Responsibility |
| --- | ---: | --- |
| inference | 1 | Ordered real HALCON calls |
| recording | 1 | Result append and ordered recording/storage commits |
| analysis | 2 | Independent focus and registration work |
| io | 2 | Four-frame request input copying |
| maintenance | 1 | Storage schedule/statistics ticks |

Executors start lazily. Before submitting, an async semaphore limits accepted
running/queued work to twice the lane's thread count per API event loop. Further
requests wait rather than building an unbounded executor queue. These are OS
worker threads, not one unbounded thread per image or client.

The frame sequence remains:

1. Accept one logical lens containing H/D/N/P illumination paths.
2. Enter the shared frame transaction; run one native inference.
3. Commit its result and selected raw/annotated recording on the recording lane.
4. Publish the matching live frame, history progress and result event.
5. Admit the next frame.

Different capabilities can run in their own lanes concurrently. The next lens
does **not** overtake the previous lens's recording commit. This intentionally
preserves the existing WT History/WT View/canvas synchronization, quota order
and error behavior. A fully overlapped inference/recording pipeline would need
a durable spool and a changed acknowledgement policy; it was not silently added.

Cancellation waits for an accepted native/file operation to finish before
releasing its frame or deleting temporary inputs, including repeated cancellation.
Shutdown stops job producers, drains accepted work and joins the executors.
Changing recording filters is locked against an in-progress recording transaction.

Threads keep blocking work away from the event loop; they do not imply linear
CPU/GPU speedup. No numerical HALCON speedup is claimed without a licensed
reference-dataset benchmark.

## Data compatibility

```text
data/
  config.json, halcon-setup.json, ui-preferences.json
  halcon/                     local runtime paths/licence/algorithms
  storage/
    application.sqlite3       existing accounts and migration versions
    catalogs/                 existing JSON dataset manifests
    results/                  existing per-dataset JSONL results
    uploads/, previews/       unchanged input and preview layout
    optimization_pending/     recoverable recording spool/journal
    registration/             per-head estimates/current result
    Inbox/, Outbox/           unchanged configuration exchange layout
    logs/, statistics/        existing logs and periodic CSVs
```

SQLite uses short-lived connections per operation (never one shared connection
across threads), foreign keys, a 15-second busy timeout and WAL with FULL
synchronous commits. A case-insensitive account index matches the lookup query.
The migration retains existing account names, password hashes, roles, active
flags and timestamps, and records its version in `schema_migrations`. No default
passwords or privileged accounts are introduced.

Catalogs/results were **not** mass-converted into SQLite. Their on-disk contract
is used by history, exports and support tools and remains intact. Positive-limit
result reads keep only the requested tail in memory instead of loading the whole
JSONL file. Accounts/settings/history were not cleared or moved.

Back up a running WAL database with SQLite's backup API, or close every app
instance before copying the database. Do not copy only the live main DB while
ignoring its `-wal`/`-shm` files. Prefer a local disk for the account database;
WAL is not a network-filesystem coordination solution.

## Future YOLOv8 integration

`YoloV8Engine` is a deliberately disabled adapter, not working ML inference.
It raises a clear error if explicitly selected internally. HALCON remains the
default, and no new frontend/API engine-selector contract was introduced.

To implement ML later:

1. Supply approved local weights, class labels, illumination selection and
   confidence policy. Do not auto-download a model during startup.
2. Replace `app/engines/yolov8.py` with an `InspectionEngine` implementation.
   Initialize/cache the model once per provider, not once per frame.
3. Return `status`, `defects` and `measurements` using the existing validated
   native result contract. Each defect needs its class/confidence and genuine
   normalized geometry; define camera/registered-coordinate mapping explicitly.
4. Add model validation, error/latency/resource tests and approved dependency
   versions. Update PyInstaller rules: the current HALCON-only build excludes
   NumPy and does not ship ultralytics, Torch or GPU runtimes.
5. Deliberately wire engine selection and readiness through the application;
   review how HALCON licence startup should behave for ML-only deployments.

Never convert a missing model, failed inference or unknown class into OK.

## Validation and maintenance

```sh
python -m pip install -r requirements-dev.txt
python -m ruff check app
python -m ruff format --check app
python -m unittest discover -s tests
```

Run the release's `python scripts/check_release.py` from its root as well.
Windows/Linux GitHub jobs enforce lint, format, test and packaging checks.
The OpenAPI regression hashes the pre-refactor contract, covering existing URLs,
methods, request/response schemas and constraints. New worker/SQLite/provider
tests use temporary data and fake engines; they do not certify HALCON accuracy,
camera/PLC integration, Windows UI rendering or real hardware throughput.
