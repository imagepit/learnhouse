"""IMAGEPIT study plans: which chapters a user group studies on which day.

A plan belongs to one group and one learning path. Each row of
``imagepit_study_day`` is one chapter on one date. Rows keep the course,
chapter, lesson and heading names they were saved with, so past days stay
readable after the material is deleted.
"""
from datetime import date
from typing import Literal, Optional

from pydantic import BaseModel, Field as PydanticField, StringConstraints, field_validator
from sqlalchemy import JSON, Column, Date, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlmodel import Field, SQLModel
from typing_extensions import Annotated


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


# ── API input ───────────────────────────────────────────────────────────

MAX_ENTRIES = 1000
MAX_HOLIDAYS = 400
MAX_CHAPTER_DAYS = 60
MAX_SPAN_DAYS = 1096  # Three years, first to last day.
MAX_RANGE_DAYS = 42  # A month view shows at most six weeks.

PlanName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]
StudyState = Literal["done", "current", "planned"]


class StudyHoliday(BaseModel):
    date: date
    name: ShortText = ""


class StudySectionRef(BaseModel):
    activity_uuid: str
    # Empty for a lesson without section headings.
    section_id: str = ""


class StudyEntry(BaseModel):
    date: date
    course_uuid: str
    chapter_uuid: str
    theme: ShortText = ""
    sections: list[StudySectionRef] = PydanticField(default_factory=list, max_length=200)


class StudySchedule(BaseModel):
    """Entries of the same date keep the order they are listed in."""

    entries: list[StudyEntry] = PydanticField(max_length=MAX_ENTRIES)
    holidays: list[StudyHoliday] = PydanticField(default_factory=list, max_length=MAX_HOLIDAYS)


class StudyPlanCreate(BaseModel):
    path_uuid: str
    name: PlanName
    schedule: StudySchedule


class StudyPlanUpdate(BaseModel):
    version: int
    name: PlanName
    # The training date the editor was showing. A save made after midnight is
    # refused, so a day that has started is never dropped or moved.
    today: date
    # Replaces everything after today; leave out to change the name only.
    schedule: Optional[StudySchedule] = None


class StudyDraftRequest(BaseModel):
    path_uuid: str
    start_date: date
    # Monday is 0, Sunday is 6.
    weekdays: list[int] = PydanticField(min_length=1, max_length=7)
    holidays: list[StudyHoliday] = PydanticField(default_factory=list, max_length=MAX_HOLIDAYS)
    days_per_chapter: int = PydanticField(default=1, ge=1, le=MAX_CHAPTER_DAYS)
    # Elective courses to add to the required ones.
    elective_uuids: list[str] = PydanticField(default_factory=list, max_length=100)

    @field_validator("weekdays")
    @classmethod
    def _known_weekdays(cls, value: list[int]) -> list[int]:
        if any(day not in range(7) for day in value):
            raise ValueError("weekdays must be between 0 (Monday) and 6 (Sunday)")
        return value


# ── API output ──────────────────────────────────────────────────────────


class StudySection(BaseModel):
    activity_uuid: str
    section_id: str
    activity_name: str
    # Empty when the lesson has no section headings.
    title: str
    # The lesson no longer exists; the names are the saved ones.
    missing: bool = False


class StudyDraftEntry(BaseModel):
    date: date
    course_uuid: str
    course_name: str
    chapter_uuid: str
    chapter_name: str


class StudyChapterOption(BaseModel):
    chapter_uuid: str
    name: str


class StudyCourseOption(BaseModel):
    course_uuid: str
    name: str
    required: bool
    chapters: list[StudyChapterOption]


class StudyEntryRead(BaseModel):
    # None once the course or the chapter has been deleted.
    course_uuid: Optional[str]
    course_name: str
    chapter_uuid: Optional[str]
    chapter_name: str
    # Position of the chapter in its course, from 1.
    chapter_number: Optional[int]
    theme: str
    whole_chapter: bool
    sections: list[StudySection]


class StudyDayRead(BaseModel):
    date: date
    state: StudyState
    entries: list[StudyEntryRead]


class StudyPlanSummary(BaseModel):
    id: int
    name: str
    path_uuid: str
    path_name: str
    version: int
    first_date: date
    last_date: date
    today: date


class StudyPlanRead(StudyPlanSummary):
    """One plan between ``start`` and ``end``, both included."""

    start: date
    end: date
    # Every course of the plan in the order it starts, so a course keeps its
    # color from month to month.
    course_uuids: list[str]
    holidays: list[StudyHoliday]
    days: list[StudyDayRead]
