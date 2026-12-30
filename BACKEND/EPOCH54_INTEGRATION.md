# BV 4CAM Epoch 54 integration

## Deployed configuration

| Item | Value |
| --- | --- |
| Checkpoint supplied | `MODELS/epoch54.pt` |
| Workstation path | `<data directory>/models/ml/epoch54.pt` |
| Windows training source | `D:\KUNDAN\EBV\runs\detect\EBV_P2_27Class_Medium_CaptureSplit_B42\weights\epoch54.pt` |
| SHA-256 | `c7ea97731d2a875427abf4ac7df2ed33ecc4f54af3681f3f60ef0b001763bff7` |
| Checkpoint metadata | Epoch index 54 (55 completed), scale m, detection strides 4/8/16/32, 27 names |
| Engine | Existing Ultralytics/PyTorch worker |
| Inference settings | 1536 square, inclusive confidence floor 0.001, class-aware NMS IoU 0.70, 300 detections per view |
| Compute | FP16 on CUDA when enabled, FP32 on CPU. An inference error leaves the lens uninspected and follows the existing error handling. |
| INI | [Final thresholds and class list](config/ml-inspection.example.ini) |
| Original template | [Epoch 49 INI backup](config/ml-inspection.epoch49.ini) |

Each `[classes]` row is `fallback threshold, verdict, ILL #1 threshold, ILL #4 threshold`.
The last two columns contain all 54 supplied values, with WS corrected to
0.5 for ILL #1. Existing fallback values are preserved for other enabled
illuminations. New classes use 0.25 as their fallback. This value does not run
as an inference confidence gate. The approved OK classes remain AB, CS, DC,
FL and TM. The user confirmed all 12 added classes as NOK. Existing NOK
classes remain NOK. Names use the checkpoint codes where a longer display
name has not been established.

The app uses the existing dataset mapping `#1 → h` and `#4 → p`. Numbered
illumination labels are independent of physical camera numbers. Confirm the
live head's channel assignments before enabling automatic camera inspection.
Folder scans group by source folder and capture name. Camera inspections
use the existing capture group and one serialized lens transaction.
The multipart frame API requires matching capture names with explicit channel
markers for paired detection. Missing views or a repeated source fail the
pair. An accepted NOK on either view makes the lens NOK. The existing
no-detection policy still applies if both views have no accepted predictions.
Other selected engines retain their contributions.

Head 1 has an offline measured-grid result with a held-out P95 of about
0.390 px for ILL #4 against ILL #1. It has no bound camera serials, and
production inspection does not apply the review transform. Findings therefore retain their
source illumination independently. They are not paired by raw coordinates,
merged, scored as conflicts, or suppressed. Counts represent findings, not
deduplicated physical defects. The UI registration review remains available.

Set `debug_predictions = true` in the active INI to log each post-NMS
candidate, class, channel, score, threshold, pixel box, acceptance, engine
verdict and timing. Correlate `ml_trace_id` in the result with
`data/logs/ml-worker.log`. Catalog results retain the sample ID. Live camera
results retain the capture group. Accepted predictions also persist the
threshold used. Debug logging is off by default.

## Validation and measured timing

The actual checkpoint metadata matched all 27 expected names at their
original indices. The parser round-tripped the 54 illumination thresholds.
Tests cover the inclusive boundary, view-specific thresholds, only one or
both views reporting a defect, same and different classes, no predictions,
multiple findings, a missing or duplicated source, mismatched upload
identifiers and propagating GPU errors. The backend suite also exercises
camera timeout and existing application behaviour. The RTX 5060 ran paired
FP16 inference using the existing persistent worker. Startup loaded the model
and consecutive requests reused its process.

A local smoke sample used the same six real capture pairs. The original
Epoch 49 profile inspected #1 only in FP32. Epoch 54 inspected both #1 and #4
in FP16. Medians exclude one warm-up cycle per model.

| Profile | Median prediction time | Median engine time including image decode |
| --- | ---: | ---: |
| Epoch 49, #1 only | 106.3 ms | 118.0 ms |
| Epoch 54, #1 + #4 | 132.5 ms | 151.2 ms |

These timings exclude camera acquisition, PLC and recording. The
4,142-pair prediction cache and paired ground-truth annotations were not
available. The INI holds thresholds only. Actual paired detectability,
correct-class detectability, complete escapes, misclassifications and
class-wise changes on that set are unmeasured. Production overkill, physical
PLC/reject outputs and live registration were not validated on this machine.

## Build and launch

Run commands from `Final Application`. Existing HALCON runtime and licensing
requirements apply when rule-based inspection is selected. Select Detection
in **Setup → Settings → Inspection model** to include Epoch 54 in the active
inspection.

Linux development:

```bash
./Develop-Linux.sh desktop
```

Linux installer build:

```bash
python3 scripts/build_desktop.py --target linux
```

Windows native installer build from PowerShell:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\Build-Windows.ps1
Get-ChildItem .\DESKTOP\src-tauri\target\release\bundle\nsis\*-setup.exe
```

For the private offline build, attach the original `epoch54.pt` to the
`bv4cam-deployment-inputs` release in the private repository and push the
source. Download the offline artifact and run `Install-BV4CAM.cmd` on Windows
or `./Install-BV4CAM.sh` on Linux. See [offline deployment](../OFFLINE_DEPLOYMENT.md).
Existing customized station model profiles are preserved by offline setup.

## Rollback

Stop inspection and close the application. Restore the original workstation
`data/config/ml-inspection.ini` from the adjacent
`ml-inspection.ini.pre-epoch54-*.bak` copy and restart. Keep the original
Epoch 49 checkpoint at the path specified in that backup. On a new station
without a local backup, use the saved Epoch 49 template above and set its
local checkpoint and Python paths. Source checkpoints and source datasets
were left in place.

## Changed components

| Files | Behaviour |
| --- | --- |
| `app/engines/ml_config.py`, `config/ml-inspection.example.ini` | `parse_ml_configuration`, `detection_ini_text`, threshold selection and pair validation |
| `app/engines/yolov8.py`, `available_channels.py` | Model preparation, batch of same-size paired views, thresholds, verdict and opt-in trace |
| `app/main.py`, `ml_worker.py`, `app/engines/ml_process.py` | Startup preparation over the existing ML executor and worker protocol |
| `app/api/endpoints/inspection.py`, `app/services/halcon_adapter.py`, `app/models/inspection.py` | Upload capture validation and applied-threshold result field |
| `FRONTEND/NEW/src/components/MLConfigurationEditor.tsx`, `src/lib/ml-model-settings.ts` | Per-illumination threshold editing |
| `scripts/deployment/`, `scripts/export_source.py`, Windows build/setup scripts and desktop workflow | Epoch 54 weights and paired smoke checks in the private distribution |
| `tests/test_epoch54_pair.py` and legacy test fixtures | Paired inference, compatibility and error coverage |
