import csv
import os
from codecs import BOM_UTF8
from io import BytesIO, StringIO
from pathlib import Path
from unittest.mock import AsyncMock

from fastapi import FastAPI, HTTPException, Request
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from httpx import ASGITransport, AsyncClient
from pypdf import PdfReader
import pytest
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.core.events.database import get_db_session
from src.db.courses.activities import ActivityTypeEnum
from src.db.courses.assignments import AssignmentUserSubmission, AssignmentUserSubmissionStatus
from src.db.courses.imagepit_completion import CompletionPolicy
from src.db.trail_runs import StatusEnum, TrailRun
from src.db.trail_steps import TrailStep
from src.db.trails import Trail
from src.db.usergroup_resources import UserGroupResource
from src.db.usergroup_user import UserGroupUser
from src.db.usergroups import UserGroup
from src.db.users import PublicUser, User
from src.routers.courses.imagepit_gradebook import router
from src.security.auth import get_current_user
from src.security.features_utils.dependencies import require_courses_feature
from src.services.courses import course_report
from src.services.courses.course_gradebook import CourseGradebook, GradebookLearner
from src.services.courses.course_report import (
    CourseReport,
    CourseReportCohort,
    list_course_report_cohorts,
    prepare_course_report,
    render_course_report,
    render_course_report_csv,
)
from src.services.courses.imagepit_completion import set_policy


@pytest.fixture
def report_font(tmp_path, monkeypatch):
    if Path(os.getenv("LEARNHOUSE_REPORT_FONT", "/usr/share/fonts/noto/NotoSansCJK-Regular.ttc")).is_file():
        return
    # Without the deployment font, exercise PDF text extraction with a minimal Unicode font.
    report_characters = (
        "コース成績レポート企業開催回対象名件（）受講進捗教材なしの課題章クイズ・提出状況未設定第社…　"
        "修了状態未修了理由未完了の教材あり、再挑戦が必要休止中要確認採点待ち山田太郎"
    )
    codepoints = set(range(32, 127)) | set(map(ord, report_characters))
    cmap = {codepoint: f"uni{codepoint:04X}" for codepoint in sorted(codepoints)}
    glyph_names = [".notdef", *cmap.values()]

    font = FontBuilder(1000)
    font.setupGlyphOrder(glyph_names)
    font.setupCharacterMap(cmap)
    font.setupGlyf({name: TTGlyphPen(None).glyph() for name in glyph_names})
    font.setupHorizontalMetrics({name: (600, 0) for name in glyph_names})
    font.setupHorizontalHeader(ascent=800, descent=-200)
    font.setupNameTable({"familyName": "Report Test", "styleName": "Regular", "psName": "ReportTest-Regular"})
    font.setupOS2()
    font.setupPost()
    font_path = tmp_path / "report-test.ttf"
    font.save(font_path)
    monkeypatch.setenv("LEARNHOUSE_REPORT_FONT", str(font_path))


def csv_records(data: bytes) -> list[dict[str, str]]:
    return list(csv.DictReader(StringIO(data.decode("utf-8-sig"))))


def pdf_text(data: bytes) -> str:
    # pypdf can include NULs between characters extracted from the Noto CJK collection.
    return "\n".join(page.extract_text() for page in PdfReader(BytesIO(data)).pages).replace("\x00", "")


def full_name(user) -> str:
    return f"{user.first_name} {user.last_name}"


@pytest.fixture
async def report_cohorts(db, course, activity, assignment, assignment_task, regular_user, admin_user, request):
    configured = getattr(request, "param", None) == "required_assignment"
    if configured:
        activity.activity_type = ActivityTypeEnum.TYPE_ASSIGNMENT
        await db.commit()
        await set_policy(db, course, [assignment.assignment_uuid])

    for group_id, label, learner, grade, complete in (
        (11, "A社 / 第1回", regular_user, 80, True),
        (12, "B社 / 第1回", admin_user, 0, False),
    ):
        db.add(UserGroup(id=group_id, org_id=course.org_id, name=label, description=""))
        db.add(UserGroupResource(
            usergroup_id=group_id, org_id=course.org_id, resource_uuid=course.course_uuid,
        ))
        db.add(UserGroupUser(usergroup_id=group_id, org_id=course.org_id, user_id=learner.id))
        trail = Trail(org_id=course.org_id, user_id=learner.id)
        db.add(trail)
        await db.flush()
        run = TrailRun(
            course_id=course.id, org_id=course.org_id, user_id=learner.id, trail_id=trail.id,
            creation_date="", update_date="",
            status=StatusEnum.STATUS_PAUSED if configured and not complete else StatusEnum.STATUS_IN_PROGRESS,
        )
        db.add(run)
        await db.flush()
        db.add(TrailStep(
            complete=complete, teacher_verified=False, grade="", trailrun_id=run.id,
            trail_id=trail.id, activity_id=activity.id, course_id=course.id,
            org_id=course.org_id, user_id=learner.id, creation_date="", update_date="",
        ))
        db.add(AssignmentUserSubmission(
            grade=grade, submission_status=AssignmentUserSubmissionStatus.GRADED,
            user_id=learner.id, assignment_id=assignment.id,
            assignmentusersubmission_uuid=f"aus_report_{group_id}",
            creation_date="", update_date="",
        ))
    await db.commit()


