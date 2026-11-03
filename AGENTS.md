# Active codebase

This repository is the active BV 4CAM application codebase. Work from the
directory containing this file, currently:

`/media/k/ML-PROJECTS1/BV-4CAM-APPLICATION/Final Application`

Do not edit the older `BV-4CAM-Release` or `OAKLIN-PROJECT` copies unless the
user explicitly requests changes there. Existing uncommitted changes belong
to the user and must be preserved. This folder already has Git history and a
configured GitHub remote; do not reinitialize it or change branches/remotes
merely to start work.

## Project map

- `FRONTEND/NEW`: Next.js / React interface.
- `BACKEND`: FastAPI services, configuration and tests.
- `DESKTOP`: Windows/Linux Tauri desktop shell.
- `HALCON-EXPORT`: HALCON algorithms and native bridge C++/CMake sources.
- `NATIVE`: verified Windows DLL and Linux SO bridge inputs.
- `scripts`: development and production packaging tools.
- `data`: private local configuration, accounts and inspection storage; ignored.
- `build-cache`: generated local dependencies and caches; ignored.

Read `README.md` for development and build instructions. Launch browser
development with `./Develop-Linux.sh browser`, or Chrome plus desktop preview
with `./Develop-Linux.sh desktop`. Normal startup validates HALCON paths and
licensing through a native popup. `--ui-only` is an explicit development-only
preview option, not a licence bypass or successful inspection.

Preserve existing API contracts, inspection behavior, permissions, themes,
private accounts/history and release kiosk behavior. Never commit licences,
private machine configuration, account databases or generated caches.

## Verification

- Backend: from `BACKEND`, run
  `../build-cache/development/venv/bin/python -m unittest discover -s tests`.
- Frontend: from `FRONTEND/NEW`, run
  `./node_modules/.bin/tsc --noEmit --incremental false`.
- Release inventory: from the root, run `python3 scripts/check_release.py`.

GitHub Actions builds Windows/Linux packages on push. Do not claim a new
installer or GitHub build exists without actually building/checking it.
