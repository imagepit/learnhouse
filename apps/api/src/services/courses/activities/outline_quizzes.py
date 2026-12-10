from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

from fastapi import HTTPException, Request
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.core.ee_hooks import notify_ee_course_content_changed
from src.db.courses.activities import Activity, ActivitySubTypeEnum, ActivityTypeEnum
from src.db.courses.assignments import (
    ASSIGNMENT_MARKDOWN_LIMIT,
    Assignment,
    AssignmentTask,
    AssignmentTaskTypeEnum,
    GradingTypeEnum,
    SolutionRevealEnum,
)
from src.db.courses.chapter_activities import ChapterActivity
from src.db.courses.chapters import Chapter
from src.db.courses.course_chapters import CourseChapter
from src.db.courses.courses import Course
from src.db.users import APITokenUser
from src.security.features_utils.usage import check_limits_with_usage, increase_feature_usage
from src.security.rbac import AccessAction, check_resource_access
from src.services.ai.rag.queue import index_activity
from src.services.courses.activities.activities import (
    OUTLINE_QUIZ_METADATA,
    authorize_outline_import,
    outline_quiz_binding,
)
from src.services.courses.activities.assignments import authorize_assignment_access
from src.services.courses.activities.utils import track_activity_created


class OutlineQuizOption(BaseModel):
    text: str = Field(min_length=1)
    correct: bool


class OutlineQuizQuestion(BaseModel):
    prompt: str = Field(min_length=1, max_length=ASSIGNMENT_MARKDOWN_LIMIT)
    response_type: Literal["single", "multiple"]
    options: list[OutlineQuizOption] = Field(min_length=2)

    @model_validator(mode="after")
    def validate_answer(self):
        correct = sum(option.correct for option in self.options)
        if not correct or (self.response_type == "single" and correct != 1):
            raise ValueError("Correct options do not match the question response type")
        return self


class OutlineQuiz(BaseModel):
    document_id: UUID
    title: str = Field(min_length=1)
    revision: int = Field(ge=1)
    solution: str = Field(min_length=1, max_length=ASSIGNMENT_MARKDOWN_LIMIT)
    questions: list[OutlineQuizQuestion] = Field(min_length=1)


class OutlineQuizImport(BaseModel):
    course_id: str = Field(min_length=1)
    edition_id: str = Field(min_length=1)
    quizzes: list[OutlineQuiz] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_documents(self):
        if len({quiz.document_id for quiz in self.quizzes}) != len(self.quizzes):
            raise ValueError("Each Outline quiz document must appear once")
        return self


class ImportedOutlineQuiz(BaseModel):
    document_id: UUID
    activity_uuid: str
    assignment_uuid: str
    task_uuid: str | None = None
    revision: int
    created: bool


def quiz_contents(quiz: OutlineQuiz) -> dict:
    return {
        "grading_mode": "all_or_nothing",
        "questions": [
            {
                "questionUUID": f"question_{uuid4()}",
                "questionText": question.prompt,
                "questionTextFormat": "markdown",
                "response_type": question.response_type,
                "options": [
                    {
                        "optionUUID": f"option_{uuid4()}",
                        "text": option.text,
                        "type": "text",
                        "assigned_right_answer": option.correct,
                    }
                    for option in question.options
                ],
            }
            for question in quiz.questions
        ],
    }


async def add_quiz(
    db: AsyncSession, course: Course, chapter: Chapter, quiz: OutlineQuiz, order: int, now: str
) -> tuple[Activity, str]:
    parent = dict(org_id=course.org_id, course_id=course.id, chapter_id=chapter.id)
    timestamps = dict(creation_date=now, update_date=now)
    activity_uuid = f"activity_{uuid4()}"
    assignment_uuid = f"assignment_{uuid4()}"
    activity = Activity(
        org_id=course.org_id,
        course_id=course.id,
        name=quiz.title,
        activity_uuid=activity_uuid,
        activity_type=ActivityTypeEnum.TYPE_ASSIGNMENT,
        activity_sub_type=ActivitySubTypeEnum.SUBTYPE_ASSIGNMENT_ANY,
        published=True,
        extra_metadata={
            OUTLINE_QUIZ_METADATA: {
                "documentId": str(quiz.document_id),
                "activityUuid": activity_uuid,
                "assignmentUuid": assignment_uuid,
                "revision": quiz.revision,
            }
        },
        **timestamps,
    )
    db.add(activity)
    await db.flush()
    db.add(ChapterActivity(activity_id=activity.id, order=order, **parent, **timestamps))

    assignment = Assignment(
        activity_id=activity.id,
        assignment_uuid=assignment_uuid,
        title=quiz.title,
        description="",
        published=True,
        grading_type=GradingTypeEnum.PERCENTAGE,
        auto_grading=True,
        show_correct_answers=True,
        allow_retries=True,
        max_retries=0,
        solution=quiz.solution,
        solution_format="markdown",
        solution_reveal=SolutionRevealEnum.AFTER_GRADING,
        **parent,
        **timestamps,
    )
    db.add(assignment)
    await db.flush()
    contents = quiz_contents(quiz)
    task = AssignmentTask(
        activity_id=activity.id,
        assignment_id=assignment.id,
        assignment_task_uuid=f"assignmenttask_{uuid4()}",
        assignment_type=AssignmentTaskTypeEnum.QUIZ,
        title=quiz.title,
        description="",
        hint="",
        contents=contents,
        order=0,
        **parent,
        **timestamps,
    )
    db.add(task)
    await db.flush()
    await db.refresh(assignment)
    await db.refresh(task)
    if (
        assignment.solution != quiz.solution
        or assignment.solution_format != "markdown"
        or assignment.solution_reveal != SolutionRevealEnum.AFTER_GRADING
        or assignment.grading_type != GradingTypeEnum.PERCENTAGE
        or not (assignment.published and assignment.auto_grading and assignment.show_correct_answers
                and assignment.allow_retries)
        or assignment.max_retries != 0
        or task.assignment_type != AssignmentTaskTypeEnum.QUIZ
        or task.contents != contents
    ):
        raise HTTPException(status_code=500, detail="Saved Outline quiz did not match the request")
    return activity, task.assignment_task_uuid


