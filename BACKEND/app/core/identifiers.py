"""Portable catalog/result IDs must never become filesystem paths."""

import re


def validate_dataset_id(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", value):
        raise ValueError("Invalid dataset identifier")
    return value
