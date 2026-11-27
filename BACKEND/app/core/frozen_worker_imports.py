"""Keep the worker's own bundled imports available after spawn preparation.

multiprocessing restores the parent's sys.path in the child. A dedicated
frozen executable has a different bundle root, so retain its own import paths
using Python's public finder interface, not PyInstaller internals. Resolve
top-level packages from the worker first to avoid mixing dependency bundles.
"""

from __future__ import annotations

import sys
from importlib.machinery import PathFinder


class FrozenWorkerImports:
    def __init__(self, paths: tuple[str, ...]):
        self.paths = paths

    def find_spec(self, fullname: str, path=None, target=None):
        if path is not None:
            return None
        return PathFinder.find_spec(fullname, self.paths, target)


def preserve_worker_imports() -> None:
    if getattr(sys, "frozen", False):
        sys.meta_path.insert(0, FrozenWorkerImports(tuple(sys.path)))
