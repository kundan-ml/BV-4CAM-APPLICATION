"""Native setup dialog for source development, using the same packaged flow."""

from __future__ import annotations

import argparse
import json
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--reason", default="", help="Actual HALCON startup failure, if any"
    )
    args = parser.parse_args(argv)
    try:
        from halcon_setup import apply_saved_setup, configuration_errors, request_setup

        apply_saved_setup()
        from app.core.config import Settings

        config = Settings()
        from app.core.inspection_mode import ml_only

        if ml_only(config):
            print(json.dumps({"inspection_model_type": "ml"}))
            return 0
        errors = configuration_errors(config)
        if errors or args.reason:
            if not request_setup(config, args.reason or "\n".join(errors)):
                print(json.dumps({"cancelled": True}))
                return 2
            config = Settings()
        print(
            json.dumps(
                {
                    "halcon_root": str(config.halcon_root_path),
                    "halcon_license_file": str(config.license_path),
                    "halcon_arch": config.halcon_arch,
                }
            )
        )
        return 0
    except Exception as error:
        # GUI/display failures must be explicit, not silently bypass licensing.
        print(f"HALCON setup failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
