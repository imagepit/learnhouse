"""Automatic checks of Java ZIP files. No network and no running program."""

import base64
import io
import random
import zipfile
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

from src.db.courses.assignments import (
    AssignmentTaskCreate,
    AssignmentTaskSubmission,
    AssignmentTaskSubmissionCreate,
    AssignmentTaskSubmissionUpdate,
    AssignmentTaskTypeEnum,
    AssignmentTaskUpdate,
    AssignmentUserSubmission,
    AssignmentUserSubmissionStatus,
)
from src.services.courses.activities import assignment_ai_grading, assignments, code_blanks_judge0, java_zip
from src.services.courses.transfer import package_export, package_restore, package_verify, storage_utils
from src.services.courses.transfer.package_check import check_package
from src.services.courses.transfer.package_format import PackageError, build_package, digest
from src.tests.services.test_package_export import EXPORT_OPTIONS
from src.tests.services.test_package_export import teaching_course as _teaching_course
from src.tests.services.test_package_restore import _package

teaching_course = _teaching_course

DRIVER = 'class AutoCheck { public static void main(String[] a) { Main.main(a); } } // private-driver'


def definition(**overrides):
    return {
        "format": "java_zip",
        "required_files": ["Main.java"],
        "main_class": "Main",
        "test_cases": [
            {"id": "one", "label": "3人で割る", "stdin": "3\n", "expectedStdout": "private-1000"},
            {"id": "two", "label": "4人で割る", "stdin": "4\n", "expectedStdout": "750円\n余り0円"},
        ],
        **overrides,
    }


def make_zip(files):
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return raw.getvalue()


def unpack(bundle):
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(bundle))) as archive:
        return {name: archive.read(name).decode() for name in archive.namelist()}


def b64(text):
    return base64.b64encode(text.encode()).decode() if text else "-"


def run_result(*cases, compile_line="compile 0 -", status=3):
    lines = [compile_line] + [f"case {n} {code} {b64(out)} -" for n, (code, out) in enumerate(cases)]
    return {"status": {"id": status}, "stdout": "\n".join(lines) + "\n"}


@pytest.mark.parametrize("changes", [
    {"required_files": []},
    {"required_files": ["README.txt"]},
    {"required_files": ["../Main.java"]},
    {"required_files": ["/Main.java"]},
    {"main_class": "Main; rm"},
    {"source_root": "../src"},
    {"support_files": ["A.java"]},
    {"support_files": [{"path": "A.java", "content": 1}]},
    {"support_files": [{"path": "A.java", "content": ""}, {"path": "A.java", "content": ""}]},
    {"data_files": ["C:\\x"]},
    {"test_cases": []},
    {"test_cases": ["one"]},
    {"test_cases": [{"id": "x", "label": " "}]},
    {"test_cases": [{"id": "x", "label": "a", "weight": True}]},
    {"test_cases": [{"id": "x", "label": "a"}] * 2},
    {"test_cases": [{"id": str(n), "label": "a"} for n in range(9)]},
    {"grading_mode": "client"},
])
def test_invalid_definitions_are_rejected(changes):
    with pytest.raises(HTTPException) as error:
        java_zip.validate_definition(definition(**changes))
    assert error.value.status_code == 422


def test_only_a_scoring_change_gets_a_new_version():
    first = java_zip.validate_definition(definition(version="client", junk=1))
    assert first["version"] != "client" and "junk" not in first
    same = java_zip.validate_definition(definition(instructions="説明"), first)
    assert same["version"] == first["version"]
    assert java_zip.validate_definition(definition(main_class="App"), first)["version"] != first["version"]


@pytest.mark.parametrize("reveal", [False, True])
def test_learners_never_see_check_files_or_expected_output(reveal):
    contents = java_zip.validate_definition(
        definition(support_files=[{"path": "AutoCheck.java", "content": DRIVER}])
    )
    public = assignments._strip_answer_key(contents, keep_answer_keys=reveal)
    assert public["test_cases"] == [{"id": "one", "label": "3人で割る"}, {"id": "two", "label": "4人で割る"}]
    for private in ("private", "AutoCheck", contents["version"]):
        assert private not in str(public)


