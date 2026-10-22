# Lens Inspection Backend v3

## Modular backend architecture

See [ARCHITECTURE.md](ARCHITECTURE.md) for capability modules, replaceable HALCON/
focus/registration algorithms, bounded worker lanes, SQLite migrations, storage
compatibility and the reserved YOLOv8 integration point. Public API contracts and
existing deployment data paths are preserved. Run one backend worker per writable
data directory; these modules are not separate network microservices.

## Portable Windows / Linux application

The new `portable.py` launcher starts the existing API and production frontend
from one packaged application, with writable settings/history beside it in
`data/`. Use `data/config.json` **or** `data/.env`; HALCON paths can be relative
to `data/`. No target-machine Python/Node installation is needed when built
with the bundled Node runtime. HALCON's matching licensed runtime is still
required. Windows and Linux require separate native builds.

Build/run instructions and the folder layout are in
[PORTABLE_DEPLOYMENT.md](PORTABLE_DEPLOYMENT.md). Development `python run.py`
and all existing routes remain available unchanged.

FastAPI backend for the modern lens-inspection HMI. It is fully runnable with stored BMP folders and does **not** require PLC/camera hardware for development.

## Channel convention

- `#1.tif` → **Bright Field**
- `#2.tif` → **Dark Field**
- `#3.tif` → **Spot**
- `#4.tif` → **Phase Contrast**

Images with the same base filename are grouped as one logical lens.

## Run

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python run.py
```

Swagger: `http://localhost:8000/docs`

To use the supplied DSM BV four-camera HALCON algorithm:

```bash
HALCON_BRIDGE_LIB=/absolute/path/to/HALCON-EXPORT/build-dsm/liblens_halcon_dsm_bridge.so python run.py
```

The backend groups the four TIFF files as one logical lens and invokes HALCON
once per lens. The previous filename/hash dummy classifier is no longer used.
Build the bridge for the target operating system and matching installed HALCON
version, with a valid MVTec license; see
`../HALCON-EXPORT/README.md`.

Main APIs cover datasets, inspection jobs/WebSocket progress, WT archive, lens snapshots, image storage/filter settings, camera system, Focus/Lens/Focus+Resolution/Lighting checks, registration Inbox/Outbox workflow, BV test, data-package export, system settings, timeout table, roles, version information and the supplied manual.

See `MANUAL_FEATURE_MATRIX_V3.md` and `INTEGRATION_GUIDE_V3.md`.

## Folder upload limits and inference timing

`POST /api/v1/datasets/upload-folder` accepts up to 20,000 files by default.
Set `MAX_UPLOAD_FILES` in `.env` (4–50,000) to adjust this bounded limit.
The existing `MAX_UPLOAD_MB` limit still applies. Restart `python run.py`
after changing backend code or environment settings.

Each lens executes one synchronized four-camera HALCON bridge call. Its
backend-measured wall time is returned as `channels[].elapsed_ms`, rounded
to three decimal places; all channels carry the same duration, so do not
sum them. It includes image loading, bridge/algorithm execution and result
decoding, but excludes browser upload, job pacing, network latency and
preview rendering. The UI shows per-lens timing and the mean per lens.

## Sequential four-illumination inspection

Folder jobs, manual sample requests, and `POST /api/v1/inspect/frame` share
one processing boundary on the backend worker:

`one lens (h + d + n + p) → one HALCON call → result → next lens`

For folder jobs, the result is written, optional Image Filter capture completes,
and the live result is published **before the next lens begins**. Lenses remain
ordered by WT and position. Concurrent manual/frame requests wait for this
transaction instead of overtaking a frame during result storage. Cancellation
of an executing native/threaded step waits for that step to finish before the
transaction is released or temporary images are removed. Job cancellation still
stops after the current lens, as before.

The camera-ready endpoint accepts exactly one synchronized lens, using the
existing multipart fields:

| Field | Illumination | Channel |
| --- | --- | --- |
| `bright_field` | Bright Field / Telecentric | `h` |
| `dark_field` | Dark Field / Diffuse | `d` |
| `spot` | Spot | `n` |
| `phase_contrast` | Phase Contrast | `p` |

