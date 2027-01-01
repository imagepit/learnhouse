"""JavaのZIP課題の定義、公開範囲、保存済みの採点結果を扱う。"""

import re
from uuid import uuid4

from fastapi import HTTPException

FORMAT = "java_zip"
RESULT = "auto_check"  # Written by the server only, inside the task submission.
FILE_FIELDS = ("instructions", "allowed_file_types", "max_file_size")
DEFINITION_FIELDS = (
    "format", "source_root", "required_files", "main_class", "data_files",
    "support_files", "grading_mode", "test_cases",
)

_PART = r"[A-Za-z0-9_$][A-Za-z0-9_$.-]*"
_PATH = re.compile(rf"{_PART}(?:/{_PART})*")
_CLASS = re.compile(r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*", re.ASCII)


def is_java_zip(value):
    return isinstance(value, dict) and value.get("format") == FORMAT


def _text(value, limit, message):
    if not isinstance(value, str) or len(value) > limit:
        raise HTTPException(422, message)
    return value


def _paths(value, limit, message):
    if (not isinstance(value, list) or len(value) > limit or len(set(map(str, value))) != len(value)
            or any(not isinstance(p, str) or len(p) > 200 or not _PATH.fullmatch(p) for p in value)):
        raise HTTPException(422, message)
    return value


def validate_definition(contents, previous=None):
    """Keep only supported fields. A change in scoring gets a new version."""
    root = contents.get("source_root", "")
    if root != "":
        _paths([root], 1, "Enter a relative source folder.")
    required = _paths(contents.get("required_files"), 30, "List 1 to 30 required files.")
    if not any(path.endswith(".java") for path in required):
        raise HTTPException(422, "Require at least one Java source file.")
    main_class = contents.get("main_class")
    if not isinstance(main_class, str) or len(main_class) > 200 or not _CLASS.fullmatch(main_class):
        raise HTTPException(422, "Enter the class that starts the program.")

    support = contents.get("support_files", [])
    if not isinstance(support, list) or any(not isinstance(item, dict) for item in support):
        raise HTTPException(422, "Invalid check files.")
    _paths([item.get("path") for item in support], 10, "Use up to 10 check files with unique paths.")
    support = [
        {"path": item["path"], "content": _text(item.get("content"), 20_000, "Check files are limited to 20000 characters.")}
        for item in support
    ]

    cases = contents.get("test_cases")
    if not isinstance(cases, list) or not 1 <= len(cases) <= 8:
        raise HTTPException(422, "Add 1 to 8 checks.")
    tests = []
    for case in cases:
        if not isinstance(case, dict):
            raise HTTPException(422, "Invalid check.")
        weight, case_id = case.get("weight", 1), case.get("id")
        if (not isinstance(case_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", case_id)
                or case_id in [test["id"] for test in tests]
                or type(weight) is not int or not 1 <= weight <= 100):
            raise HTTPException(422, "Check IDs must be unique and weights must be 1 to 100.")
        label = _text(case.get("label"), 200, "Name each check in up to 200 characters.")
        if not label.strip():
            raise HTTPException(422, "Name each check.")
        texts = {
            key: _text(case.get(key, ""), 8000, "Check texts are limited to 8000 characters.")
            for key in ("stdin", "expectedStdout")
        }
        tests.append({"id": case_id, "label": label, **texts, "weight": weight})

    mode = contents.get("grading_mode") or "equal_weight"
    if mode not in ("binary", "equal_weight", "custom_weights"):
        raise HTTPException(422, "Invalid grading mode.")
    definition = {
        **{key: contents[key] for key in FILE_FIELDS if key in contents},
        "format": FORMAT,
        "source_root": root,
        "required_files": required,
        "main_class": main_class,
        "data_files": _paths(contents.get("data_files", []), 10, "Use up to 10 data files."),
        "support_files": support,
        "grading_mode": mode,
        "test_cases": tests,
    }
    unchanged = is_java_zip(previous) and all(
        previous.get(key) == definition[key] for key in DEFINITION_FIELDS
    )
    return {**definition, "version": previous["version"] if unchanged else uuid4().hex}


def public_definition(contents):
    """What a learner may know before and after handing in."""
    return {
        **{key: contents[key] for key in FILE_FIELDS if key in contents},
        "format": FORMAT,
        "required_files": contents["required_files"],
        "test_cases": [{"id": test["id"], "label": test["label"]} for test in contents["test_cases"]],
    }


def keep_server_result(payload, stored):
    """Ignore a result sent by a client. Only the grader writes it."""
    if not isinstance(payload, dict):
        return payload
    payload = {key: value for key, value in payload.items() if key != RESULT}
    if isinstance(stored, dict) and RESULT in stored and stored.get("fileUUID") == payload.get("fileUUID"):
        payload[RESULT] = stored[RESULT]
    return payload


def awaits_teacher(payload):
    result = payload.get(RESULT) if isinstance(payload, dict) else None
    return isinstance(result, dict) and result.get("status") == "pending"