@pytest.mark.parametrize("prefix", ["", "split-bill/", "a/b/"])
def test_zip_may_wrap_the_program_in_a_folder(prefix):
    contents = java_zip.validate_definition(definition(
        support_files=[{"path": "AutoCheck.java", "content": DRIVER}], data_files=["setting.txt"],
    ))
    files = unpack(java_zip.build_bundle(make_zip({
        prefix + "Main.java": "\ufeffclass Main {}", prefix + "app/Bill.java": "package app;",
        prefix + "AutoCheck.java": "learner copy", prefix + "Main.class": "x",
        prefix + "setting.txt": "税率=10", prefix + "note.txt": "x", prefix + "out/Old.java": "x",
        prefix + "docs/": "", "__MACOSX/" + prefix + "._Main.java": "x", prefix + ".idea/X.java": "x",
    }), contents))
    assert files == {
        "main/Main.java": "class Main {}", "main/app/Bill.java": "package app;",
        "main/AutoCheck.java": DRIVER, "data/setting.txt": "税率=10",
        "main-class": "Main", "cases/0": "3\n", "cases/1": "4\n",
    }
    assert "private-1000" not in str(files)


def test_gradle_project_uses_its_source_folder_without_tests():
    contents = java_zip.validate_definition(definition(
        source_root="src/main/java", main_class="shop.Main",
        required_files=["build.gradle", "src/main/java/shop/Main.java"],
    ))
    files = unpack(java_zip.build_bundle(make_zip({
        "build.gradle": "", "src/main/java/shop/Main.java": "m", "src/test/java/shop/MainTest.java": "t",
        "build/generated/G.java": "g",
    }), contents))
    assert {name for name in files if name.startswith("main/")} == {"main/shop/Main.java"}


def test_unusable_zip_files_are_explained(monkeypatch):
    contents = java_zip.validate_definition(definition(required_files=["Main.java", "Bill.java"]))
    bomb = make_zip({"Main.java": "a" * (java_zip.MAX_TEXT + 1), "Bill.java": ""})
    encrypted = bytearray(make_zip({"Main.java": "a", "Bill.java": "b"}))
    for marker, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        start = -1
        while (start := encrypted.find(marker, start + 1)) >= 0:
            encrypted[start + offset] |= 1
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("Main.java", "class Main {}" * 50)
        archive.writestr("Bill.java", "b")
    broken = bytearray(packed.getvalue())
    broken[30 + len("Main.java")] = 0xFF  # An invalid deflate block
    noise = "".join(chr(33 + b % 90) for b in random.Random(1).randbytes(java_zip.MAX_TEXT - 1))
    monkeypatch.setattr(java_zip, "MAX_ZIP", 2 * 1024 * 1024)
    damaged = make_zip({"Main.java": "abcdef", "Bill.java": "b"}).replace(b"abcdef", b"abcdeX", 1)
    for raw, reason, files in (
        (b"not a zip", "not_a_zip", []),
        (bytes(encrypted), "not_a_zip", []),
        (damaged, "not_a_zip", []),
        (bytes(broken), "not_a_zip", []),
        (b"0" * (java_zip.MAX_ZIP + 1), "too_large", []),
        (make_zip({f"F{n}.java": "" for n in range(java_zip.MAX_FILES + 1)}
                  | {"Main.java": "", "Bill.java": ""}), "too_large", []),
        (make_zip({"Main.java": noise, "Bill.java": noise[::-1], "C.java": noise[1:] + "a"}), "too_large", []),
        (bomb, "too_large", []),
        (make_zip({f"f{n}.txt": "" for n in range(java_zip.MAX_ENTRIES + 1)}), "too_large", []),
        (make_zip({}), "missing_files", ["Main.java", "Bill.java"]),
        (make_zip({"work/Main.java": ""}), "missing_files", ["Bill.java"]),
        (make_zip({"work/main.java": "", "work/Bill.java": ""}), "missing_files", ["Main.java"]),
        (make_zip({"../Main.java": "", "../Bill.java": ""}), "missing_files", ["Main.java", "Bill.java"]),
    ):
        with pytest.raises(java_zip.Rejected) as error:
            java_zip.build_bundle(raw, contents)
        assert (error.value.reason, error.value.files) == (reason, files)


