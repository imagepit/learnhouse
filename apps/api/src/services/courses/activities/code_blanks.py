"""Validation and safe snapshots for code fill-in-the-blank tasks."""

import hashlib
import json
import re
from secrets import token_hex

from fastapi import HTTPException

FORMAT = "code_blanks"
BLANK_ID = r"[A-Za-z][A-Za-z0-9_]{0,31}"
MARKER = re.compile(r"\{\{(" + BLANK_ID + r")\}\}")
MAX_ANSWER = 256


def is_code_blanks(value):
    return isinstance(value, dict) and value.get("format") == FORMAT


def validate_definition(contents, max_grade, previous=None):
    """Store only supported fields and derive an opaque version on the server."""
    template = contents.get("template")
    if not isinstance(template, str) or not template or len(template) > 12_000:
        raise HTTPException(422, "Enter a code template of up to 12000 characters.")
    ids = MARKER.findall(template)
    if not 1 <= len(ids) <= 24 or len(ids) != len(set(ids)):
        raise HTTPException(422, "Use 1 to 24 unique {{blank_id}} markers.")

    blanks = contents.get("blanks")
    if not isinstance(blanks, list) or len(blanks) != len(ids):
        raise HTTPException(422, "Define each template blank exactly once.")
    rules = {}
    for blank in blanks:
        if not isinstance(blank, dict) or not isinstance(blank.get("id"), str):
            raise HTTPException(422, "Invalid blank definition.")
        blank_id = blank["id"]
        mode, answer = blank.get("mode"), blank.get("answer", "")
        if (blank_id not in ids or blank_id in rules or mode not in ("exact", "behavior")
                or not _valid_answer(answer) or (mode == "exact" and not answer.strip())):
            raise HTTPException(422, "Use a valid blank ID, scoring mode, and reference answer.")
        rules[blank_id] = {"id": blank_id, "mode": mode, "answer": answer}

    language_id = contents.get("language_id")
    if type(language_id) is not int or not 1 <= language_id <= 2**31 - 1:
        raise HTTPException(422, "Enter a valid Judge0 language ID.")
    grading_mode = contents.get("grading_mode") or "binary"
    if grading_mode not in ("binary", "equal_weight", "custom_weights"):
        raise HTTPException(422, "Invalid code grading mode.")
    test_cases = contents.get("test_cases")
    if not isinstance(test_cases, list) or not 1 <= len(test_cases) <= 12:
        raise HTTPException(422, "Add 1 to 12 grading tests.")
    tests = []
    test_ids = set()
    for test in test_cases:
        if not isinstance(test, dict):
            raise HTTPException(422, "Invalid grading test.")
        test_id = test.get("id")
        weight = test.get("weight", 1)
        if (not isinstance(test_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", test_id)
                or test_id in test_ids or type(weight) is not int or not 1 <= weight <= 100):
            raise HTTPException(422, "Test IDs must be unique and weights must be 1 to 100.")
        fields = {key: test.get(key, "") for key in ("label", "stdin", "expectedStdout")}
        if any(not isinstance(value, str) or len(value) > 4096 for value in fields.values()):
            raise HTTPException(422, "Test fields must be text of at most 4096 characters.")
        tests.append({"id": test_id, **fields, "hidden": test.get("hidden") is True, "weight": weight})
        test_ids.add(test_id)
    definition = {
        "format": FORMAT,
        "template": template,
        "blanks": [rules[blank_id] for blank_id in ids],
        "language_id": language_id,
        "grading_mode": grading_mode,
        "test_cases": tests,
    }
    scoring = {**definition, "max_grade": int(max_grade or 0)}
    scoring["test_cases"] = [
        {key: value for key, value in test.items() if key != "label"} for test in tests
    ]
    # Never expose the salt. Otherwise a public hash would let learners guess
    # short reference answers offline.
    salt = (previous or {}).get("version_salt") or token_hex(32)
    version = hashlib.sha256((salt + json.dumps(scoring, sort_keys=True)).encode()).hexdigest()
    return {
        **definition,
        "version": version,
        "version_salt": salt,
        "allow_student_run": contents.get("allow_student_run", True) is True,
        "run_on_student_pc": contents.get("run_on_student_pc") is True,
    }


def public_definition(contents):
    return {
        "format": FORMAT,
        "version": contents["version"],
        "language_id": contents["language_id"],
        "template": contents["template"],
        "blanks": [{"id": blank["id"]} for blank in contents["blanks"]],
        "test_cases": [test for test in contents["test_cases"] if not test["hidden"]],
        "allow_student_run": contents["allow_student_run"],
        "run_on_student_pc": contents["run_on_student_pc"],
    }


def _valid_answer(answer):
    return (
        isinstance(answer, str)
        and len(answer) <= MAX_ANSWER
        and not any(char in answer for char in "\r\n\x00\u2028\u2029")
    )


def validate_submission(contents, payload, max_grade, *, final=False):
    if not is_code_blanks(payload) or payload.get("version") != contents["version"]:
        raise HTTPException(409, "Reload the task and review your answers for the current version.")
    answers = payload.get("answers")
    ids = [blank["id"] for blank in contents["blanks"]]
    if not isinstance(answers, list) or len(answers) > len(ids):
        raise HTTPException(422, "Invalid code blank answers.")
    by_id = {}
    for entry in answers:
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
            raise HTTPException(422, "Invalid code blank answer.")
        blank_id, value = entry["id"], entry.get("value")
        if blank_id not in ids or blank_id in by_id or not _valid_answer(value):
            raise HTTPException(422, "Unknown, duplicate, or invalid code blank answer.")
        by_id[blank_id] = value
    if final and len(by_id) != len(ids):
        raise HTTPException(422, "Send an answer for every blank, using an empty string for unanswered blanks.")
    return {
        "format": FORMAT,
        "version": contents["version"],
        "answers": [{"id": blank_id, "value": by_id[blank_id]} for blank_id in ids if blank_id in by_id],
        "snapshot": {
            "template": contents["template"],
            "language_id": contents["language_id"],
            "max_grade": int(max_grade or 0),
        },
    }


def restore_source(template, answers):
    values = {entry["id"]: entry["value"] for entry in answers}
    return MARKER.sub(lambda marker: values.get(marker[1], ""), template)
