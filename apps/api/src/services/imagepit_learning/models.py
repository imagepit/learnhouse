"""学習運営サービスとの契約。"""

from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from src.db.courses.assignments import AssignmentUserSubmissionStatus
from src.db.courses.imagepit_completion import CompletionReason


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)


class Person(Model):
    id: int
    username: str
    first_name: str
    last_name: str


class Named(Model):
    id: int
    name: str


class Org(Named):
    slug: str


class Group(Named):
    member: bool
    progress: bool
    members: bool


class Session(Model):
    user: Person
    org: Org
    admin: bool
    groups: list[Group]


class Members(Model):
    user_ids: list[int]
    group_ids: list[int]
    path_uuids: list[str]


class Learner(Model):
    user: Person
    self: bool
    groups: list[int] | None
    member_groups: list[int]


class Section(Model):
    section_id: str
    title: str


class Lesson(Model):
    activity_uuid: str
    name: str
    sections: list[Section]


class Path(Model):
    path_uuid: str
    name: str


class Chapter(Model):
    chapter_uuid: str
    name: str
    lessons: list[Lesson]


class Course(Model):
    course_uuid: str
    name: str
    required: bool
    restricted: bool
    chapters: list[Chapter]


class Outline(Path):
    courses: list[Course]


UUIDs = Annotated[list[str], Field(max_length=1000)]


class MaterialQuery(Model):
    org_id: int
    course_uuids: UUIDs
    chapter_uuids: UUIDs
    activity_uuids: UUIDs


class PlannedChapter(Model):
    name: str
    number: int | None
    lessons: list[Lesson]
    activity_uuids: list[str]


class Materials(Model):
    courses: dict[str, str]
    chapters: dict[str, PlannedChapter]
    activities: dict[str, str]


class Enrollment(Path):
    group_ids: list[int]


class Progress(Model):
    percent: int
    courses_done: int
    courses_needed: int


Kind = Literal["quiz", "exercise"]


class Attempt(Model):
    assignment_uuid: str
    kind: Kind
    state: Literal["not_submitted", "pending", "retrying", "failed", "passed", "unavailable"]
    attempt_number: int
    passed_before: bool


class LessonStatus(Lesson):
    locked: bool
    assignment: Attempt | None


class ChapterStatus(Model):
    chapter_uuid: str
    name: str
    lessons: list[LessonStatus]


class CourseStatus(Model):
    course_uuid: str
    name: str
    required: bool
    hidden: bool
    state: Literal["not_started", "in_progress", "paused", "completed"]
    chapters: list[ChapterStatus]


class PathStatus(Path):
    progress: Progress
    courses: list[CourseStatus]


class ActivityQuery(Model):
    org_id: int
    activity_uuids: UUIDs = Field(default_factory=list)
    since: AwareDatetime | None = None
    until: AwareDatetime | None = None


class Completed(Model):
    activity_uuid: str
    completed_at: AwareDatetime | None
    course_name: str


class Submitted(Model):
    assignment_uuid: str
    at: AwareDatetime
    course_name: str


class Graded(Submitted):
    attempt_number: int
    passed: bool


class Assignment(Model):
    activity_uuid: str
    kind: Kind


class Place(Model):
    name: str
    chapter_uuid: str | None
    chapter_name: str | None
    course_uuid: str
    course_name: str
    order: tuple[int, int, int, int]
    sections: list[Section]


class ActivityLog(Model):
    completed: list[Completed]
    submitted: list[Submitted]
    graded: list[Graded]
    assignments: dict[str, Assignment]
    lessons: dict[str, Place]


class Reader(Model):
    org_id: int
    recordable: bool
    name: str
    chapter_name: str
    course_name: str
    sections: list[Section]


class GradebookAssignment(Model):
    assignment_uuid: str
    title: str
    chapter_id: int | None
    max_grade: int
    ungraded: bool


class Result(Model):
    assignment_uuid: str
    status: AssignmentUserSubmissionStatus
    display_grade: str | None


class Completion(Model):
    completed: bool
    reasons: list[CompletionReason]


class Grades(Model):
    user_id: int
    username: str
    first_name: str
    last_name: str
    completed_activities: int
    results: list[Result]
    completion: Completion | None


class Cohort(Named):
    user_ids: list[int]


class Gradebook(Model):
    org_id: int
    course_uuid: str
    name: str
    chapters: list[Named]
    assignments: list[GradebookAssignment]
    required_assignment_uuids: list[str]
    total_activities: int
    learners: list[Grades]
    groups: list[Cohort]
