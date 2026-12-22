"""Pure recording selection against the current operator-managed filters."""

from collections.abc import Callable
from functools import lru_cache

from app.models.datasets import SampleRecord
from app.models.inspection import SampleInspection
from app.services import system_state as state
from app.services.status_legend import get_status_legend, legend_revision


@lru_cache(maxsize=1)
def _match_terms(revision: tuple, read_legend: Callable[[], dict]) -> tuple:
    return tuple(
        (
            entry["key"],
            tuple(
                term.casefold()
                for term in entry.get("match_terms", [])
                if isinstance(term, str)
            ),
        )
        for entry in read_legend().get("defects", [])
        if isinstance(entry, dict)
        and isinstance(entry.get("key"), str)
        and isinstance(entry.get("match_terms", []), list)
    )


def _selected_defect_keys(result: SampleInspection) -> set[str]:
    """Map HALCON defect names to the operator-managed legend keys.

    The image-filter screen stores stable JSON keys, while HALCON returns its
    human-readable names. Keeping the mapping here makes the filter, tray
    history, and WT View use the same editable legend definition.
    """
    if not result.defects:
        return set()
    names = {defect.name.casefold() for defect in result.defects}
    keys = {
        key
        for key, terms in _match_terms(legend_revision(), get_status_legend)
        if any(term in name for term in terms for name in names)
    }
    # Preserve compatibility with filter settings saved before legend keys
    # were introduced, where raw HALCON defect labels were stored.
    keys.update(defect.name for defect in result.defects)
    return keys


def _matching_keys(sample: SampleRecord, result: SampleInspection) -> set[str] | None:
    f = state.IMAGE_FILTERS
    if sample.position not in f.positions:
        return None
    if result.status not in f.result_types:
        return None
    keys = _selected_defect_keys(result)
    if f.error_classes and not keys.intersection(f.error_classes):
        return None
    return keys
