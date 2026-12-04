"""Auth data contracts; field definitions remain backward-compatible."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from app.models.common import Role


class LoginRequest(BaseModel):
    username: str = "operator"
    password: str = ""


class CreateUserRequest(BaseModel):
    username: str = Field(min_length=3, max_length=48)
    password: str = Field(min_length=8, max_length=128)
    role: Literal["Operator", "Tester"] = "Operator"


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class UserSession(BaseModel):
    username: str = "NoUser"
    role: Role = "NoUser"
    logged_in: bool = False