async def import_outline_quizzes(
    request: Request, course_uuid: str, source: OutlineQuizImport, current_user: APITokenUser, db: AsyncSession
) -> list[ImportedOutlineQuiz]:
    if not isinstance(current_user, APITokenUser) or not authorize_outline_import(request, current_user):
        raise HTTPException(status_code=403, detail="Outline import token required")
    await check_resource_access(request, db, current_user, course_uuid, AccessAction.UPDATE)
    await authorize_assignment_access(request, db, current_user, course_uuid, AccessAction.CREATE)
    course = (await db.execute(
        select(Course).where(Course.course_uuid == course_uuid, Course.org_id == current_user.org_id)
        .with_for_update().execution_options(populate_existing=True)
    )).scalars().first()
    if course is None:
        raise HTTPException(status_code=404, detail="Course not found")
    course_binding = (course.extra_metadata or {}).get("outline")
    if (not isinstance(course_binding, dict) or course_binding.get("courseId") != source.course_id
            or course_binding.get("editionId") != source.edition_id):
        raise HTTPException(status_code=409, detail="Course does not match the Outline binding")

    linked_chapters = (await db.execute(
        select(Chapter, CourseChapter.order)
        .join(CourseChapter, CourseChapter.chapter_id == Chapter.id)
        .where(CourseChapter.course_id == course.id, Chapter.course_id == course.id)
    )).all()
    quiz_chapters = [
        chapter for chapter, _ in linked_chapters
        if ((chapter.extra_metadata or {}).get("outline") or {}).get("materialType") == "quiz"
    ]
    if len(quiz_chapters) > 1:
        raise HTTPException(status_code=409, detail="Course has more than one Outline quiz chapter")
    quiz_chapter = quiz_chapters[0] if quiz_chapters else None

    existing = {}
    quiz_task_uuid = (
        select(AssignmentTask.assignment_task_uuid)
        .where(AssignmentTask.assignment_id == Assignment.id, AssignmentTask.assignment_type == AssignmentTaskTypeEnum.QUIZ)
        .order_by(AssignmentTask.order.asc().nulls_last(), AssignmentTask.id.asc())
        .limit(1).scalar_subquery()
    )
    activities = (await db.execute(
        select(Activity.extra_metadata, Activity.activity_uuid, ChapterActivity.chapter_id,
               Assignment.assignment_uuid, quiz_task_uuid)
        .outerjoin(ChapterActivity, ChapterActivity.activity_id == Activity.id)
        .outerjoin(Assignment, Assignment.activity_id == Activity.id)
        .where(Activity.course_id == course.id)
    )).all()
    for metadata, activity_uuid, chapter_id, assignment_uuid, task_uuid in activities:
        binding = outline_quiz_binding(metadata, activity_uuid)
        if not binding:
            continue
        document_id = binding["documentId"]
        if (
            document_id in existing or not assignment_uuid or assignment_uuid != binding.get("assignmentUuid")
            or quiz_chapter is None or quiz_chapter.id != chapter_id
        ):
            raise HTTPException(status_code=409, detail="Outline quiz binding is inconsistent")
        existing[document_id] = ImportedOutlineQuiz(
            document_id=document_id, activity_uuid=activity_uuid,
            assignment_uuid=assignment_uuid, task_uuid=task_uuid, revision=binding["revision"], created=False,
        )

    if all(str(quiz.document_id) in existing for quiz in source.quizzes):
        return [existing[str(quiz.document_id)] for quiz in source.quizzes]

    now = str(datetime.now())
    if quiz_chapter is None:
        quiz_chapter = Chapter(
            org_id=course.org_id, course_id=course.id, name="確認クイズ", chapter_uuid=f"chapter_{uuid4()}",
            extra_metadata={"outline": {"materialType": "quiz"}}, creation_date=now, update_date=now,
        )
        db.add(quiz_chapter)
        await db.flush()
        chapter_order = max((order for _, order in linked_chapters if order is not None), default=0) + 1
        db.add(CourseChapter(
            org_id=course.org_id, course_id=course.id, chapter_id=quiz_chapter.id, order=chapter_order,
            creation_date=now, update_date=now,
        ))
    order = (await db.execute(
        select(func.max(ChapterActivity.order)).where(ChapterActivity.chapter_id == quiz_chapter.id)
    )).scalar_one() or 0

    created = []
    for quiz in source.quizzes:
        document_id = str(quiz.document_id)
        if document_id in existing:
            continue
        await check_limits_with_usage("assignments", course.org_id, db)
        order += 1
        activity, task_uuid = await add_quiz(db, course, quiz_chapter, quiz, order, now)
        created.append(activity)
        existing[document_id] = ImportedOutlineQuiz(
            document_id=document_id, activity_uuid=activity.activity_uuid,
            assignment_uuid=activity.extra_metadata[OUTLINE_QUIZ_METADATA]["assignmentUuid"],
            task_uuid=task_uuid, revision=quiz.revision, created=True,
        )
    await db.commit()
    for activity in created:
        await increase_feature_usage("assignments", course.org_id, db)
        index_activity(activity.id)
        await track_activity_created(activity, course, current_user)
    notify_ee_course_content_changed(course.id)
    return [existing[str(quiz.document_id)] for quiz in source.quizzes]
