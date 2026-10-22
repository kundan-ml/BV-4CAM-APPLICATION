"""Interactive local privileged-account provisioning without CLI secrets."""

from __future__ import annotations

import getpass
import sys
import warnings


def run_interactive(username: str, role: str) -> int:
    """Return a CLI exit status; never print, accept argv, or log passwords."""
    try:
        with warnings.catch_warnings():
            # Do not fall back to an echoed password on a noninteractive console.
            warnings.simplefilter("error", getpass.GetPassWarning)
            password = getpass.getpass(f"New {role} password: ")
            confirmation = getpass.getpass("Confirm password: ")
        if password != confirmation:
            raise ValueError("Passwords do not match; no account was created")
        from app.services.user_store import provision_privileged_user

        user = provision_privileged_user(username, password, role)
        print(
            f"Created {user['role']} account '{user['username']}'. Sign in through Switch User."
        )
        return 0
    except (ValueError, OSError, EOFError, getpass.GetPassWarning) as error:
        print(f"Account provisioning failed: {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print(
            "Account provisioning cancelled; no account was created.", file=sys.stderr
        )
        return 130
