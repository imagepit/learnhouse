"""採点サービスとの通信。契約の照合にはサービス側の OpenAPI を指定する。"""

import base64
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import httpcore
import httpx
import pytest
from httpcore._backends.auto import AutoBackend
from jsonschema import Draft202012Validator

from src.services.courses.activities import code_blanks, exercise_grading as grading, java_zip

URL = "http://grading.invalid"
ARCHIVE = base64.b64decode(
    "UEsDBBQAAAAAAAAAIQDXTwZKRAAAAEQAAAAJAAAATWFpbi5qYXZhY2xhc3MgTWFpbntwdWJsaWMgc3RhdGljIHZvaWQg"
    "bWFpbihTdHJpbmdbXWEpe1N5c3RlbS5vdXQucHJpbnQoMSk7fX1QSwECFAMUAAAAAAAAACEA108GSkQAAABEAAAACQAA"
    "AAAAAAAAAAAAgAEAAAAATWFpbi5qYXZhUEsFBgAAAAABAAEANwAAAGsAAAAAAA=="
)
JAVA = java_zip.validate_definition({
    "instructions": "private", "required_files": ["Main.java"], "main_class": "Main",
    "test_cases": [{"id": "t", "label": "出力", "expectedStdout": "1"}],
})
BLANKS = code_blanks.validate_definition({
    "template": "console.log({{x}})", "language_id": 74, "blanks": [{"id": "x", "mode": "behavior"}],
    "test_cases": [{"id": "t", "expectedStdout": "1"}],
}, 10)
GRADE = {"status": "graded", "grade": 10}
JAVA_GRADE = {**GRADE, "cases": [{"id": "t", "label": "出力", "outcome": "passed"}]}
INVALID_ZIP = {"status": "graded", "grade": 0, "reason": "not_a_zip", "cases": [], "files": []}
PENDING = {"status": "pending", "version": JAVA["version"]}


async def blanks(value="1"):
    return await grading.grade_code_blanks(BLANKS, [{"id": "x", "value": value}], 10, 1, 2)


@pytest.fixture
def keys(tmp_path, monkeypatch):
    path = tmp_path / "api-keys"
    path.write_text("synthetic\nold\n")
    monkeypatch.setattr(grading, "KEYS", path)
    monkeypatch.setenv("LEARNHOUSE_EXERCISE_GRADING_URL", URL + "/")
    return path


@pytest.fixture
def service(keys, monkeypatch):
    reply = Mock(return_value=GRADE)

    async def send(request):
        data = reply(request)
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps(data).encode()))

    transport = Mock(side_effect=lambda **kwargs: httpx.MockTransport(send))
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", transport)
    reply.transport_factory = transport
    return reply


async def test_only_grading_fields_are_sent(service, keys):
    assert await blanks() == 10
    request = service.call_args.args[0]
    assert request.method == "POST"
    assert request.url == URL + "/v1/code-blanks/gradings"
    assert request.headers["Authorization"] == "Bearer synthetic"
    assert request.headers["Content-Type"] == "application/json"
    assert request.extensions["timeout"] == httpx.Timeout(50, connect=3).as_dict()
    service.transport_factory.assert_called_once_with(trust_env=False, retries=2)
    assert json.loads(request.content) == {
        "definition": {name: BLANKS[name] for name in (
            "template", "blanks", "language_id", "grading_mode", "test_cases",
        )},
        "answers": [{"id": "x", "value": "1"}], "scope": {"org_id": 1, "course_id": 2}, "max_grade": 10,
    }

    keys.write_text("new\nsynthetic\n")
    service.return_value = JAVA_GRADE
    assert await grading.grade_java_zip(ARCHIVE, JAVA, 10) == {**JAVA_GRADE, "version": JAVA["version"]}
    request = service.call_args.args[0]
    assert request.method == "POST"
    assert request.url == URL + "/v1/java-zip/gradings"
    assert request.headers["Authorization"] == "Bearer new"
    assert request.extensions["timeout"] == httpx.Timeout(80, connect=3).as_dict()
    assert json.loads(request.content) == {
        "definition": {name: JAVA[name] for name in (
            "source_root", "required_files", "main_class", "data_files", "support_files",
            "grading_mode", "test_cases",
        )},
        "max_grade": 10, "archive_base64": base64.b64encode(ARCHIVE).decode(),
    }


@pytest.mark.skipif(not os.getenv("EXERCISE_GRADING_OPENAPI"), reason="採点サービスの OpenAPI が未指定")
async def test_grading_contract(service):
    spec = json.loads(Path(os.environ["EXERCISE_GRADING_OPENAPI"]).read_text())
    assert spec["components"]["securitySchemes"]["HTTPBearer"]["scheme"] == "bearer"
    for result in (GRADE, {**GRADE, "grade": 0}, JAVA_GRADE, INVALID_ZIP):
        service.return_value = result
        if "cases" in result:
            assert await grading.grade_java_zip(ARCHIVE if result["grade"] else b"A", JAVA, 10) == {
                "version": JAVA["version"], **result,
            }
        else:
            assert await blanks("1" if result["grade"] else "") == result["grade"]
        request = service.call_args.args[0]
        operation = spec["paths"][request.url.path]["post"]
        assert operation["security"] == [{"HTTPBearer": []}]
        for section, sample in [
            (operation["requestBody"], json.loads(request.content)),
            (operation["responses"]["200"], result),
            (operation["responses"]["200"], {"status": "pending"}),
        ]:
            schema = section["content"]["application/json"]["schema"]
            Draft202012Validator({"components": spec["components"], **schema}).validate(sample)