async def test_each_report_uses_only_its_company_learners(db, course, report_cohorts, regular_user, admin_user):
    a = await prepare_course_report(course, CourseReportCohort(group_id=11, company="A社", session="第1回"), db)
    b = await prepare_course_report(course, CourseReportCohort(group_id=12, company="B社", session="第1回"), db)
    assert a.cohort.company == "A社"
    assert b.cohort.company == "B社"
    assert a.total_activities == b.total_activities == 1
    assert a.completed == {regular_user.id: 1}
    assert b.completed == {}
    assert [(row.user_id, row.results[0].display_grade) for row in a.gradebook.learners] == [
        (regular_user.id, "80/100")
    ]
    assert [(row.user_id, row.results[0].display_grade) for row in b.gradebook.learners] == [
        (admin_user.id, "0/100")
    ]


async def test_report_rejects_overlapping_enrolled_learners(db, course, report_cohorts, admin_user):
    db.add(UserGroupUser(usergroup_id=11, org_id=course.org_id, user_id=admin_user.id))
    await db.commit()
    for cohort in await list_course_report_cohorts(course, db):
        with pytest.raises(HTTPException) as exc:
            await prepare_course_report(course, cohort, db)
        assert exc.value.status_code == 409


async def test_report_csv_has_utf8_bom_and_neutralizes_formula_fields(
    db, course, assignment, regular_user, report_cohorts,
):
    company, session = "=1+1", "+2+2"
    group = await db.get(UserGroup, 11)
    group.name = f"{company} / {session}"
    assignment.title = "  ＠3+3"
    learner = await db.get(User, regular_user.id)
    learner.username = "\t受講者"
    learner.first_name, learner.last_name = "=4+4", "山田"
    await db.commit()

    cohort = CourseReportCohort(group_id=group.id, company=company, session=session)
    data = render_course_report_csv(await prepare_course_report(course, cohort, db))

    assert data.startswith(BOM_UTF8)
    rows = list(csv.reader(StringIO(data.decode("utf-8-sig"))))
    assert rows == [
        ["企業", "開催回", "受講者", "利用者名", "完了教材数", "全教材数", "'  ＠3+3"],
        ["'=1+1", "'+2+2", "'=4+4 山田", "'\t受講者", "1", "1", "80/100"],
    ]


@pytest.fixture
async def report_client(engine, course, report_cohorts, regular_user, admin_user):
    app = FastAPI()
    app.include_router(router, prefix="/courses")
    operator = PublicUser.model_validate(admin_user)
    learner = PublicUser.model_validate(regular_user)

    async def current_user(request: Request):
        return learner if request.headers.get("x-fixture-role") == "learner" else operator

    async def request_db():
        async with AsyncSession(engine, expire_on_commit=False) as session:
            yield session

    app.dependency_overrides[get_current_user] = current_user
    app.dependency_overrides[get_db_session] = request_db
    app.dependency_overrides[require_courses_feature] = lambda: None
    path = f"/courses/{course.course_uuid}/gradebook"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://example.test") as client:
        yield client, path


async def test_course_report_cohorts_endpoint_requires_grading_permission(report_client):
    client, path = report_client
    url = f"{path}/report-cohorts"
    denied = await client.get(url, headers={"x-fixture-role": "learner"})
    assert denied.status_code == 403

    response = await client.get(url)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    assert response.json() == [
        {"group_id": 11, "company": "A社", "session": "第1回"},
        {"group_id": 12, "company": "B社", "session": "第1回"},
    ]


