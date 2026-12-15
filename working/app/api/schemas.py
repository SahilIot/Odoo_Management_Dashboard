"""Request and response models. Requests reject unknown fields (no mass assignment); responses never
include password hashes or token internals."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.auth.roles import Department, Role


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LoginRequest(_Strict):
    username: str = Field(min_length=1, max_length=256)
    password: str = Field(min_length=1, max_length=1024)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class CreateUserRequest(_Strict):
    username: str = Field(max_length=256)
    email: str | None = Field(default=None, max_length=512)
    password: str = Field(max_length=1024)
    role: Role
    department: Department | None = None


class UpdateUserRequest(_Strict):
    email: str | None = Field(default=None, max_length=512)
    role: Role | None = None
    department: Department | None = None
    is_active: bool | None = None
    password: str | None = Field(default=None, max_length=1024)

    @model_validator(mode="after")
    def _something_to_change(self) -> "UpdateUserRequest":
        if not self.model_fields_set:
            raise ValueError("At least one field must be provided.")
        if "role" in self.model_fields_set and self.role is None:
            raise ValueError("role cannot be null.")
        if "is_active" in self.model_fields_set and self.is_active is None:
            raise ValueError("is_active cannot be null.")
        if "password" in self.model_fields_set and self.password is None:
            raise ValueError("password cannot be null.")
        return self

    def changes(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in self.model_fields_set}


class UserOut(BaseModel):
    id: int
    username: str
    email: str | None
    role: Role
    department: Department | None
    is_active: bool
    locked: bool
    last_login_at: datetime | None
    created_at: datetime
    updated_at: datetime


class DepartmentOut(BaseModel):
    code: str
    name: str


def user_out(user, now: datetime) -> UserOut:
    return UserOut(
        id=user.id, username=user.username, email=user.email, role=Role(user.role),
        department=Department(user.department_code) if user.department_code else None,
        is_active=user.is_active, locked=bool(user.locked_until and user.locked_until > now),
        last_login_at=user.last_login_at, created_at=user.created_at, updated_at=user.updated_at)