@pytest.mark.parametrize(("mode", "weights", "grade"), [
    ("equal_weight", (1, 1), 50), ("binary", (1, 1), 0), ("custom_weights", (3, 1), 75),
])
def test_scores_follow_the_grading_mode(mode, weights, grade):
    raw = definition(grading_mode=mode)
    for case, weight in zip(raw["test_cases"], weights):
        case["weight"] = weight
    contents = java_zip.validate_definition(raw)
    result = java_zip.read_result(run_result((0, "private-1000  \r\n\n"), (0, "750円")), contents, 100)
    assert result["grade"] == grade
    assert [case["outcome"] for case in result["cases"]] == ["passed", "different"]
    assert "private-1000" not in str(result)


def test_exceptions_and_time_limits_are_wrong_answers():
    contents = java_zip.validate_definition(definition())
    result = java_zip.read_result(run_result((1, "private-1000"), (124, "")), contents, 100)
    assert (result["grade"], [c["outcome"] for c in result["cases"]]) == (0, ["error", "timeout"])
    # The whole run hit its limit after the first check.
    result = java_zip.read_result(run_result((0, "private-1000"), status=5), contents, 100)
    assert [c["outcome"] for c in result["cases"]] == ["passed", "timeout"]


def test_compiler_messages_never_quote_a_check_file():
    contents = java_zip.validate_definition(
        definition(support_files=[{"path": "AutoCheck.java", "content": DRIVER}])
    )
    mine = "src/main/Main.java:3: エラー: ';'がありません\n  int a = 1\n"
    hidden = "src/main/AutoCheck.java:1: エラー: シンボルを見つけられません\n" + DRIVER + "\n"
    both = java_zip.read_result(
        run_result(compile_line="compile 1 " + b64(mine + hidden + "エラー2個\n")), contents, 100
    )
    assert (both["grade"], both["reason"]) == (0, "compile_error")
    assert both["diagnostics"] == "Main.java:3: エラー: ';'がありません\n  int a = 1"
    only_hidden = java_zip.read_result(run_result(compile_line="compile 1 " + b64(hidden)), contents, 100)
    assert (only_hidden["reason"], only_hidden["diagnostics"]) == ("check_mismatch", "")


@pytest.mark.parametrize("result", [
    TimeoutError(),
    ValueError("offline"),
    {"status": {"id": 11}, "stdout": None},
    {"status": {"id": 5}, "stdout": None},
    {"status": {"id": 3}, "stdout": "compile 3 -\n"},
    {"status": {"id": 3}, "stdout": "compile 1 -\n"},
    {"status": {"id": 3}, "stdout": "compile 0 -\ncase 0 0 - -\n"},
    {"status": {"id": 3}, "stdout": "compile 0 -\ncase 9 0 - -\ncase 1 0 - -\n"},
])
async def test_a_failure_on_our_side_is_never_a_zero(monkeypatch, result):
    monkeypatch.setattr(code_blanks_judge0, "run_java", AsyncMock(side_effect=[result]))
    contents = java_zip.validate_definition(definition())
    checked = await java_zip.check(make_zip({"Main.java": ""}), contents, 100)
    assert checked == {"version": contents["version"], "status": "pending"}


def test_required_tests_are_found_but_not_compiled():
    contents = java_zip.validate_definition(definition(
        source_root="src/main/java", main_class="lesson.Check",
        required_files=["src/main/java/lesson/Fee.java", "src/test/java/lesson/FeeTest.java"],
        support_files=[],
    ))
    files = {"src/main/java/lesson/Fee.java": "a", "src/test/java/lesson/FeeTest.java": "b"}
    for prefix in ("", "practice/"):
        raw = java_zip.build_bundle(make_zip({prefix + name: text for name, text in files.items()}), contents)
        names = zipfile.ZipFile(io.BytesIO(base64.b64decode(raw))).namelist()
        assert [name for name in names if name.endswith(".java")] == ["main/lesson/Fee.java"]
    with pytest.raises(java_zip.Rejected) as error:
        java_zip.build_bundle(make_zip({"src/main/java/lesson/Fee.java": "a"}), contents)
    assert error.value.files == ["src/test/java/lesson/FeeTest.java"]


