"""Provision an initial local account before starting the application.

Example: python provision_user.py --data-dir ../data --username owner --role Superuser
Passwords are requested securely; they cannot be supplied as command arguments.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
from app.services.user_provision import run_interactive


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", required=True, type=Path, help="The application's persistent data directory")
    parser.add_argument("--username", required=True)
    parser.add_argument("--role", choices=("Administrator", "Superuser"), required=True)
    args = parser.parse_args(argv)
    # Configure paths before importing settings or the user database.
    root = args.data_dir.expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    os.environ["LENS_DATA_DIR"] = str(root)
    return run_interactive(args.username, args.role)


if __name__ == "__main__":
    raise SystemExit(main())
