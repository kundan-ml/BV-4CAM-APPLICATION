# Inspection pipeline audit — 8 October 2026

## What is verified

- The application uses the real DSM four-camera native HALCON bridge, not the
  old dummy/hash classifier. Each lens supplies Bright Field, Dark Field, Spot
  and Phase Contrast together in one native call.
- Folder execution sorts by WT/position and completes one result transaction
  before starting another lens. Manual and camera-ready frame requests share
  that transaction boundary. Invalid input/output cannot silently become OK.
- The selected output illumination controls the returned camera views, not the
  algorithm's enabled checks. Every reported defect is retained exactly once,
  with its original source tag, if provided.
- The native bridge uses a mutex and a fresh procedure call per lens. The
  Python coordinator additionally covers result storage and live publication.
- The supplied `DSM_BV.hdev` and `DSM_BV.hdpl` files under HALCON-EXPORT and
  HALCON-ALGO match. Existing results from two 144-lens application runs have
  matching sample order, statuses and defect lists (7 OK / 137 NOK). This is
  evidence of repeatability, **not** verified sensitivity/specificity.

Three standalone real HALCON checks through the updated four-frame adapter
also match their earlier application statuses and complete defect lists:

| Sample ID | Result | Returned defects | Wall time |
| --- | --- | --- | --- |
| `f6fbe701f791cfad` | NOK | Underdose | 1652.610 ms |
| `ff4ac236c8730f21` | OK | None | 254.184 ms |
| `464d4c7e096fce8f` | NOK | NonCircular, Particle Inclusion, Surface Imperfection, Water On Cuvette | 285.583 ms |

These checks read existing source images; they did not run production jobs or
write history/storage output. The first measurement includes cold procedure
setup in a new native runtime. These are observed wall times on this machine,
not latency guarantees, accuracy scores, or a complete dataset validation.

## Enabled checks: 14

The current `DSM_BV.hdev` enable flags select illumination error, no lens,
multiple lenses, out-of-position, not-settled, lens particle, underdose,
starburst, noncircular, bubble, particle inclusion, surface imperfection,
water on cuvette, and mold contamination.

## Disabled checks: 13

Torn lens, hammer edge, double edge, edge tear, clipped edge, EHACM, flash,
roadmap, Visitint inclusion, edge gap, inner tear, water streak, and material
foam are disabled. Flipped-lens checking is separately commented out.
Image Filter selections only govern display/capture; they do **not** enable
these HALCON checks. Their flags and thresholds were not changed in this update.

## Remaining native-algorithm correctness risks

1. **Lenticular Lens Location may be lost:** `DSM_BV.hdev` appends a failure
   around lines 852–858 without setting `IsPass` false. Its final Pass branch
   around lines 1664–1667 can replace that failure. The adapter cannot recover
   a defect already removed by the native procedure.
2. **Defects and regions are not explicitly associated:**
   `src/dsm_halcon_bridge.cpp` currently assigns regions to class names by
   their list index. `_AppendOverlayRegions` can append several objects for one
   class, so later class boxes may shift and some occurrences may be omitted.
   Mold contamination can add a class without adding a region; the bridge can
   then reuse a previous class's box. Fixing this requires explicit class/region
   association in the HALCON output and a rebuilt native bridge.
3. **Cross-illumination overlays are a projection:** HALCON internally scales
   and translates some images into registered coordinates. The bridge does not
   export inverse transforms for the original camera images. Repeating a
   normalized box across all original illuminations is a visualization, not
   verified source-camera geometry.
4. **Metadata is not a measured score:** confidence `1.0`, severity `major`,
   and tolerance `AT` are currently bridge-assigned constants, not confidence
   or tolerance measurements produced by the detection algorithms.
5. **Input grouping needs disciplined naming:** the catalogue groups by
   parent-category and base filename. Duplicate channel names can overwrite a
   previous path, and independently named camera folders can split a lens.
   Incomplete quads now fail explicitly instead of being processed as complete
   lenses. Existing source files/catalogue naming were not rewritten.

Some major setup failures intentionally return early instead of running all
subsequent defect checks. That is not evidence that those checks were executed.

## Accuracy validation still required

It is not possible to certify that every defect is detected correctly from
code inspection or matching repeated results alone. Use independently labelled
OK/NOK lenses and per-class annotations, including multiple defects per lens,
to measure class-wise false positives/negatives and check region alignment on
all illuminations. Folder names and previous model outputs are not sufficient
ground truth. Enable-flag/threshold changes and the native issues above need
an explicit algorithm-validation pass; this change preserves those settings.