async def test_files_that_cannot_be_prepared(monkeypatch):
    contents = java_zip.validate_definition(definition())
    missing = await java_zip.check(make_zip({"App.java": ""}), contents, 100)
    assert (missing["status"], missing["grade"], missing["reason"]) == ("graded", 0, "missing_files")
    assert (await java_zip.check(None, contents, 100))["status"] == "pending"
    monkeypatch.setattr(java_zip, "build_bundle", Mock(side_effect=MemoryError()))
    assert (await java_zip.check(b"", contents, 100))["status"] == "pending"


def test_a_stored_result_survives_only_with_its_file():
    stored = {"fileUUID": "a.zip", "auto_check": {"grade": 1}}
    assert java_zip.keep_server_result({"fileUUID": "a.zip", "auto_check": {"grade": 9}}, stored) == stored
    assert java_zip.keep_server_result({"fileUUID": "b.zip"}, stored) == {"fileUUID": "b.zip"}
    assert java_zip.keep_server_result(None, stored) is None


@pytest.fixture
def judge(monkeypatch):
    run = AsyncMock(return_value=run_result((0, "private-1000"), (0, "750円\n余り0円")))
    read = Mock(return_value=make_zip({"Main.java": "class Main {}"}))
    monkeypatch.setattr(code_blanks_judge0, "run_java", run)
    monkeypatch.setattr(storage_utils, "read_file_content", read)
    monkeypatch.setattr(assignments, "index_activity", Mock())
    return SimpleNamespace(run=run, read=read)


@pytest.fixture
async def handed_in(db, assignment, assignment_task, regular_user, admin_user, mock_request):
    """Turn the shared task into a Java ZIP task and return a hand-in helper."""
    await assignments.update_assignment_task(
        mock_request, assignment_task.assignment_task_uuid,
        AssignmentTaskUpdate(
            assignment_type=AssignmentTaskTypeEnum.FILE_SUBMISSION, contents=definition(), max_grade_value=100,
        ), admin_user, db,
    )
    assignment.auto_grading = True
    db.add(assignment)
    await db.commit()

    async def row():
        return (await db.execute(assignments.select(AssignmentTaskSubmission).where(
            AssignmentTaskSubmission.assignment_task_id == assignment_task.id,
            AssignmentTaskSubmission.user_id == regular_user.id,
        ).execution_options(populate_existing=True))).scalars().first()

    async def save(payload, **fields):
        return await assignments.handle_assignment_task_submission(
            mock_request, assignment_task.assignment_task_uuid,
            AssignmentTaskSubmissionUpdate(task_submission=payload, **fields), regular_user, db,
        )

    async def submit():
        await assignments.create_assignment_submission(
            mock_request, assignment.assignment_uuid, regular_user, db
        )
        return (await db.execute(assignments.select(AssignmentUserSubmission).where(
            AssignmentUserSubmission.assignment_id == assignment.id,
            AssignmentUserSubmission.user_id == regular_user.id,
        ).execution_options(populate_existing=True))).scalars().one()

    name = f"abc_submission_u{regular_user.id}.zip"
    return SimpleNamespace(row=row, save=save, submit=submit, name=name)


async def test_hand_in_is_checked_and_finalized(judge, handed_in):
    await handed_in.save({"fileUUID": handed_in.name, "auto_check": {"status": "graded", "grade": 100}})
    assert "auto_check" not in (await handed_in.row()).task_submission
    attempt = await handed_in.submit()
    row = await handed_in.row()
    assert (attempt.submission_status, attempt.grade, row.grade) == (AssignmentUserSubmissionStatus.GRADED, 100, 100)
    assert row.manually_graded is False
    assert [c["outcome"] for c in row.task_submission["auto_check"]["cases"]] == ["passed", "passed"]
    assert judge.read.call_args.args[0].endswith("/subs/" + handed_in.name)


