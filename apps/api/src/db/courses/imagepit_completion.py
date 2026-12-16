"""Opt-in course requirements. Assignment deletion must not remove a requirement."""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import JSON, Column, DateTime, ForeignKey, Integer
from sqlmodel import Field, SQLModel


class CourseCompletionRule(SQLModel, table=True):
    __tablename__ = "imagepit_course_completion"

    course_id: int = Field(sa_column=Column(
        Integer, ForeignKey("course.id", ondelete="CASCADE"), primary_key=True,
    ))
    required_assignment_uuids: list[str] = Field(sa_column=Column(JSON, nullable=False))
    locked_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True)))


class PathLegacyCredit(SQLModel, table=True):
    """Legacy courses already earned when a mixed path was completed."""
    __tablename__ = "imagepit_path_legacy_credit"

    path_id: int = Field(foreign_key="path.id", ondelete="CASCADE", primary_key=True)
    user_id: int = Field(foreign_key="user.id", ondelete="CASCADE", primary_key=True)
    course_id: int = Field(foreign_key="course.id", ondelete="CASCADE", primary_key=True)


class CompletionSelection(BaseModel):
    required_assignment_uuids: list[str]


class CompletionPolicy(CompletionSelection):
    eligible_assignment_uuids: list[str]
    locked: bool


CompletionReason = Literal[
    "incomplete", "not_submitted", "retrying", "pending", "failed", "unavailable",
    "paused", "cancelled",
]


class CompletionResult(BaseModel):
    completed: bool
    reasons: list[CompletionReason]