@pytest.mark.parametrize("extension", ["csv", "pdf"])
async def test_course_report_downloads_keep_same_course_companies_separate(
    report_client, report_font, chapter, assignment, regular_user, admin_user, extension,
):
    client, path = report_client
    unfiltered = await client.get(path)
    assert {row["username"] for row in unfiltered.json()["learners"]} == {regular_user.username, admin_user.username}

    a = {"group_id": 11, "company": "A社", "session": "第1回"}
    b = {"group_id": 12, "company": "B社", "session": "第1回"}
    for selection, expected, other, done, grade in (
        (a, regular_user, admin_user, "1", "80/100"),
        (b, admin_user, regular_user, "0", "0/100"),
    ):
        url = f"{path}/report.{extension}"
        denied = await client.post(url, json=selection, headers={"x-fixture-role": "learner"})
        assert denied.status_code == 403
        response = await client.post(url, json=selection)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "private, no-store"
        if extension == "csv":
            assert csv_records(response.content) == [{
                "企業": selection["company"], "開催回": "第1回",
                "受講者": full_name(expected), "利用者名": expected.username,
                "完了教材数": done, "全教材数": "1", assignment.title: grade,
            }]
        else:
            assert response.headers["content-type"] == "application/pdf"
            content = pdf_text(response.content)
            for value in (
                f"{full_name(expected)}（{expected.username}）", selection["company"],
                chapter.name, assignment.title, grade, f"{done}/1",
            ):
                assert value in content
            assert other.username not in content
            assert full_name(other) not in content
            assert "修了状態" not in content
        assert (await client.post(url, json={**selection, "company": "C社"})).status_code == 404


@pytest.mark.parametrize("report_cohorts", ["required_assignment"], indirect=True)
async def test_configured_reports_keep_completion_and_progress_separate(
    report_client, report_font, regular_user, admin_user, assignment,
):
    client, path = report_client
    for group_id, company, learner, other, done, grade, status, reasons in (
        (11, "A社", regular_user, admin_user, "1", "80/100", "修了", ""),
        (12, "B社", admin_user, regular_user, "0", "0/100", "未修了", "休止中、未完了の教材あり、再挑戦が必要"),
    ):
        selection = {"group_id": group_id, "company": company, "session": "第1回"}
        csv_response = await client.post(f"{path}/report.csv", json=selection)
        assert csv_response.status_code == 200
        assert csv_records(csv_response.content) == [{
            "企業": company, "開催回": "第1回",
            "受講者": full_name(learner), "利用者名": learner.username,
            "完了教材数": done, "全教材数": "1",
            "修了状態": status, "未修了理由": reasons, assignment.title: grade,
        }]

        pdf_response = await client.post(f"{path}/report.pdf", json=selection)
        assert pdf_response.status_code == 200
        content = pdf_text(pdf_response.content)
        assert other.username not in content
        assert f"受講進捗　{done}/1" in content
        assert f"修了状態　{status}" in content
        if reasons:
            assert f"未修了理由　{reasons}" in content
        else:
            assert "未修了理由" not in content


async def test_report_rejects_duplicate_unlinked_and_empty_cohorts(db, course, report_cohorts):
    for id, name in ((13, "A社 / 第1回"), (14, "C社 / 第1回"), (15, "A社 / 第2回")):
        db.add(UserGroup(id=id, org_id=course.org_id, name=name, description=""))
        if id != 14:
            db.add(UserGroupResource(
                usergroup_id=id, org_id=course.org_id, resource_uuid=course.course_uuid,
            ))
    await db.commit()

    assert [item.group_id for item in await list_course_report_cohorts(course, db)] == [15, 12]
    for selection, status in (
        (CourseReportCohort(group_id=11, company="A社", session="第1回"), 404),
        (CourseReportCohort(group_id=13, company="A社", session="第1回"), 404),
        (CourseReportCohort(group_id=14, company="C社", session="第1回"), 404),
        (CourseReportCohort(group_id=15, company="A社", session="第2回"), 409),
        (CourseReportCohort(group_id=12, company="A社", session="第1回"), 404),
    ):
        with pytest.raises(HTTPException) as exc:
            await prepare_course_report(course, selection, db)
        assert exc.value.status_code == status


async def test_report_rejects_cohort_when_gradebook_no_longer_has_learners(
    db, course, report_cohorts, regular_user, monkeypatch,
):
    read_gradebook = AsyncMock(return_value=CourseGradebook(
        chapters=[], assignments=[], learners=[],
        completion_policy=CompletionPolicy(required_assignment_uuids=[], eligible_assignment_uuids=[], locked=True),
    ))
    monkeypatch.setattr(course_report, "read_course_gradebook", read_gradebook)
    selection = CourseReportCohort(group_id=11, company="A社", session="第1回")

    with pytest.raises(HTTPException) as error:
        await prepare_course_report(course, selection, db)

    assert error.value.status_code == 409
    assert error.value.detail == "No enrolled learners in report cohort"
    read_gradebook.assert_awaited_once_with(course, db, user_ids={regular_user.id})