async def test_written_answers_keep_the_attempt_waiting(
    judge, handed_in, db, assignment, admin_user, mock_request
):
    await assignments.create_assignment_task(
        mock_request, assignment.assignment_uuid,
        AssignmentTaskCreate(
            title="考え", description="", hint="", assignment_type=AssignmentTaskTypeEnum.OTHER,
            contents={}, max_grade_value=20,
        ), admin_user, db,
    )
    await handed_in.save({"fileUUID": handed_in.name})
    attempt = await handed_in.submit()
    assert attempt.submission_status == AssignmentUserSubmissionStatus.SUBMITTED
    assert (await handed_in.row()).grade == 100


async def test_an_unavailable_judge_waits_for_a_teacher_score(
    judge, handed_in, db, assignment, course, regular_user, admin_user, mock_request
):
    judge.run.side_effect = ValueError("offline")
    await handed_in.save({"fileUUID": handed_in.name})
    attempt = await handed_in.submit()
    row = await handed_in.row()
    assert attempt.submission_status == AssignmentUserSubmissionStatus.SUBMITTED
    assert row.task_submission["auto_check"]["status"] == "pending"

    async def finalize():
        return await assignments._apply_grade_and_finalize(
            assignment=assignment, course=course, user_id=regular_user.id,
            assignment_user_submission=attempt, db_session=db, dispatch_webhook=False, request=mock_request,
        )

    kept = await assignments._apply_grade_and_finalize(
        assignment=assignment, course=course, user_id=regular_user.id,
        assignment_user_submission=attempt, db_session=db, auto_graded=True, request=mock_request,
    )
    assert kept == {"finalized": False, "reason": "java_zip_unverifiable"}
    with pytest.raises(HTTPException) as error:
        await finalize()
    assert error.value.status_code == 409
    row.grade, row.manually_graded = 80, True
    db.add(row)
    await db.commit()
    assert (await finalize())["grade"] == 80


async def test_result_is_dropped_when_the_teacher_was_faster(judge, handed_in, db):
    await handed_in.save({"fileUUID": handed_in.name})

    async def teacher_scores(_bundle):
        row = await handed_in.row()
        row.grade, row.manually_graded = 30, True
        db.add(row)
        await db.commit()
        return run_result((0, "private-1000"), (0, "750円\n余り0円"))

    judge.run.side_effect = teacher_scores
    attempt = await handed_in.submit()
    row = await handed_in.row()
    assert (row.grade, "auto_check" in row.task_submission) == (30, False)
    assert attempt.submission_status == AssignmentUserSubmissionStatus.SUBMITTED


async def test_result_is_dropped_when_the_attempt_was_finalized(judge, handed_in, db, assignment, regular_user):
    await handed_in.save({"fileUUID": handed_in.name})

    async def teacher_finalizes(_bundle):
        attempt = (await db.execute(assignments.select(AssignmentUserSubmission).where(
            AssignmentUserSubmission.assignment_id == assignment.id,
            AssignmentUserSubmission.user_id == regular_user.id,
        ))).scalars().one()
        attempt.submission_status = AssignmentUserSubmissionStatus.GRADED
        db.add(attempt)
        await db.commit()
        return run_result((0, "private-1000"), (0, "750円\n余り0円"))

    judge.run.side_effect = teacher_finalizes
    await handed_in.submit()
    assert "auto_check" not in (await handed_in.row()).task_submission


async def test_an_unreadable_file_waits_and_a_missing_file_is_not_run(judge, handed_in):
    await handed_in.save({})
    attempt = await handed_in.submit()
    assert attempt.submission_status == AssignmentUserSubmissionStatus.SUBMITTED
    judge.run.assert_not_awaited()


async def test_a_storage_failure_waits_for_a_teacher(judge, handed_in):
    judge.read.side_effect = OSError("storage")
    await handed_in.save({"fileUUID": handed_in.name})
    await handed_in.submit()
    assert (await handed_in.row()).task_submission["auto_check"]["status"] == "pending"
    judge.run.assert_not_awaited()


