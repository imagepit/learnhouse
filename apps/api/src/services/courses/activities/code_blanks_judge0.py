"""Private Judge0 relay connection for official TypeScript and Java grading."""

import asyncio
import base64
import hashlib
import hmac
import json
import re
import ssl
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import SplitResult, urlsplit

import h11

_CONFIG_ROOT = Path("/run/secrets/learnhouse-code-blanks")
_ORIGIN = re.compile(r"https://(?:[a-zA-Z0-9.-]+|\[[a-fA-F0-9:.]+\])(?::[0-9]+)?/?")
_SUBMISSION_TOKEN = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_LANGUAGE_ID = 74
_JAVA_ID = 62
_LANGUAGE_TIMEOUT = 5
_SUBMISSION_TIMEOUT = 30
_JAVA_TIMEOUT = 60  # One run compiles and starts every check; the queue adds to it.
_POLL_INTERVAL = 0.8
_MAX_POLL_INTERVAL = 1.8
# Each poll opens a fresh mTLS connection. Share a small request budget
# across students in the API process, never holding it while waiting to poll.
_RELAY_SLOTS = asyncio.Semaphore(8)
_MAX_SUBMISSION_SIZE = 512 * 1024  # Relay request body limit
_MAX_RESPONSE_SIZE = 8 * 1024 * 1024


@dataclass(frozen=True, repr=False)
class _RelayConfig:
    origin: SplitResult
    server_fingerprint: bytes
    tls: ssl.SSLContext


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate JSON field")
    return fields


def _secret_file(generation: Path, filename: str) -> Path:
    path = generation / filename
    if path.is_symlink() or not path.is_file():
        raise ValueError("Missing or invalid grading secret file")
    return path


def _course_key(org_id: int, course_id: int) -> tuple[int, int]:
    if any(type(value) is not int or value <= 0 for value in (org_id, course_id)):
        raise ValueError("Invalid grading course")
    return org_id, course_id


def load_config(org_id: int, course_id: int) -> _RelayConfig:
    """Load the dedicated grading secret for one of its allowed courses."""
    return _load(_course_key(org_id, course_id))


def _load(requested_course: tuple[int, int] | None) -> _RelayConfig:
    """Load one generation of the secret. None skips the list of courses."""
    try:
        root = _CONFIG_ROOT.resolve(strict=True)
        # Resolve the K8s generation once even if the Secret rotates mid-grade.
        generation = (root / (root / "..data").readlink()).resolve(strict=True)
        if generation.parent != root:
            raise ValueError("Invalid grading secret generation")
        settings = json.loads(
            _secret_file(generation, "settings.json").read_text(encoding="utf-8"),
            object_pairs_hook=_unique_fields,
        )
        if not isinstance(settings, dict) or settings.get("enabled") is not True:
            raise ValueError("Grading is disabled")
        allowed_courses = settings["allowed_courses"]
        if not isinstance(allowed_courses, list):
            raise ValueError("Invalid allowed courses")
        allowed = set()
        for course in allowed_courses:
            if not isinstance(course, dict) or course.keys() != {"org_id", "course_id"}:
                raise ValueError("Invalid allowed course")
            allowed.add(_course_key(course["org_id"], course["course_id"]))
        if requested_course is not None and requested_course not in allowed:
            raise ValueError("Grading course is not allowed")

        url = settings["server_url"]
        pin = settings["server_sha256"]
        if not isinstance(url, str) or not _ORIGIN.fullmatch(url):
            raise ValueError("Invalid grading relay origin")
        origin = urlsplit(url)
        if origin.port == 0:
            raise ValueError("Invalid grading relay port")
        if not isinstance(pin, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", pin):
            raise ValueError("Invalid grading relay fingerprint")

        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        tls.hostname_checks_common_name = False
        tls.load_verify_locations(cafile=_secret_file(generation, "ca.crt"))
        tls.load_cert_chain(
            certfile=_secret_file(generation, "client.crt"),
            keyfile=_secret_file(generation, "client.key"),
            password=lambda: "",
        )
        return _RelayConfig(origin, bytes.fromhex(pin), tls)
    except (KeyError, OSError, ValueError, RecursionError):
        pass
    raise ValueError("Dedicated grading configuration is unavailable")


async def _request(
    cfg: _RelayConfig, method: str, target: str, body: bytes = b""
) -> dict:
    # Callers' deadlines cover both queueing here and the actual exchange.
    async with _RELAY_SLOTS:
        return await _exchange(cfg, method, target, body)


async def _exchange(
    cfg: _RelayConfig, method: str, target: str, body: bytes
) -> dict:
    # Use an uninstrumented HTTP codec on the verified socket. The submission
    # token is in the poll target, so it must never enter HTTP client logs.
    connection = h11.Connection(h11.CLIENT)
    writer = None
    try:
        reader, writer = await asyncio.open_connection(
            cfg.origin.hostname, cfg.origin.port or 443, ssl=cfg.tls
        )
        certificate = writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
        if not hmac.compare_digest(hashlib.sha256(certificate).digest(), cfg.server_fingerprint):
            raise ValueError("Grading relay fingerprint mismatch")

        headers = [("host", cfg.origin.netloc), ("connection", "close")]
        if method == "POST":
            headers += [("content-type", "application/json"), ("content-length", str(len(body)))]
        writer.write(
            connection.send(h11.Request(method=method, target=target, headers=headers))
            + connection.send(h11.Data(data=body))
            + connection.send(h11.EndOfMessage())
        )
        await writer.drain()

        data = bytearray()
        while True:
            event = connection.next_event()
            if event is h11.NEED_DATA:
                connection.receive_data(await reader.read(64 * 1024))
            elif isinstance(event, h11.Response) and event.status_code in (200, 201):
                continue
            elif isinstance(event, h11.Data) and len(data) + len(event.data) <= _MAX_RESPONSE_SIZE:
                data.extend(event.data)
            elif isinstance(event, h11.EndOfMessage):
                result = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_fields)
                if not isinstance(result, dict):
                    raise ValueError("Invalid grading relay response")
                return result
            else:
                raise ValueError("Invalid grading relay response")
    except (OSError, h11.ProtocolError, ValueError, RecursionError):
        pass
    finally:
        if writer is not None:
            writer.transport.abort()
    raise ValueError("Dedicated grading relay request failed")


