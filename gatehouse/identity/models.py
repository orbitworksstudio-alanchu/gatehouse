"""Explicit request schemas and allowlisted public identity objects."""

import re
from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, Field, TypeAdapter

from gatehouse.api.errors import APIError
from gatehouse.api.input import StrictRequest

LOCAL_PART = re.compile(r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*")
DNS_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")


def normalize_email(email: str) -> str:
    local, _, domain = email.partition("@")
    labels = domain.split(".")
    if (
        len(local) > 64 or not LOCAL_PART.fullmatch(local)
        or len(labels) < 2 or not all(DNS_LABEL.fullmatch(label) for label in labels)
    ):
        raise ValueError("Invalid email address.")
    return email.lower()


def validate_name(name: str) -> str:
    if not name.strip():
        raise ValueError("Name cannot be blank.")
    return name


Email = Annotated[str, Field(max_length=254), AfterValidator(normalize_email)]
Name = Annotated[str, Field(min_length=1, max_length=200), AfterValidator(validate_name)]
Role = Literal["owner", "staff"]
email_adapter = TypeAdapter(Email)


class RegisterInput(StrictRequest):
    email: Email
    password: Annotated[str, Field(min_length=10, max_length=1024)]
    name: Name


class LoginInput(StrictRequest):
    email: Email
    password: Annotated[str, Field(max_length=1024)]


class CreateOrgInput(StrictRequest):
    name: Name
    slug: Annotated[str, Field(min_length=3, max_length=40, pattern=r"^[a-z0-9-]+$")]


class RoleInput(StrictRequest):
    role: Role


class AddMemberInput(RoleInput):
    email: Email


def validate_empty_body(body: bytes | bytearray) -> None:
    if body:
        raise APIError("validation_error", "This endpoint does not accept a request body.")


def public_user(user_id: str, email: str, name: str, created_at: datetime) -> dict:
    return {"id": user_id, "email": email, "name": name, "created_at": created_at}


def public_org(org_id: str, name: str, slug: str, created_at: datetime) -> dict:
    return {"id": org_id, "name": name, "slug": slug, "created_at": created_at}


def public_membership(user: tuple, role: Role) -> dict:
    return {"user": public_user(*user), "role": role}
