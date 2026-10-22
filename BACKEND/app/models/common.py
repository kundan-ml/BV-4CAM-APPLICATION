"""Common data contracts; field definitions remain backward-compatible."""

from __future__ import annotations

from typing import Literal

Role = Literal["NoUser", "Operator", "Tester", "Service", "Administrator", "Superuser"]


InspectionStatus = Literal["OK", "NOK", "WARN", "IDLE"]