def _check_language_id(language_id: int) -> None:
    if type(language_id) is not int or language_id != _LANGUAGE_ID:
        raise ValueError("Unsupported grading language ID")


async def _verify_typescript_language(cfg: _RelayConfig, language_id: int) -> None:
    _check_language_id(language_id)
    async with asyncio.timeout(_LANGUAGE_TIMEOUT):
        language = await _request(cfg, "GET", "/languages/74")
    returned_id = language.get("id")
    name = language.get("name")
    if (
        type(returned_id) is not int
        or returned_id != language_id
        or language.get("is_archived") is not False
        or not isinstance(name, str)
        or not re.match(r"^TypeScript\b", name)
    ):
        raise ValueError("Grading relay language is not an active TypeScript")


def _decode_stdout(stdout: object) -> str | None:
    if stdout is None:
        return None
    if isinstance(stdout, str):
        try:
            # Judge0 may wrap the Base64 output across lines.
            encoded = stdout.replace("\r", "").replace("\n", "")
            return base64.b64decode(encoded, validate=True).decode("utf-8")
        except ValueError:
            pass
    raise ValueError("Invalid grading output")


async def run_java(bundle: str) -> dict:
    """Run one bundle from java_zip. A teacher's definition on the task is what
    opts a course in, so the list of code blank courses does not apply."""
    cfg = _load(None)
    async with asyncio.timeout(_LANGUAGE_TIMEOUT):
        language = await _request(cfg, "GET", f"/languages/{_JAVA_ID}")
    name = language.get("name")
    if (
        language.get("id") != _JAVA_ID
        or language.get("is_archived") is not False
        or not isinstance(name, str)
        or not re.match(r"^Java\b", name)
    ):
        raise ValueError("Grading relay language is not an active Java")
    return await _run(cfg, _JAVA_ID, bundle, "", _JAVA_TIMEOUT)


async def _submit_queued(
    cfg: _RelayConfig, language_id: int, source_code: str, stdin: str
) -> dict:
    _check_language_id(language_id)
    return await _run(cfg, language_id, source_code, stdin, _SUBMISSION_TIMEOUT)


async def _run(
    cfg: _RelayConfig, language_id: int, source_code: str, stdin: str, timeout: float
) -> dict:
    if not isinstance(source_code, str) or not source_code or not isinstance(stdin, str):
        raise ValueError("Invalid grading submission")
    try:
        payload = json.dumps(
            {
                "language_id": language_id,
                "source_code": base64.b64encode(source_code.encode("utf-8")).decode("ascii"),
                "stdin": base64.b64encode(stdin.encode("utf-8")).decode("ascii"),
            },
            separators=(",", ":"),
        ).encode("ascii")
    except UnicodeError:
        payload = b""
    if not payload or len(payload) > _MAX_SUBMISSION_SIZE:
        raise ValueError("Invalid grading submission")

    async with asyncio.timeout(timeout):
        submission = await _request(cfg, "POST", "/submissions?base64_encoded=true&wait=false", payload)
        token = submission.get("token")
        if not isinstance(token, str) or not _SUBMISSION_TOKEN.fullmatch(token):
            raise ValueError("Invalid grading submission token")
        target = f"/submissions/{token}?base64_encoded=true&fields=status%2Cstdout"
        interval = _POLL_INTERVAL
        while True:
            result = await _request(cfg, "GET", target)
            status = result.get("status")
            status_id = status.get("id") if isinstance(status, dict) else None
            if type(status_id) is not int or not 1 <= status_id <= 14:
                raise ValueError("Invalid grading status")
            stdout = _decode_stdout(result.get("stdout"))
            if status_id >= 13:
                raise ValueError("Grading execution failed")
            if status_id >= 3:
                return {"status": {"id": status_id}, "stdout": stdout}
            await asyncio.sleep(interval)
            interval = min(interval * 2, _MAX_POLL_INTERVAL)
