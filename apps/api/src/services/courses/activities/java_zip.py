"""Automatic checks for Java programs handed in as a ZIP file.

The definition lives in a FILE_SUBMISSION task. LearnHouse reads the learner's
ZIP, adds the teacher's private check files and sends one bundle to the
dedicated Judge0. The expected output never leaves LearnHouse.
"""

import asyncio
import base64
import io
import logging
import re
import zipfile
from uuid import uuid4

from fastapi import HTTPException

from src.services.courses.activities import code_blanks_judge0

logger = logging.getLogger(__name__)

FORMAT = "java_zip"
RESULT = "auto_check"  # Written by the server only, inside the task submission.
FILE_FIELDS = ("instructions", "allowed_file_types", "max_file_size")
DEFINITION_FIELDS = (
    "format", "source_root", "required_files", "main_class", "data_files",
    "support_files", "grading_mode", "test_cases",
)
MAX_TEXT = 128 * 1024
MAX_ZIP = 5 * 1024 * 1024
MAX_ENTRIES = 1000
MAX_FILES = 100
MAX_SOURCE = 512 * 1024
# Base64 twice and the JSON around it must fit the relay's 512 KiB body.
MAX_BUNDLE = 280 * 1024

_PART = r"[A-Za-z0-9_$][A-Za-z0-9_$.-]*"
_PATH = re.compile(rf"{_PART}(?:/{_PART})*")
_CLASS = re.compile(r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*", re.ASCII)
_IGNORED = {"__MACOSX", "build", "out", "bin", "target"}
_DIAGNOSTIC = re.compile(r"^src/main/(\S+\.java):(\d+): ")


class Rejected(Exception):
    """The learner's file cannot be checked. The code is shown to the learner."""

    def __init__(self, reason, files=()):
        super().__init__(reason)
        self.reason, self.files = reason, list(files)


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


def _entries(raw):
    """Plain files of the ZIP by path. Nothing is written to disk."""
    if len(raw) > MAX_ZIP:
        raise Rejected("too_large")
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except (zipfile.BadZipFile, ValueError, NotImplementedError):
        raise Rejected("not_a_zip") from None
    if len(archive.infolist()) > MAX_ENTRIES:
        raise Rejected("too_large")
    files = {}
    for info in archive.infolist():
        # Windows Explorer writes backslashes in some versions.
        name = info.filename.replace("\\", "/").removeprefix("./")
        kind = info.external_attr >> 16 & 0o170000
        if info.is_dir() or name.endswith("/") or kind not in (0, 0o100000):
            continue
        parts = name.split("/")
        if "" in parts or ".." in parts or _IGNORED & set(parts[:-1]) or any(p.startswith(".") for p in parts):
            continue
        files[name] = info
    return archive, files


def _base_folder(files, required):
    """The folder that holds every required file: the top or a wrapping folder."""
    first = required[0]
    folders = sorted(
        {name[: -len(first)] for name in files if name == first or name.endswith("/" + first)},
        key=lambda folder: (folder.count("/"), folder),
    )
    for folder in folders:
        if all(folder + path in files for path in required):
            return folder
    best = min(
        folders or [""], key=lambda folder: sum(folder + path not in files for path in required)
    )
    if not folders:
        # Report against the wrapping folder, when there is one.
        tops = {name.partition("/")[0] + "/" for name in files}
        if len(tops) == 1 and not files.keys() & {next(iter(tops)).rstrip("/")}:
            best = next(iter(tops))
    raise Rejected("missing_files", [path for path in required if best + path not in files])


def build_bundle(raw, contents):
    archive, files = _entries(raw)
    base = _base_folder(files, contents["required_files"])
    root = base + (contents["source_root"] + "/" if contents["source_root"] else "")
    wanted = {}
    for name in files:
        path = name[len(root):]
        # The learner's tests need JUnit, which the runner does not have.
        if (name.startswith(root) and path.endswith(".java") and _PATH.fullmatch(path)
                and "test" not in path.split("/")[:-1]):
            wanted["main/" + path] = name
    for path in contents["data_files"]:
        if base + path in files:
            wanted["data/" + path] = base + path
    if len(wanted) > MAX_FILES:
        raise Rejected("too_large")

    bundle, total = {}, 0
    for target, name in wanted.items():
        try:
            with archive.open(files[name]) as stream:
                data = stream.read(MAX_TEXT + 1)
        except (zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError, OSError, ValueError):
            raise Rejected("not_a_zip") from None
        except Exception as exc:  # zlib.error, lzma.LZMAError: damaged data
            logger.info("Unreadable ZIP member (%s)", type(exc).__name__)
            raise Rejected("not_a_zip") from None
        total += len(data)
        if len(data) > MAX_TEXT or total > MAX_SOURCE:
            raise Rejected("too_large")
        # Some Windows editors start a file with a byte order mark; javac rejects it.
        bundle[target] = data.removeprefix(b"\xef\xbb\xbf") if target.endswith(".java") else data
    for item in contents["support_files"]:
        folder = "main/" if item["path"].endswith(".java") else "data/"
        bundle[folder + item["path"]] = item["content"].encode()
    bundle["main-class"] = contents["main_class"].encode()
    for number, test in enumerate(contents["test_cases"]):
        bundle[f"cases/{number}"] = test["stdin"].encode()

    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as result:
        for name, data in bundle.items():
            result.writestr(name, data)
    if output.tell() > MAX_BUNDLE:
        raise Rejected("too_large")
    return base64.b64encode(output.getvalue()).decode("ascii")


def _diagnostics(text, contents):
    """Compiler messages about the learner's own files.

    A message about a check file would quote its source line. It means that a
    class, method or argument has another name than the exercise asks for.
    """
    private = {item["path"] for item in contents["support_files"]}
    kept, mine, hidden = [], False, False
    for line in text.splitlines():
        match = _DIAGNOSTIC.match(line)
        if match:
            mine = match[1] not in private
            hidden = hidden or not mine
            line = line.removeprefix("src/main/")
        if mine:
            kept.append(line)
    return "\n".join(kept)[:4000], hidden


def _same_text(actual, expected):
    def lines(value):
        return [line.rstrip() for line in value.splitlines()]

    actual, expected = lines(actual), lines(expected)
    for value in (actual, expected):
        while value and not value[-1]:
            value.pop()
    return actual == expected


def _decode(word):
    return "" if word == "-" else base64.b64decode(word, validate=True).decode("utf-8", "replace")


def read_result(result, contents, max_grade):
    """Turn the runner's framed lines into a score. ValueError means: not checked."""
    status = result["status"]["id"]
    frames = [line.split(" ") for line in (result.get("stdout") or "").splitlines()]
    # 3: finished, 5: the whole run reached its limit with some checks left.
    if status not in (3, 5) or not frames or len(frames[0]) != 3 or frames[0][0] != "compile":
        raise ValueError("No usable verdict")
    tests = contents["test_cases"]
    if frames[0][1] == "1":
        text, hidden = _diagnostics(_decode(frames[0][2]), contents)
        if not text and not hidden:
            raise ValueError("Unexplained compiler failure")
        return {
            "status": "graded", "grade": 0, "reason": "compile_error" if text else "check_mismatch",
            "diagnostics": text, "cases": [],
        }
    if frames[0][1] != "0":
        raise ValueError("Compiler unavailable")

    outcomes = ["timeout"] * len(tests)
    for frame in frames[1:]:
        if len(frame) != 5 or frame[0] != "case" or not 0 <= int(frame[1]) < len(tests):
            raise ValueError("Invalid frame")
        number, code = int(frame[1]), int(frame[2])
        if code == 124:
            outcome = "timeout"
        elif code != 0:
            outcome = "error"
        else:
            same = _same_text(_decode(frame[3]), tests[number]["expectedStdout"])
            outcome = "passed" if same else "different"
        outcomes[number] = outcome
    if status == 3 and len(frames) != len(tests) + 1:
        raise ValueError("Missing frame")

    mode = contents["grading_mode"]
    weights = [test["weight"] if mode == "custom_weights" else 1 for test in tests]
    passed = sum(weight for weight, outcome in zip(weights, outcomes) if outcome == "passed")
    if mode == "binary" and passed != sum(weights):
        passed = 0
    return {
        "status": "graded", "grade": round(passed / sum(weights) * max_grade),
        "cases": [
            {"id": test["id"], "label": test["label"], "outcome": outcome}
            for test, outcome in zip(tests, outcomes)
        ],
    }


async def check(raw, contents, max_grade):
    """Check one ZIP file. Never raises: a failure on our side stays pending."""
    base = {"version": contents["version"]}
    if raw is None:
        return {**base, "status": "pending"}
    try:
        bundle = await asyncio.to_thread(build_bundle, raw, contents)
    except Rejected as exc:
        return {
            **base, "status": "graded", "grade": 0, "reason": exc.reason,
            "files": exc.files, "cases": [],
        }
    except Exception as exc:
        logger.warning("Java ZIP could not be prepared (%s)", type(exc).__name__)
        return {**base, "status": "pending"}
    try:
        result = await code_blanks_judge0.run_java(bundle)
        return {**base, **read_result(result, contents, max_grade)}
    except Exception as exc:
        # The message may contain private grading data. Log the type only.
        logger.warning("Java ZIP check unavailable (%s)", type(exc).__name__)
        return {**base, "status": "pending"}