Wait for its response before submitting the next four-frame set. This endpoint
returns the native result with `frame_id` and `processed_at`; it remains
stateless and does not create a dataset/history tray. Camera acquisition and
its production-history integration are a later step, not simulated here.
Folder uploads are only catalogued; a directory is never passed to HALCON.

All four image files must exist. Invalid illumination selections or malformed
native output fail the request/job; missing status is no longer interpreted as
OK. Output channel selection does not disable algorithm checks or discard
defects reported for another illumination. The frontend no longer overrides
pacing with 100 ms: `.env`'s `DEFAULT_JOB_DELAY_MS` applies (currently 0).
The coordinator is per server worker; use one backend worker for one inspection
machine. It is not a distributed queue across multiple processes/hosts.

Regression tests: `python -m unittest discover -s tests -p 'test_frame_inspection.py'`.
See [the inspection audit](INSPECTION_PIPELINE_AUDIT.md) for the distinction
between a verified processing pipeline and validated detection accuracy.

Regression checks: `python test_upload_timing.py` and `python test_smoke.py`.

## Image Filter: selection, capture, and automation

Image Filter captures copies of **new inspection results**; it does not start
inference or retrospectively copy existing history. Save persists the rule in
`STORAGE_ROOT/image_filters.json`. Capture state/counters and armed schedules
persist in `STORAGE_ROOT/storage_runtime.json`.

- A lens must match a selected WT position AND result type. When any defect
  classes are selected, at least one must match the HALCON-to-legend mapping.
  No selected classes means all classes. These selections also control custom
  dashboard icons. Automatic live canvas display remains unfiltered.
- Total counts matching lenses. Per-position applies the target separately
  to each selected position. Per-error applies it separately to each selected
  class; multiple occurrences of one class in a lens increment that class
  once, and a multi-class lens can satisfy multiple quotas without duplicate
  image copies. Counts reset at each scheduled interval.
- Each captured lens saves its available camera images (normally four). The
  UI's estimate is a four-camera maximum, not a count of defect instances.
- Destination folders are on the backend PC. Relative paths resolve within
  `STORAGE_ROOT`; the default `./storage/optimization` resolves to its
  `optimization` subfolder. C: destinations are rejected. New destinations
  are created on Start. Source images are never removed.
- Images are staged in `optimization_pending` and transferred to the destination
  after each completed lens, without waiting for the quota. Transfer failures
  retain the staging journal for recovery. Each date/event folder contains:
  - `raw/`: byte-for-byte original camera images, preserving format and bit depth.
  - `defects/`: lossless PNG previews with all detected lens bounding boxes
    repeated across every illumination using normalized coordinates,
    contours and defect labels, plus a matching JSON file with defect geometry,
    confidence, inspection results and storage information.
  Missing geometry is explicitly labelled; no bounding boxes are invented.
  JSON distinguishes native channel defects from the shared `overlay_defects`,
  preserving where HALCON actually detected each defect. These overlays are
  visualization copies, not additional detections or camera registration.
  Image counters continue to count camera frames, not duplicate previews or JSON files.
- Enable Automation, choose dates/time, recurrence and end condition, then
  Save and **Arm schedule**. Saving alone never starts capture. Schedules use
  backend-local time and each event lasts up to 24 hours; an optional minute
  interval resets quotas within that event. Reaching a quota pauses capture
  until the next interval/event. Missed events are not replayed. The end-date
  cutoff uses the configured start time on that date.
- Backend and inference must remain running for scheduled captures. Stop
  transfers pending images and disables the schedule. Manual quota completion
  and Stop clear the optional storage information. A blank description does not
  prevent restarting capture.

Restart the backend after changing the storage implementation.

## Direct folders and optimized inference

For images already on the backend computer, choose **Backend folder · no upload**
in the dataset dialog. Browse or enter that computer's absolute folder path,
then choose **Read directly**. `GET /api/v1/datasets/local-folders` lists folders;
`POST /api/v1/datasets/from-path` indexes the original files without copying
them. Both require Operator access and `ALLOW_ARBITRARY_LOCAL_PATHS=true`.
Keep the source folder available while inspecting. The browser-upload option
remains available for images on another computer.

