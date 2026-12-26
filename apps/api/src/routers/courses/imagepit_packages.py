"""Org-admin course archives. Never serve the instructor ZIP over HTTP."""
import unicodedata
from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends, Query, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator
from sqlmodel.ext.asyncio.session import AsyncSession

from src.core.events.database import get_db_session
from src.db.users import PublicUser
from src.security.api_token_utils import get_authenticated_non_api_token_user
from src.services.courses.package_jobs import package_command, read_packages

Key = Annotated[str, Field(pattern=r"^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$")]
Resource = Annotated[str, Field(pattern=r"^course_[A-Za-z0-9_-]{1,96}$")]
Actor = Annotated[PublicUser, Depends(get_authenticated_non_api_token_user)]
Database = Annotated[AsyncSession, Depends(get_db_session)]


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: Key


class Settings(Command):
    action: Literal["settings"]
    enabled: StrictBool


class Classification(Command):
    action: Literal["classify"]
    course_uuid: Resource
    category: Literal["annual", "newhire"]
    year: int | None = Field(default=None, strict=True, ge=1900, le=9999)


class Save(Command):
    action: Literal["save"]
    course_uuid: Resource


class Retry(Command):
    action: Literal["retry"]
    target_operation_id: Key


class SelectedVersion(Command):
    version: Key
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    draft_name: str = Field(min_length=1, max_length=150)

    @field_validator("draft_name")
    @classmethod
    def safe_name(cls, name):
        if (not name.strip() or "://" in name or name.strip().startswith(("/", "~", "\\"))
                or any(unicodedata.category(c) in {"Cc", "Cs", "Zl", "Zp"} for c in name)):
            raise ValueError("invalid_draft_name")
        return name.strip()


class Check(SelectedVersion):
    action: Literal["check"]


class Restore(SelectedVersion):
    action: Literal["restore"]
    check_id: Key


Action = Settings | Classification | Save | Retry | Check | Restore


class Operation(BaseModel):
    operation_id: str
    kind: str
    version: str | None
    status: str
    reason: str | None
    created_at: float
    updated_at: float
    expires_at: float | None
    draft_name: str | None
    course_uuid: str | None
    summary: dict | None


class Version(BaseModel):
    version: str
    course_uuid: str
    course_name: str
    category: str | None
    year: int | None
    created_at: float
    origin: str
    size: int
    sha256: str
    status: str
    reason: str | None
    ready_at: float
    operation_id: str | None


class Catalog(BaseModel):
    settings: dict
    courses: list[dict]
    versions: list[Version]
    next_before: int | None
    operations: list[Operation]


def _private(response: Response):
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(dependencies=[Depends(_private)])


@router.get("/{org_id}", response_model=Catalog)
async def packages(org_id: int, user: Actor, db: Database, before: int | None = Query(None, ge=1)):
    return await read_packages(db, org_id, user.id, before=before)


@router.get("/{org_id}/operations/{operation_id}", response_model=Operation)
async def operation(org_id: int, operation_id: Key, user: Actor, db: Database):
    return await read_packages(db, org_id, user.id, operation_id=operation_id)


@router.post("/{org_id}", response_model=Operation)
async def request_operation(org_id: int, data: Annotated[Action, Body(discriminator="action")],
                            user: Actor, db: Database):
    return await package_command(db, org_id, user.id, data.action, data.model_dump(exclude={"action"}))
