"""IMAGEPIT study plans: which chapters a user group studies on which day, and
what each learner studied and wrote.

A plan belongs to one group and one learning path. Each row of
``imagepit_study_day`` is one chapter on one date. Rows keep the course,
chapter, lesson and heading names they were saved with, so past days stay
readable after the material is deleted.

``imagepit_study_record`` holds the sections a learner opened, whatever the
plan. ``imagepit_study_journal`` holds the learner's own words per plan and
day: ``draft`` is for the learner alone, ``shared`` is the copy others read.
"""
from datetime import date, datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field as PydanticField, StringConstraints, field_validator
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
    # Both hold the fields of ``StudyNotes``.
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


# ── API input ───────────────────────────────────────────────────────────

MAX_ENTRIES = 1000
MAX_HOLIDAYS = 400
MAX_CHAPTER_DAYS = 60
MAX_SPAN_DAYS = 1096  # Three years, first to last day.
MAX_RANGE_DAYS = 42  # A month view shows at most six weeks.
MAX_NOTE_LENGTH = 4000

PlanName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]
NoteText = Annotated[str, StringConstraints(max_length=MAX_NOTE_LENGTH)]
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


class StudySectionVisit(BaseModel):
    activity_uuid: str
    section_id: str
    # The learner moved on to the next section.
    finished: bool = False


class StudyJournalSave(BaseModel):
    """Fields left out keep their saved text. ``version`` is 0 for a new day."""

    version: int
    plan: Optional[NoteText] = None
    learned: Optional[NoteText] = None
    noticed: Optional[NoteText] = None
    tomorrow: Optional[NoteText] = None
    consult: Optional[bool] = None
    # Also show the whole day, as saved, to those who follow the learner.
    share: bool = False


class StudyCommentCreate(BaseModel):
    body: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_NOTE_LENGTH)]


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


class StudyPlanItem(BaseModel):
    """A plan a learner follows, or followed, as listed next to their records."""

    id: int
    name: str
    first_date: date
    last_date: date
    today: date
    # The plan is gone, or no longer this learner's: only what they wrote is left.
    closed: bool = False
    # The group to change the schedule in, for callers who may.
    edit_group_id: Optional[int] = None


StudyResultKind = Literal["section", "lesson", "quiz", "exercise", "assignment"]
StudyResultState = Literal["learned", "read", "reread", "completed", "submitted", "passed", "failed"]


class StudyResult(BaseModel):
    """One thing a learner did on a day."""

    # "assignment": a deleted one, which may have been a quiz or an exercise.
    kind: StudyResultKind
    state: StudyResultState
    # Set when the day's plan does not cover it.
    off_plan: Optional[Literal["review", "extra"]] = None
    course_name: str
    # None once the course or the lesson has been deleted; names may then be empty.
    course_uuid: Optional[str]
    chapter_name: str
    activity_uuid: Optional[str]
    activity_name: str
    section_id: str = ""
    title: str = ""


class StudyNotes(BaseModel):
    plan: str = ""
    learned: str = ""
    noticed: str = ""
    tomorrow: str = ""
    consult: bool = False


class StudyCommentRead(BaseModel):
    id: int
    # Empty once the account has been deleted.
    author_name: str
    mine: bool
    body: str
    created_at: datetime


class StudyJournalRead(BaseModel):
    """A day as its author sees it."""

    version: int
    draft: StudyNotes
    updated_on: date
    shared: Optional[StudyNotes]
    shared_on: Optional[date]
    comments: list[StudyCommentRead]


class StudySharedJournalRead(BaseModel):
    """A day as others see it. Drafts, even that there is one, never get here."""

    shared: StudyNotes
    shared_on: date
    comments: list[StudyCommentRead]


class StudyCarriedNote(BaseModel):
    """What the learner set out to do, written on the study day before."""

    date: date
    text: str


class StudyLogDay(BaseModel):
    date: date
    results: list[StudyResult]
    carried: Optional[StudyCarriedNote]


class StudyOwnDay(StudyLogDay):
    journal: Optional[StudyJournalRead]


class StudyLearnerDay(StudyLogDay):
    journal: Optional[StudySharedJournalRead]


# ── learning results on a path ──────────────────────────────────────────


class StudyReportItem(BaseModel):
    """A learning path a report can be opened for."""

    path_uuid: str
    name: str


class StudyCount(BaseModel):
    done: int = 0
    total: int = 0


class StudyCounts(BaseModel):
    """Lesson sections read, and quizzes and exercises passed."""

    sections: StudyCount = PydanticField(default_factory=StudyCount)
    quizzes: StudyCount = PydanticField(default_factory=StudyCount)
    exercises: StudyCount = PydanticField(default_factory=StudyCount)


class StudyTrendDay(BaseModel):
    """What was read and passed up to and including a day."""

    date: date
    sections: int
    quizzes: int
    exercises: int


class StudyReportSection(BaseModel):
    # Both empty for a lesson that is not split into sections.
    section_id: str
    title: str
    read: bool
    # None for old records without a day.
    read_on: Optional[date]


class StudyReportLesson(BaseModel):
    activity_uuid: str
    name: str
    # The learner cannot open it yet: how many sections it has, but not which.
    locked: bool
    read: StudyCount
    sections: list[StudyReportSection]


StudyWorkState = Literal["not_submitted", "pending", "retrying", "failed", "passed"]


class StudyReportWork(BaseModel):
    activity_uuid: str
    name: str
    kind: Literal["quiz", "exercise"]
    # Where the latest attempt stands. ``passed`` stays true through later attempts.
    state: StudyWorkState
    passed: bool
    passed_on: Optional[date]
    locked: bool


class StudyReportChapter(BaseModel):
    name: str
    counts: StudyCounts
    lessons: list[StudyReportLesson]
    work: list[StudyReportWork]


StudyCourseState = Literal["not_started", "in_progress", "paused", "completed"]


class StudyReportCourse(BaseModel):
    course_uuid: str
    # Empty, like ``chapters``, for a course the learner may not see.
    name: str
    hidden: bool
    required: bool
    state: StudyCourseState
    counts: StudyCounts
    chapters: list[StudyReportChapter]


class StudyReport(StudyReportItem):
    today: date
    # As on the path itself: courses completed of those needed.
    percent: int
    courses_done: int
    courses_needed: int
    # Assignments passed before whose latest attempt is not.
    retaking: int
    counts: StudyCounts
    # Four weeks up to today, and the day before them to measure growth from.
    days: list[StudyTrendDay]
    # A plan of this path with something to study today.
    plan_id: Optional[int]
    courses: list[StudyReportCourse]