The optimized native bridge caches the compiled HALCON program, but creates
fresh images and a fresh procedure call for each lens. Algorithm-file changes
invalidate the cache. This machine's `.env` selects
`../HALCON-EXPORT/build-optimized/liblens_halcon_dsm_bridge.so`; restart the
backend after changing libraries. Windows deployments must rebuild the DLL
from the updated source with their installed HALCON version.

Native measurements include `image_read_ms`, `program_setup_ms`,
`algorithm_ms`, and `overlay_serialization_ms`. Hover the Current Lens
inference time to inspect these stages. Completed-job logs also report average
inference, result-writing, storage/statistics, and dispatch time per lens.
The first call includes cold program setup; later calls reuse the program.

Run `python benchmark_inference.py --samples 3 --library /absolute/path/to/bridge`
to measure existing local catalog images without creating jobs or changing
inspection history. Compare the same samples and inspect returned results
when testing another build.

## Lightweight WT previews

The existing `GET /api/v1/datasets/{dataset}/preview/{sample}/{channel}.png`
endpoint defaults to the original-resolution lossless PNG. Optional query
parameters `width=384&format=webp` request a small WT thumbnail; width bounds
both sides, preserves aspect ratio, and never enlarges a smaller source.
Valid widths are 0–1024 (0 means original size); formats are png or webp.

Preview variants use source-signature disk caching and atomic generation.
Concurrent requests share the same conversion, and a bounded immutable
manifest lookup avoids repeatedly parsing the whole uploaded dataset. Source
and manifest replacements invalidate the backend cache. Original image files
are never modified. Restart `python run.py` to activate the new preview code.

Preview regressions: `python -m unittest discover -s tests -p 'test_image_previews.py'`.

## Shared live inspection across tabs and PCs

Every viewer connected to the same backend can follow the current inspection,
including after browser reload or signing in as a different user. The viewer
endpoints are read-only and never create, cancel, or own an inspection job.

- `GET /api/v1/inspection/live`: an uncached atomic snapshot containing
  `type: "snapshot"`, `stream_id`, `sequence`, `current_job_id`, `job`, and
  `results`. A queued/running inspection takes priority; otherwise the most
  recent surviving completed/failed/cancelled inspection is shown. Setup image
  uploads and deleted history are excluded.
- `WS /api/v1/ws/inspection`: immediate snapshot, then shared `started`,
  `progress`, `result`, `completed`, `failed`, and `cancelled` events. Existing
  job/result payloads are retained and augmented with `stream_id`, `sequence`,
  and `current_job_id`. The connection stays open for the next job. A slow
  viewer automatically receives a fresh snapshot rather than losing frames.
- For HTTP fallback, pass the last `stream_id` and `after_sequence` to the
  snapshot endpoint. An unchanged stream returns a small `heartbeat` instead
  of resending all results. A backend process change forces a full snapshot.

Clients ignore older/duplicate sequences within a stream and use
`current_job_id` to avoid letting an older concurrent job replace the active
inspection. Snapshots contain only committed result events, in tray/position
order. Clearing history broadcasts an empty snapshot to all connected viewers.
Repeated Run requests for an already active dataset return its existing job,
so multiple tabs cannot truncate or duplicate that dataset's inference.
After cancellation, a rerun receives HTTP 409 until the current HALCON frame
finishes; retrying afterwards starts normally and cannot mix old/new results.
History clearing follows the same in-flight-frame guard, so a finishing
cancelled frame cannot recreate output after an administrator clears history.

Standalone `POST /api/v1/inspect/{dataset}/sample/{sample}` completions are also
shared when batch inspection is idle. They retain the existing API response,
merge/reinspect lens results by sample ID in the live snapshot, and preserve
the existing result JSONL files byte-for-byte. Setup datasets are excluded.
An active batch (including a cancelled frame still finishing) keeps live
authority; manual completion cannot steal its canvas. Manual shared state is
in-memory only, matching existing manual-result disk persistence behavior.

Use the existing single-process `python run.py` deployment. All PCs must point
to that same backend host (not each PC's `localhost`). Jobs remain in-memory;
reloading a browser reconnects to them, but restarting the backend does not
resume interrupted HALCON jobs. Multi-worker/load-balanced deployments would
require a shared external job/event broker before enabling multiple workers.

Shared-viewer regressions (temporary storage and mocked inference):
`python -m unittest discover -s tests -p 'test_live_inspection.py'`.
