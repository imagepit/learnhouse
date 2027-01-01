"""採点サービスに渡す項目を限定し、確定できない結果は採点待ちにする。"""

import asyncio
import base64
import json
import logging
import os
from pathlib import Path

import httpx

logger = logging.getLogger(__name__)
KEYS = Path("/run/secrets/exercise-grading-client/api-keys")
MAX_ZIP = 5 * 1024 * 1024
MAX_RESPONSE = 64 * 1024


async def _post(kind, payload, seconds):
    url = os.getenv("LEARNHOUSE_EXERCISE_GRADING_URL", "").strip().rstrip("/")
    if not url:
        return None
    try:
        with KEYS.open(encoding="ascii") as keys:
            key = keys.readline().strip()
        if not key:
            return None

        # 単一の要求だけを送り、転送先を追わず、URLをアクセスログに残さない。
        # HTTPXの再試行は接続失敗・接続タイムアウトだけが対象。
        request = httpx.Request(
            "POST", f"{url}/v1/{kind}/gradings",
            headers={"Authorization": f"Bearer {key}", "Accept-Encoding": "identity"},
            json=payload,
            extensions={"timeout": httpx.Timeout(seconds, connect=3).as_dict()},
        )
        async with asyncio.timeout(seconds), httpx.AsyncHTTPTransport(trust_env=False, retries=2) as transport:
            response = await transport.handle_async_request(request)
            try:
                if response.status_code != 200:
                    return None
                body = bytearray()
                async for chunk in response.aiter_raw():
                    if len(body) + len(chunk) > MAX_RESPONSE:
                        return None
                    body.extend(chunk)
            finally:
                await response.aclose()
        result = json.loads(body)
        if (isinstance(result, dict) and result.get("status") == "graded"
                and type(result.get("grade")) is int and 0 <= result["grade"] <= payload["max_grade"]):
            return result
    except Exception as exc:
        logger.warning("%s", type(exc).__name__)
    return None


async def grade_code_blanks(contents, answers, max_grade, org_id, course_id):
    fields = ("template", "blanks", "language_id", "grading_mode", "test_cases")
    result = await _post("code-blanks", {
        "definition": {name: contents[name] for name in fields},
        "answers": answers,
        "max_grade": max_grade,
        "scope": {"org_id": org_id, "course_id": course_id},
    }, 50)
    if result and result.keys() == {"status", "grade"}:
        return result["grade"]
    return None


def _valid_java_result(result, contents):
    common = {"status", "grade", "cases"}
    if result.keys() == common:
        cases = result["cases"]
        tests = contents["test_cases"]
        return isinstance(cases, list) and len(cases) == len(tests) and all(
            isinstance(case, dict) and case.keys() == {"id", "label", "outcome"}
            and case["id"] == test["id"] and case["label"] == test["label"]
            and case["outcome"] in ("passed", "different", "error", "timeout")
            for case, test in zip(cases, tests)
        )
    if result["grade"] != 0 or result.get("cases") != []:
        return False
    if result.get("reason") in ("not_a_zip", "too_large", "missing_files"):
        return (result.keys() == common | {"reason", "files"} and isinstance(result["files"], list)
                and all(name in contents["required_files"] for name in result["files"]))
    return (result.get("reason") in ("compile_error", "check_mismatch")
            and result.keys() == common | {"reason", "diagnostics"}
            and isinstance(result["diagnostics"], str))


async def grade_java_zip(raw, contents, max_grade):
    version = contents["version"]
    pending = {"version": version, "status": "pending"}
    if raw is None:
        return pending
    if len(raw) > MAX_ZIP:
        return {"version": version, "status": "graded", "grade": 0, "reason": "too_large",
                "files": [], "cases": []}

    fields = ("source_root", "required_files", "main_class", "data_files",
              "support_files", "grading_mode", "test_cases")
    result = await _post("java-zip", {
        "definition": {name: contents[name] for name in fields},
        "max_grade": max_grade,
        "archive_base64": base64.b64encode(raw).decode("ascii"),
    }, 80)
    if result and _valid_java_result(result, contents):
        return {"version": version, **result}
    return pending
