"""Private signed-off configuration, teaching snapshots and operation history."""

from sqlalchemy import (
    JSON,
    Column,
    Double,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import deferred
from sqlmodel import Field, SQLModel


class PackageSettings(SQLModel, table=True):
    __tablename__ = "imagepit_package_settings"
    __table_args__ = (UniqueConstraint("org_id", name="uq_imagepit_package_settings_org"),)

    id: int | None = Field(default=None, primary_key=True)
    org_id: int = Field(foreign_key="organization.id", ondelete="CASCADE")
    enabled: bool = False
    scope: str = "published"
    destination: str | None = None
    generation: int
    approved_by: int
    approved_at: float = Field(sa_type=Double)


class PackageClassification(SQLModel, table=True):
    __tablename__ = "imagepit_package_classification"
    __table_args__ = (UniqueConstraint("org_id", "course_uuid", name="uq_imagepit_package_classification_course"),)

    id: int | None = Field(default=None, primary_key=True)
    org_id: int = Field(foreign_key="organization.id", ondelete="CASCADE")
    course_uuid: str
    category: str = "annual"
    year: int | None = None


_PACKAGE_PAYLOAD_COLUMN = Column(LargeBinary)


class PackageVersion(SQLModel, table=True):
    __tablename__ = "imagepit_package_version"
    __mapper_args__ = {"properties": {"payload": deferred(_PACKAGE_PAYLOAD_COLUMN)}}
    __table_args__ = (
        UniqueConstraint("org_id", "version", name="uq_imagepit_package_version_org"),
        Index("ix_imagepit_package_version_course", "org_id", "course_uuid", "id"),
        Index("ix_imagepit_package_version_ready", "status", "ready_at"),
        Index(
            "uq_imagepit_package_version_candidate", "org_id", "course_uuid", unique=True,
            sqlite_where=text("status = 'candidate'"), postgresql_where=text("status = 'candidate'"),
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    org_id: int = Field(foreign_key="organization.id", ondelete="CASCADE")
    org_uuid: str
    course_uuid: str
    course_name: str
    version: str
    revision: str
    created_at: float = Field(sa_type=Double)
    origin: str
    category: str | None = None
    year: int | None = None
    destination: str | None = None
    generation: int
    content_sha256: str
    sha256: str
    size: int
    payload: bytes | None = Field(default=None, repr=False, exclude=True, sa_column=_PACKAGE_PAYLOAD_COLUMN)
    drive_file_id: str | None = None
    status: str
    reason: str | None = None
    ready_at: float = Field(sa_type=Double)
    actor_id: int | None = None


class PackageJob(SQLModel, table=True):
    __tablename__ = "imagepit_package_job"
    __table_args__ = (
        UniqueConstraint("org_id", "operation_id", name="uq_imagepit_package_job_operation"),
        ForeignKeyConstraint(
            ["org_id", "version"], ["imagepit_package_version.org_id", "imagepit_package_version.version"],
            name="fk_imagepit_package_job_version", ondelete="CASCADE",
        ),
        Index("ix_imagepit_package_job_version", "org_id", "version"),
        Index("ix_imagepit_package_job_status_lease", "status", "lease_until"),
        Index(
            "uq_imagepit_package_job_save", "org_id", "version", unique=True,
            sqlite_where=text("kind = 'save'"), postgresql_where=text("kind = 'save'"),
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    org_id: int = Field(foreign_key="organization.id", ondelete="CASCADE")
    operation_id: str
    kind: str
    version: str | None = None
    actor_id: int | None = None
    arguments_sha256: str
    status: str
    reason: str | None = None
    created_at: float = Field(sa_type=Double)
    updated_at: float = Field(sa_type=Double)
    attempt: int = 0
    lease: str | None = None
    lease_until: float | None = Field(default=None, sa_type=Double)
    check_id: str | None = None
    expires_at: float | None = Field(default=None, sa_type=Double)
    draft_name: str | None = None
    course_uuid: str | None = None
    summary: dict | None = Field(default=None, sa_column=Column(JSON(none_as_null=True)))
    events: list[dict] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