async def test_unconfigured_grading_never_sends(service, keys, monkeypatch):
    monkeypatch.delenv("LEARNHOUSE_EXERCISE_GRADING_URL")
    assert await blanks() is None
    monkeypatch.setenv("LEARNHOUSE_EXERCISE_GRADING_URL", URL)
    keys.unlink()
    assert await grading.grade_java_zip(ARCHIVE, JAVA, 10) == PENDING
    keys.write_text("\nold")
    assert await blanks() is None
    service.assert_not_called()


async def test_size_limit_and_unreadable_zip(service):
    assert await grading.grade_java_zip(None, JAVA, 10) == PENDING
    assert await grading.grade_java_zip(b"a" * (grading.MAX_ZIP + 1), JAVA, 10) == {
        **INVALID_ZIP, "reason": "too_large", "version": JAVA["version"],
    }
    service.assert_not_called()
    service.return_value = INVALID_ZIP
    assert await grading.grade_java_zip(b"a" * grading.MAX_ZIP, JAVA, 10) == {
        **INVALID_ZIP, "version": JAVA["version"],
    }
    assert len(base64.b64decode(json.loads(service.call_args.args[0].content)["archive_base64"])) == 5 * 1024**2


@pytest.mark.parametrize("result", [
    None, [], {"status": "pending"}, {"status": "pending", "grade": 0}, {"status": "graded"},
    *[{**GRADE, "grade": grade} for grade in [False, 10.0, "10", -1, 11]],
    {**GRADE, "version": "other"}, {**GRADE, "cases": []},
])
async def test_untrusted_grade_is_pending(service, result):
    service.return_value = result
    assert await blanks() is None
    assert await grading.grade_java_zip(ARCHIVE, JAVA, 10) == PENDING


@pytest.mark.parametrize("result", [
    GRADE, {**JAVA_GRADE, "version": "other"}, {**JAVA_GRADE, "cases": [None]},
    {**JAVA_GRADE, "cases": [{"id": "t", "label": "出力", "outcome": "unknown"}]},
    {**INVALID_ZIP, "files": ["private"]}, {**INVALID_ZIP, "reason": "other"},
    {**INVALID_ZIP, "grade": 1}, {**INVALID_ZIP, "diagnostics": "private"},
])
async def test_inconsistent_java_results_are_pending(service, result):
    service.return_value = result
    assert await grading.grade_java_zip(ARCHIVE, JAVA, 10) == PENDING


@pytest.mark.parametrize("reason,extra", [
    ("compile_error", {"diagnostics": "Main.java:2: error"}), ("check_mismatch", {"diagnostics": ""}),
    ("missing_files", {"files": ["Main.java"]}), ("too_large", {"files": []}),
])
async def test_java_result_preserves_feedback(service, reason, extra):
    result = {"status": "graded", "grade": 0, "reason": reason, "cases": [], **extra}
    service.return_value = result
    assert await grading.grade_java_zip(ARCHIVE, JAVA, 10) == {**result, "version": JAVA["version"]}


@pytest.mark.parametrize("status,body", [
    (307, b""), (401, b""), (413, b""), (422, b""), (503, b""), (200, b"{"),
    (200, json.dumps(GRADE).encode() + b" " * grading.MAX_RESPONSE),
])
async def test_failed_post_is_not_retried_or_redirected(keys, monkeypatch, status, body):
    send = AsyncMock(return_value=httpx.Response(
        status, headers={"Location": "http://outside.invalid"}, stream=httpx.ByteStream(body),
    ))
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    assert await blanks() is None
    send.assert_awaited_once()
    assert send.return_value.is_closed


async def test_connection_failures_are_retried_twice(keys, monkeypatch):
    connect = AsyncMock(side_effect=[httpcore.ConnectTimeout(), httpcore.ConnectError(), httpcore.ConnectError()])
    monkeypatch.setattr(AutoBackend, "connect_tcp", connect)
    assert await blanks() is None
    assert connect.await_count == 3
    assert all(call.kwargs["timeout"] == 3 for call in connect.await_args_list)


@pytest.mark.parametrize("error", [httpx.ReadTimeout, httpx.WriteTimeout, httpx.RemoteProtocolError])
async def test_only_the_exception_type_is_logged(service, caplog, error):
    service.side_effect = error("synthetic private " + URL)
    assert await blanks() is None
    service.assert_called_once()
    assert caplog.messages == [error.__name__]