async def test_ai_grading_refuses_a_java_zip_task(handed_in, assignment_task, regular_user, db):
    with pytest.raises(HTTPException) as error:
        await assignment_ai_grading._task_submissions(db, [assignment_task], regular_user.id)
    assert error.value.status_code == 400


async def test_the_second_write_path_ignores_a_client_result(handed_in, regular_user, db, mock_request):
    await handed_in.save({"fileUUID": handed_in.name})
    row = await handed_in.row()
    await assignments.update_assignment_task_submission(
        mock_request, row.assignment_task_submission_uuid,
        AssignmentTaskSubmissionCreate(**{
            **row.model_dump(), "task_submission": {"fileUUID": handed_in.name, "auto_check": {"grade": 100}},
        }), regular_user, db,
    )
    assert "auto_check" not in (await handed_in.row()).task_submission


@pytest.mark.parametrize("kind", [AssignmentTaskTypeEnum.FILE_SUBMISSION, AssignmentTaskTypeEnum.QUIZ])
async def test_create_validates_the_definition(kind, assignment, admin_user, db, mock_request, judge):
    task = AssignmentTaskCreate(
        title="t", description="", hint="", assignment_type=kind, contents=definition(), max_grade_value=100,
    )
    create = assignments.create_assignment_task(mock_request, assignment.assignment_uuid, task, admin_user, db)
    if kind == AssignmentTaskTypeEnum.QUIZ:
        with pytest.raises(HTTPException) as error:
            await create
        assert error.value.status_code == 422
    else:
        assert (await create).contents["version"]


async def test_java_zip_needs_a_file_task(handed_in, assignment_task, admin_user, db, mock_request):
    with pytest.raises(HTTPException) as error:
        await assignments.update_assignment_task(
            mock_request, assignment_task.assignment_task_uuid,
            AssignmentTaskUpdate(assignment_type=AssignmentTaskTypeEnum.QUIZ), admin_user, db,
        )
    assert error.value.status_code == 422


def test_course_package_keeps_the_definition_without_its_version():
    contents = java_zip.validate_definition(definition(
        support_files=[{"path": "AutoCheck.java", "content": DRIVER}], instructions="説明",
    ))
    task = {
        "assignment_task_uuid": "t", "title": "t", "description": "", "description_format": "markdown",
        "hint": "", "reference_file": None, "assignment_type": "FILE_SUBMISSION", "contents": contents,
        "max_grade_value": 100, "order": 0,
    }
    exported = package_export._task_definition(task, "task")
    assert exported["contents"] == {key: value for key, value in contents.items() if key != "version"}
    assert package_export._task_definition(exported, "task") == exported
    restored = java_zip.validate_definition(exported["contents"])
    assert {**restored, "version": contents["version"]} == contents
    with pytest.raises(PackageError, match="unsupported_task"):
        package_export._task_definition({**task, "contents": {"format": "other"}}, "task")


async def test_course_package_is_checked_and_restored_with_the_definition(db, org, teaching_course):
    package = await _package(db, org, teaching_course[0])

    def java_task(course):
        return course["chapters"][0]["activities"][2]["assignment"]["tasks"][0]

    def check(contents):
        course = deepcopy(package.course)
        java_task(course).update(assignment_type="FILE_SUBMISSION", contents=contents)
        raw = build_package(course, package.assets, org_uuid=org.org_uuid, **EXPORT_OPTIONS)
        return check_package(raw, expected_sha256=digest(raw), org_uuid=org.org_uuid).course

    valid = java_zip.validate_definition(definition())
    del valid["version"]
    course = check(valid)
    with pytest.raises(PackageError, match="invalid_definition"):
        check({**valid, "main_class": "1"})

    package_verify._without_schedule(course)
    task = java_task(course)
    assert task["contents"] == valid
    package_restore._task_contents(task, {})
    assert task["contents"].pop("version") and task["contents"] == valid
    with pytest.raises(PackageError, match="invalid_definition"):
        package_restore._task_contents({**task, "assignment_type": "QUIZ"}, {})
