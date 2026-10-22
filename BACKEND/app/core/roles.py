"""Shared station-role hierarchy; privileged UI editing is Superuser-only."""

from __future__ import annotations

ROLE_RANK = {
    "NoUser": 0,
    "Operator": 1,
    "Tester": 1,
    "Service": 2,
    "Administrator": 3,
    "Superuser": 4,
}


def has_role(role: str, required: str) -> bool:
    """Unknown roles/requirements never accidentally grant access."""
    return (
        role in ROLE_RANK
        and required in ROLE_RANK
        and ROLE_RANK[role] >= ROLE_RANK[required]
    )
