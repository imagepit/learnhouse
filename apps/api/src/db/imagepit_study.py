"""移行前の5表を保持する。"""
from datetime import date, datetime
from typing import Optional

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlmodel import Field, SQLModel


class StudyPlan(SQLModel, table=True):
    __tablename__ = "imagepit_study_plan"
    __table_args__ = (UniqueConstraint("usergroup_id", "path_id", name="uq_imagepit_study_plan_group_path"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    org_id: int = Field(sa_column=Column(
        Integer, ForeignKey("organization.id", ondelete="CASCADE"), nullable=False, index=True,
    ))
    usergroup_id: int = Field(sa_column=Column(
        Integer, ForeignKey("usergroup.id", ondelete="CASCADE"), nullable=False,
    ))
    path_id: int = Field(sa_column=Column(
        Integer, ForeignKey("path.id", ondelete="CASCADE"), nullable=False, index=True,
    ))
    name: str = Field(sa_column=Column(String(200), nullable=False))
    # [{"date": "YYYY-MM-DD", "name": "..."}], ordered by date.
    holidays: list[dict] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    # Raised by every save of the plan or its days; a save names the version it started from.
    version: int = Field(default=1, sa_column=Column(Integer, nullable=False))


class StudyDay(SQLModel, table=True):
    __tablename__ = "imagepit_study_day"
    __table_args__ = (Index("ix_imagepit_study_day_plan_date", "plan_id", "study_date"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    plan_id: int = Field(sa_column=Column(
        Integer, ForeignKey("imagepit_study_plan.id", ondelete="CASCADE"), nullable=False,
    ))
    study_date: date = Field(sa_column=Column(Date, nullable=False))
    position: int = Field(default=0, sa_column=Column(Integer, nullable=False))
    course_id: Optional[int] = Field(default=None, sa_column=Column(
        Integer, ForeignKey("course.id", ondelete="SET NULL"), nullable=True, index=True,
    ))
    chapter_id: Optional[int] = Field(default=None, sa_column=Column(
        Integer, ForeignKey("chapter.id", ondelete="SET NULL"), nullable=True, index=True,
    ))
    course_name: str = Field(sa_column=Column(String, nullable=False))
    chapter_name: str = Field(sa_column=Column(String, nullable=False))
    theme: str = Field(default="", sa_column=Column(String(200), nullable=False))
    # [{"activity_uuid", "section_id", "activity_name", "title"}]; empty = the whole chapter.
    sections: list[dict] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))


class StudyRecord(SQLModel, table=True):
    """A lesson section a learner had open on one day. Names outlive the lesson."""

    __tablename__ = "imagepit_study_record"
    __table_args__ = (UniqueConstraint(
        "user_id", "activity_uuid", "section_id", "study_date", name="uq_imagepit_study_record_section_day",
    ),)

    id: Optional[int] = Field(default=None, primary_key=True)
    org_id: int = Field(sa_column=Column(
        Integer, ForeignKey("organization.id", ondelete="CASCADE"), nullable=False, index=True,
    ))
    user_id: int = Field(sa_column=Column(Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False))
    activity_uuid: str = Field(sa_column=Column(String, nullable=False))
    section_id: str = Field(sa_column=Column(String, nullable=False))
    study_date: date = Field(sa_column=Column(Date, nullable=False))
    # The learner moved on to the next section.
    finished: bool = Field(default=False, sa_column=Column(Boolean, nullable=False))
    course_name: str = Field(sa_column=Column(String, nullable=False))
    chapter_name: str = Field(sa_column=Column(String, nullable=False))
    activity_name: str = Field(sa_column=Column(String, nullable=False))
    title: str = Field(sa_column=Column(String, nullable=False))


class StudyJournal(SQLModel, table=True):
    __tablename__ = "imagepit_study_journal"
    __table_args__ = (UniqueConstraint("user_id", "plan_ref", "study_date", name="uq_imagepit_study_journal_day"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    org_id: int = Field(sa_column=Column(
        Integer, ForeignKey("organization.id", ondelete="CASCADE"), nullable=False, index=True,
    ))
    user_id: int = Field(sa_column=Column(Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False))
    # None once the plan is gone. ``plan_ref`` and ``plan_name`` still tell which one it was.
    plan_id: Optional[int] = Field(default=None, sa_column=Column(
        Integer, ForeignKey("imagepit_study_plan.id", ondelete="SET NULL"), nullable=True, index=True,
    ))
    plan_ref: int = Field(sa_column=Column(Integer, nullable=False))
    plan_name: str = Field(sa_column=Column(String(200), nullable=False))
    study_date: date = Field(sa_column=Column(Date, nullable=False))
    draft: dict = Field(sa_column=Column(JSON, nullable=False))
    shared: Optional[dict] = Field(default=None, sa_column=Column(JSON(none_as_null=True), nullable=True))
    # Raised by every save; a save names the version it started from.
    version: int = Field(default=1, sa_column=Column(Integer, nullable=False))
    updated_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    shared_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))


class StudyComment(SQLModel, table=True):
    __tablename__ = "imagepit_study_comment"

    id: Optional[int] = Field(default=None, primary_key=True)
    journal_id: int = Field(sa_column=Column(
        Integer, ForeignKey("imagepit_study_journal.id", ondelete="CASCADE"), nullable=False, index=True,
    ))
    author_id: Optional[int] = Field(default=None, sa_column=Column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True, index=True,
    ))
    body: str = Field(sa_column=Column(Text, nullable=False))
    created_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