@pytest.mark.parametrize(("status", "ungraded", "label"), [
    (AssignmentUserSubmissionStatus.SUBMITTED, True, "提出済み・採点対象外"),
    (AssignmentUserSubmissionStatus.LATE, True, "提出済み・採点対象外"),
    (AssignmentUserSubmissionStatus.SUBMITTED, False, "採点待ち"),
    (AssignmentUserSubmissionStatus.PENDING, False, "作業中"),
    (None, False, "未提出"),
])
async def test_report_csv_labels_assignments_without_a_grade(
    db, course, report_cohorts, assignment, regular_user, status, ungraded, label,
):
    submission = (await db.exec(select(AssignmentUserSubmission).where(
        AssignmentUserSubmission.assignment_id == assignment.id,
        AssignmentUserSubmission.user_id == regular_user.id,
    ))).one()
    if status is None:
        await db.delete(submission)
    else:
        submission.submission_status = status
    assignment.ungraded = ungraded
    await db.commit()
    selection = CourseReportCohort(group_id=11, company="A社", session="第1回")

    report = await prepare_course_report(course, selection, db)

    assert csv_records(render_course_report_csv(report)) == [{
        "企業": "A社", "開催回": "第1回",
        "受講者": full_name(regular_user), "利用者名": regular_user.username,
        "完了教材数": "1", "全教材数": "1", assignment.title: label,
    }]


def test_pdf_report_paginates_learners_without_assignments_or_activities(report_font):
    learners = [
        GradebookLearner(user_id=index, username=f"  Learner\n {index:02d}  ", results=[])
        for index in range(1, 21)
    ]
    report = CourseReport(
        course_name="A" * 260,
        cohort=CourseReportCohort(group_id=11, company="A社", session="第1回"),
        gradebook=CourseGradebook(
            chapters=[], assignments=[], learners=learners,
            completion_policy=CompletionPolicy(required_assignment_uuids=[], eligible_assignment_uuids=[], locked=True),
        ),
        completed={},
        total_activities=0,
    )

    # pypdf can include NULs between characters extracted from the Noto CJK collection.
    pages = [page.extract_text().replace("\x00", "") for page in PdfReader(BytesIO(render_course_report(report))).pages]
    assert len(pages) > 1
    assert "Learner 01" in pages[0]
    assert "Learner 20" in pages[-1]
    content = "\n".join(pages)
    assert "A" * 249 + "…" in "".join(content.split())
    assert content.count("対象教材なし") == len(learners)
    assert content.count("成績対象の課題なし") == len(learners)


async def test_configured_csv_never_infers_completion_from_progress_if_decision_missing(
    db, course, report_cohorts,
):
    report = await prepare_course_report(course, CourseReportCohort(group_id=11, company="A社", session="第1回"), db)
    report.gradebook.completion_policy.required_assignment_uuids = ["missing"]
    [row] = csv_records(render_course_report_csv(report))
    assert [row[column] for column in ("完了教材数", "全教材数", "修了状態", "未修了理由")] == ["1", "1", "未修了", "要確認"]


@pytest.mark.parametrize(("first_name", "last_name", "in_csv", "in_pdf"), [
    # The sign-up form stores "山田 太郎" as first_name="山田", last_name="太郎".
    ("山田", "太郎", "山田 太郎", "山田 太郎（regular）"),
    (" 山田 ", "　太郎　", "山田 太郎", "山田 太郎（regular）"),
    ("山田", "", "山田", "山田（regular）"),
    ("", "太郎", "太郎", "太郎（regular）"),
    ("=1+1", "太郎", "'=1+1 太郎", "=1+1 太郎（regular）"),
    ("", "", "regular", "regular"),
    ("  ", "　", "regular", "regular"),
])
async def test_reports_name_the_learner_and_fall_back_to_the_username(
    db, course, report_cohorts, report_font, regular_user, first_name, last_name, in_csv, in_pdf,
):
    learner = await db.get(User, regular_user.id)
    learner.first_name, learner.last_name = first_name, last_name
    await db.commit()

    report = await prepare_course_report(course, CourseReportCohort(group_id=11, company="A社", session="第1回"), db)

    [row] = csv_records(render_course_report_csv(report))
    assert (row["受講者"], row["利用者名"]) == (in_csv, "regular")
    content = pdf_text(render_course_report(report))
    assert in_pdf in content.splitlines()


async def test_reports_tell_learners_with_the_same_name_apart(
    db, course, report_cohorts, report_font, regular_user, admin_user,
):
    membership = (await db.exec(select(UserGroupUser).where(UserGroupUser.usergroup_id == 12))).one()
    await db.delete(membership)
    db.add(UserGroupUser(usergroup_id=11, org_id=course.org_id, user_id=admin_user.id))
    for user in (regular_user, admin_user):
        learner = await db.get(User, user.id)
        learner.first_name, learner.last_name = "山田", "太郎"
    await db.commit()

    report = await prepare_course_report(course, CourseReportCohort(group_id=11, company="A社", session="第1回"), db)

    assert [(row["受講者"], row["利用者名"], row["完了教材数"]) for row in csv_records(render_course_report_csv(report))] == [
        ("山田 太郎", "admin", "0"), ("山田 太郎", "regular", "1"),
    ]
    content = pdf_text(render_course_report(report))
    assert content.index("山田 太郎（admin）") < content.index("山田 太郎（regular）")
