"""Pure recording selection against the current operator-managed filters."""

from app.models.datasets import SampleRecord
from app.models.inspection import SampleInspection
from app.services import system_state as state
from app.services.status_legend import get_status_legend


def _selected_defect_keys(result: SampleInspection) -> set[str]:
    """Map HALCON defect names to the operator-managed legend keys.

    The image-filter screen stores stable JSON keys, while HALCON returns its
    human-readable names. Keeping the mapping here makes the filter, tray
    history, and WT View use the same editable legend definition.
    """
    names = {defect.name.casefold() for defect in result.defects}
    keys: set[str] = set()
    legend = get_status_legend()
    for entry in legend.get("defects", []):
        if not isinstance(entry, dict):
            continue
        key = entry.get("key")
        terms = entry.get("match_terms", [])
        if isinstance(key, str) and any(
            isinstance(term, str) and term.casefold() in name
            for term in terms
            for name in names
        ):
            keys.add(key)
    # Preserve compatibility with filter settings saved before legend keys
    # were introduced, where raw HALCON defect labels were stored.
    keys.update(defect.name for defect in result.defects)
    return keys


def _matches(sample: SampleRecord, result: SampleInspection) -> bool:
    f = state.IMAGE_FILTERS
    if sample.position not in f.positions:
        return False
    if result.status not in f.result_types:
        return False
    if f.error_classes:
        if not _selected_defect_keys(result).intersection(f.error_classes):
            return False
    return True
