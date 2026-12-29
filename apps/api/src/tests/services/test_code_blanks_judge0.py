"""Offline coverage of the private Judge0 relay protocol and TLS policy."""

import asyncio
import base64
import hashlib
import json
import os
import ssl
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from src.services.courses.activities import code_blanks_judge0 as judge

TOKEN = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
LANGUAGE_PATH = "/languages/74"
SUBMIT_PATH = "/submissions?base64_encoded=true&wait=false"
RESULT_PATH = f"/submissions/{TOKEN}?base64_encoded=true&fields=status%2Cstdout"
LANGUAGE = {"id": 74, "name": "TypeScript (5.9.3)", "is_archived": False}


def _fingerprint(certificate: Path) -> str:
    der = ssl.PEM_cert_to_DER_cert(certificate.read_text())
    return hashlib.sha256(der).hexdigest()


@pytest.fixture(scope="module")
def certificates(tmp_path_factory):
    """Issue disposable certificates and a CRL for the loopback server."""
    directory = tmp_path_factory.mktemp("code-blanks-tls")
    now = datetime.now(timezone.utc)

    def issue(label, *, issuer=None, usage=None, expired=False):
        private_key = ec.generate_private_key(ec.SECP256R1())
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, label)])
        certificate = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer[0].subject if issuer else subject)
            .public_key(private_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=2))
            .not_valid_after(now + timedelta(days=-1 if expired else 2))
            .add_extension(x509.BasicConstraints(ca=issuer is None, path_length=None), critical=True)
        )
        if usage:
            certificate = certificate.add_extension(x509.ExtendedKeyUsage([usage]), critical=False)
        if usage == ExtendedKeyUsageOID.SERVER_AUTH:
            certificate = certificate.add_extension(
                x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False
            )
        certificate = certificate.sign(issuer[1] if issuer else private_key, hashes.SHA256())
        (directory / f"{label}.crt").write_bytes(
            certificate.public_bytes(serialization.Encoding.PEM)
        )
        (directory / f"{label}.key").write_bytes(
            private_key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        return certificate, private_key

    ca = issue("ca")
    issue("other-ca")
    issue("server", issuer=ca, usage=ExtendedKeyUsageOID.SERVER_AUTH)
    issue("new-server", issuer=ca, usage=ExtendedKeyUsageOID.SERVER_AUTH)
    issue("expired-server", issuer=ca, usage=ExtendedKeyUsageOID.SERVER_AUTH, expired=True)
    issue("client", issuer=ca, usage=ExtendedKeyUsageOID.CLIENT_AUTH)
    issue("old-client", issuer=ca, usage=ExtendedKeyUsageOID.CLIENT_AUTH)
    issue("expired-client", issuer=ca, usage=ExtendedKeyUsageOID.CLIENT_AUTH, expired=True)
    revoked, _ = issue("revoked-client", issuer=ca, usage=ExtendedKeyUsageOID.CLIENT_AUTH)
    crl = (
        x509.CertificateRevocationListBuilder()
        .issuer_name(ca[0].subject)
        .last_update(now - timedelta(hours=1))
        .next_update(now + timedelta(days=1))
        .add_revoked_certificate(
            x509.RevokedCertificateBuilder()
            .serial_number(revoked.serial_number)
            .revocation_date(now - timedelta(hours=1))
            .build()
        )
        .sign(ca[1], hashes.SHA256())
    )
    (directory / "clients.crl").write_bytes(crl.public_bytes(serialization.Encoding.PEM))
    return directory


@pytest.fixture
def secret_root(tmp_path, monkeypatch):
    root = tmp_path / "grading"
    root.mkdir()
    monkeypatch.setattr(judge, "_CONFIG_ROOT", root)
    return root


def _publish(root, certificates, origin, *, name="generation", client="client", **settings):
    generation = root / name
    generation.mkdir()
    data = {
        "enabled": True,
        "server_url": origin,
        "server_sha256": _fingerprint(certificates / "server.crt"),
        "allowed_courses": [{"org_id": 1, "course_id": 2}],
        **settings,
    }
    (generation / "settings.json").write_text(json.dumps(data), encoding="utf-8")
    for target, certificate in [
        ("ca.crt", "ca.crt"), ("client.crt", f"{client}.crt"), ("client.key", f"{client}.key")
    ]:
        (generation / target).write_bytes((certificates / certificate).read_bytes())
    next_link = root / "..data_tmp"
    next_link.symlink_to(generation.name, target_is_directory=True)
    os.replace(next_link, root / "..data")
    return generation


@asynccontextmanager
async def _relay(certificates, reply, *, server="server"):
    """Accept real TLS and only forward requests from the current client fingerprint."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_cert_chain(certificates / f"{server}.crt", certificates / f"{server}.key")
    context.load_verify_locations(cafile=certificates / "ca.crt")
    context.load_verify_locations(cafile=certificates / "clients.crl")
    context.verify_flags |= ssl.VERIFY_CRL_CHECK_LEAF
    expected_client = _fingerprint(certificates / "client.crt")
    requests = []
    forwarded = []
    handlers = set()

    async def handle(reader, writer):
        task = asyncio.current_task()
        handlers.add(task)
        try:
            request_line = await reader.readline()
            if not request_line:
                return
            method, target, protocol = request_line.decode("ascii").strip().split(" ")
            assert protocol == "HTTP/1.1"
            headers = {}
            while (line := await reader.readline()).strip():
                name, value = line.decode("ascii").strip().split(":", 1)
                headers[name.lower()] = value.strip()
            body = await reader.readexactly(int(headers.get("content-length", "0")))
            requests.append((method, target, headers, body))
            peer = writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
            if hashlib.sha256(peer).hexdigest() == expected_client:
                forwarded.append((method, target))
                response = await reply(method, target)
            else:
                response = (403, {}, {})
            if response is not None:
                status, payload, headers = response
                body = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
                start = f"HTTP/1.1 {status} Test\r\nContent-Length: {len(body)}\r\n"
                start += "".join(f"{key}: {value}\r\n" for key, value in headers.items())
                writer.write(start.encode("ascii") + b"Connection: close\r\n\r\n" + body)
                await writer.drain()
        except (ConnectionError, ssl.SSLError):
            pass
        finally:
            writer.transport.abort()
            handlers.discard(task)

    server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=context)
    async with server:
        try:
            port = server.sockets[0].getsockname()[1]
            yield f"https://localhost:{port}", requests, forwarded
        finally:
            tasks = list(handlers)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


async def _language_reply(_method, _target):
    return 200, LANGUAGE, {}


@pytest.mark.parametrize("dedicated", [False, True])
@pytest.mark.parametrize("common", [False, True])
async def test_only_dedicated_config_enables_relay(
    secret_root, certificates, monkeypatch, dedicated, common
):
    if common:
        monkeypatch.setenv("LEARNHOUSE_JUDGE0_API_URL", "https://unused.invalid:1234")
    else:
        monkeypatch.delenv("LEARNHOUSE_JUDGE0_API_URL", raising=False)
    async with _relay(certificates, _language_reply) as (origin, requests, _):
        if dedicated:
            _publish(secret_root, certificates, origin)
            await judge._verify_typescript_language(judge.load_config(1, 2), 74)
        else:
            with pytest.raises(ValueError, match="configuration is unavailable"):
                judge.load_config(1, 2)
        assert len(requests) == int(dedicated)


@pytest.mark.parametrize("settings", [
    {"enabled": False},
    {"enabled": 1},
    {"allowed_courses": []},
    {"allowed_courses": [{"org_id": 1, "course_id": 2, "wildcard": True}]},
    {"allowed_courses": "*"},
    {"allowed_courses": [{"org_id": 2, "course_id": 2}, {"org_id": 1, "course_id": 3}]},
    {"allowed_courses": [{"org_id": True, "course_id": 2}]},
    {"allowed_courses": [{"org_id": 1, "course_id": 2}, {"org_id": 1, "course_id": "*"}]},
    {"server_sha256": "x" * 64},
    {"server_sha256": None},
    {"server_url": "http://localhost:9444"},
    {"server_url": "https://user@localhost:9444"},
    {"server_url": "https://localhost:9444/path"},
    {"server_url": "https://localhost:9444/?"},
    {"server_url": "https://localhost:9444/#"},
    {"server_url": "https://localhost:0"},
    {"server_url": "https://localhost:65536"},
    {"server_url": "https://localhost:9444\n"},
], ids=[
    "disabled", "non-boolean-enable", "empty-allowlist", "unknown-course-field", "wildcard-allowlist",
    "other-course", "boolean-id", "malformed-entry", "bad-pin", "missing-pin",
    "plaintext", "userinfo", "path", "query", "fragment", "zero-port",
    "port-out-of-range", "newline",
])
def test_invalid_settings_fail_closed(secret_root, certificates, settings):
    _publish(secret_root, certificates, "https://localhost:9444", **settings)
    with pytest.raises(ValueError, match="configuration is unavailable"):
        judge.load_config(1, 2)


@pytest.mark.parametrize("org_id,course_id", [(1, 3), (2, 2), (True, 2), (1, "2")])
def test_allowlist_matches_the_stored_integer_pair(secret_root, certificates, org_id, course_id):
    _publish(secret_root, certificates, "https://localhost:9444")
    with pytest.raises(ValueError):
        judge.load_config(org_id, course_id)


@pytest.mark.parametrize("filename", ["settings.json", "ca.crt", "client.crt", "client.key"])
def test_missing_generation_files_fail_closed(secret_root, certificates, filename):
    generation = _publish(secret_root, certificates, "https://localhost:9444")
    (generation / filename).unlink()
    with pytest.raises(ValueError, match="configuration is unavailable"):
        judge.load_config(1, 2)


@pytest.mark.parametrize("problem", ["flat-files", "duplicate-field", "mismatched-key", "cross-generation-key", "outside-root"])
def test_invalid_secret_generation_fails_closed(secret_root, certificates, problem):
    generation = _publish(secret_root, certificates, "https://localhost:9444")
    if problem == "flat-files":
        (secret_root / "..data").unlink()
        for file in generation.iterdir():
            file.rename(secret_root / file.name)
    elif problem == "outside-root":
        (secret_root / "..data").unlink()
        (secret_root / "..data").symlink_to("..", target_is_directory=True)
    elif problem == "duplicate-field":
        settings = generation / "settings.json"
        settings.write_text('{"enabled":false,' + settings.read_text()[1:])
    elif problem == "mismatched-key":
        (generation / "client.key").write_bytes((certificates / "server.key").read_bytes())
    else:
        other = _publish(secret_root, certificates, "https://localhost:9444", name="other")
        (other / "client.key").unlink()
        (other / "client.key").symlink_to(generation / "client.key")
    with pytest.raises(ValueError, match="configuration is unavailable"):
        judge.load_config(1, 2)


async def test_one_generation_is_used_during_atomic_rotation(secret_root, certificates, monkeypatch):
    async with _relay(certificates, _language_reply) as (origin, requests, _):
        first = _publish(secret_root, certificates, origin)
        real_readlink = Path.readlink
        reads = []

        def read_then_rotate(path):
            link = real_readlink(path)
            if path == secret_root / "..data":
                reads.append(path)
                if len(reads) == 1:
                    _publish(secret_root, certificates, origin, name="replacement",
                             client="old-client", server_sha256="a" * 64)
            return link

        monkeypatch.setattr(Path, "readlink", read_then_rotate)
        cfg = judge.load_config(1, 2)
        assert len(reads) == 1
        for file in first.iterdir():
            file.unlink()
        await judge._verify_typescript_language(cfg, 74)
        with pytest.raises(ValueError, match="relay request failed"):
            await judge._verify_typescript_language(judge.load_config(1, 2), 74)
        assert len(requests) == 1


async def test_mutual_tls_sends_only_the_relay_protocol(
    secret_root, certificates, monkeypatch, tmp_path, caplog
):
    replies = iter([
        (200, LANGUAGE, {}),
        (201, {"token": TOKEN}, {}),
        (200, {"status": {"id": 1}}, {}),
        (200, {"status": {"id": 2}, "stdout": None}, {}),
        (200, {"status": {"id": 3}, "stdout": base64.encodebytes("結果\n".encode()).decode()}, {}),
    ])

    async def reply(_method, _target):
        return next(replies)

    # These process settings belong to other HTTP/TLS clients.
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.setenv("SSLKEYLOGFILE", str(tmp_path / "keylog"))
    monkeypatch.setattr(judge, "_POLL_INTERVAL", 0)
    caplog.set_level("DEBUG")
    async with _relay(certificates, reply) as (origin, requests, forwarded):
        _publish(secret_root, certificates, origin)
        cfg = judge.load_config(1, 2)
        await judge._verify_typescript_language(cfg, 74)
        result = await judge._submit_queued(cfg, 74, "console.log('synthetic');", "入力")
    assert result == {"status": {"id": 3}, "stdout": "結果\n"}
    assert forwarded == [
        ("GET", LANGUAGE_PATH), ("POST", SUBMIT_PATH), *([("GET", RESULT_PATH)] * 3)
    ]
    _, _, headers, body = requests[1]
    assert set(headers) == {"host", "connection", "content-type", "content-length"}
    assert headers["content-type"] == "application/json"
    assert json.loads(body) == {
        "language_id": 74,
        "source_code": base64.b64encode(b"console.log('synthetic');").decode(),
        "stdin": base64.b64encode("入力".encode()).decode(),
    }
    assert all(not request[3] for request in [requests[0], *requests[2:]])
    assert all(value not in caplog.text for value in (origin, TOKEN, "synthetic", "入力", "結果"))
    assert not (tmp_path / "keylog").exists()


@pytest.mark.parametrize("problem", [
    "rotated-server", "untrusted-server", "wrong-name", "expired-server",
    "expired-client", "revoked-client", "old-client-pin",
])
async def test_tls_rejections_do_not_reach_grading(secret_root, certificates, problem):
    server = {
        "rotated-server": "new-server", "expired-server": "expired-server"
    }.get(problem, "server")
    client = {
        "expired-client": "expired-client",
        "revoked-client": "revoked-client",
        "old-client-pin": "old-client",
    }.get(problem, "client")
    pin = _fingerprint(certificates / ("server.crt" if problem == "rotated-server" else f"{server}.crt"))
    async with _relay(certificates, _language_reply, server=server) as (origin, requests, forwarded):
        if problem == "wrong-name":
            origin = origin.replace("localhost", "127.0.0.1")
        generation = _publish(secret_root, certificates, origin, client=client, server_sha256=pin)
        if problem == "untrusted-server":
            (generation / "ca.crt").write_bytes((certificates / "other-ca.crt").read_bytes())
        with pytest.raises(ValueError, match="relay request failed"):
            await judge._submit_queued(judge.load_config(1, 2), 74, "synthetic", "")
        assert forwarded == []
        # A still-valid client certificate with an obsolete allowlist pin
        # completes TLS, then the relay rejects it before forwarding.
        assert len(requests) == int(problem == "old-client-pin")


@pytest.mark.parametrize("response", [
    None, (302, {}, {"Location": LANGUAGE_PATH}),
    (403, {"diagnostic": "synthetic"}, {}), (503, {}, {}),
    (201, b"not JSON", {}), (201, b"[]", {}),
    (201, b'{"token":"a","token":"b"}', {}),
])
async def test_failed_post_is_not_retried_or_redirected(secret_root, certificates, response):
    async def reply(_method, _target):
        return response

    async with _relay(certificates, reply) as (origin, _, forwarded):
        _publish(secret_root, certificates, origin)
        with pytest.raises(ValueError, match="relay request failed") as error:
            await judge._submit_queued(judge.load_config(1, 2), 74, "synthetic", "")
        assert error.value.__context__ is None
        assert forwarded == [("POST", SUBMIT_PATH)]


@pytest.mark.parametrize("requested,reply", [
    (174, LANGUAGE), (74.0, LANGUAGE), (74, {**LANGUAGE, "id": 174}),
    (74, {**LANGUAGE, "id": 74.0}), (74, {**LANGUAGE, "name": "TypeScripted"}),
    (74, {**LANGUAGE, "name": "JavaScript"}), (74, {**LANGUAGE, "name": None}),
    (74, {**LANGUAGE, "is_archived": True}), (74, {**LANGUAGE, "is_archived": 0}),
    (74, {"id": 74, "name": "TypeScript"}),
])
async def test_language_requires_matching_active_typescript(monkeypatch, requested, reply):
    request = AsyncMock(return_value=reply)
    monkeypatch.setattr(judge, "_request", request)
    with pytest.raises(ValueError):
        await judge._verify_typescript_language(None, requested)
    assert request.await_count == int(type(requested) is int and requested == 74)


@pytest.mark.parametrize("token", [None, 1, TOKEN.upper(), "../../languages/74", f"{TOKEN}?extra=1"])
async def test_invalid_token_is_never_polled(monkeypatch, token):
    request = AsyncMock(return_value={"token": token})
    monkeypatch.setattr(judge, "_request", request)
    with pytest.raises(ValueError, match="submission token"):
        await judge._submit_queued(None, 74, "synthetic", "")
    assert request.await_count == 1


@pytest.mark.parametrize("language_id,source_code,stdin", [
    (174, "synthetic", ""), (74, "", ""), (74, "synthetic", None),
    (74, "\ud800", ""), (74, "a" * (512 * 1024), ""),
], ids=["other-language", "empty-source", "invalid-stdin", "invalid-utf8", "oversize"])
async def test_invalid_submissions_send_nothing(monkeypatch, language_id, source_code, stdin):
    request = AsyncMock()
    monkeypatch.setattr(judge, "_request", request)
    with pytest.raises(ValueError):
        await judge._submit_queued(None, language_id, source_code, stdin)
    request.assert_not_awaited()


@pytest.mark.parametrize("status_id", range(3, 13))
async def test_grading_verdict_statuses_are_returned(monkeypatch, status_id):
    request = AsyncMock(side_effect=[{"token": TOKEN}, {"status": {"id": status_id}}])
    monkeypatch.setattr(judge, "_request", request)
    assert await judge._submit_queued(None, 74, "synthetic", "") == {
        "status": {"id": status_id}, "stdout": None
    }


@pytest.mark.parametrize("status_id", [13, 14])
async def test_judge_infrastructure_statuses_raise(monkeypatch, status_id):
    request = AsyncMock(side_effect=[{"token": TOKEN}, {"status": {"id": status_id}}])
    monkeypatch.setattr(judge, "_request", request)
    with pytest.raises(ValueError, match="execution failed"):
        await judge._submit_queued(None, 74, "synthetic", "")
    assert request.await_count == 2


@pytest.mark.parametrize("result", [
    {}, {"status": 3}, {"status": {}}, {"status": {"id": "3"}},
    {"status": {"id": True}}, {"status": {"id": 3.0}},
    {"status": {"id": 0}}, {"status": {"id": 15}},
    {"status": {"id": 2}, "stdout": 1}, {"status": {"id": 3}, "stdout": []},
    {"status": {"id": 3}, "stdout": "invalid!"},
    {"status": {"id": 3}, "stdout": "/w=="},
])
async def test_invalid_grading_results_raise(monkeypatch, result):
    request = AsyncMock(side_effect=[{"token": TOKEN}, result])
    monkeypatch.setattr(judge, "_request", request)
    with pytest.raises(ValueError, match="grading (status|output)"):
        await judge._submit_queued(None, 74, "synthetic", "")
    assert request.await_count == 2


async def test_relay_slots_bound_bursts_and_are_released_after_failure(monkeypatch):
    active = peak = 0

    async def exchange(*args):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0)
        active -= 1
        raise ValueError("failed")

    # Contention binds asyncio semaphores to a loop. Keep this test's loop local.
    slots = asyncio.Semaphore(2)
    monkeypatch.setattr(judge, "_RELAY_SLOTS", slots)
    monkeypatch.setattr(judge, "_exchange", exchange)
    results = await asyncio.gather(
        *(judge._request(None, "GET", LANGUAGE_PATH) for _ in range(10)),
        return_exceptions=True,
    )
    assert peak == 2
    assert all(isinstance(result, ValueError) for result in results)
    assert not slots.locked()


async def test_deadline_includes_waiting_for_a_relay_slot(monkeypatch):
    exchange = AsyncMock()
    monkeypatch.setattr(judge, "_RELAY_SLOTS", asyncio.Semaphore(0))
    monkeypatch.setattr(judge, "_exchange", exchange)
    monkeypatch.setattr(judge, "_SUBMISSION_TIMEOUT", 0.05)
    with pytest.raises(TimeoutError):
        await judge._submit_queued(None, 74, "synthetic", "")
    exchange.assert_not_awaited()


async def test_repeated_pending_results_slow_polling_without_resubmitting(monkeypatch):
    request = AsyncMock(side_effect=[
        {"token": TOKEN}, *[{"status": {"id": 1}}] * 3,
        {"status": {"id": 2}}, {"status": {"id": 3}},
    ])
    sleep = AsyncMock()
    monkeypatch.setattr(judge, "_request", request)
    monkeypatch.setattr(judge.asyncio, "sleep", sleep)
    await judge._submit_queued(None, 74, "synthetic", "")
    assert [call.args[0] for call in sleep.await_args_list] == [0.8, 1.6, 1.8, 1.8]
    assert [call.args[1] for call in request.await_args_list] == ["POST", *(["GET"] * 5)]


@pytest.mark.parametrize("status_id", [1, 2])
async def test_pending_states_share_one_submission_deadline(monkeypatch, status_id):
    async def reply(_config, method, _target, _body=b""):
        if method == "POST":
            await asyncio.sleep(0.06)
            return {"token": TOKEN}
        return {"status": {"id": status_id}, "stdout": None}

    request = AsyncMock(side_effect=reply)
    monkeypatch.setattr(judge, "_request", request)
    monkeypatch.setattr(judge, "_SUBMISSION_TIMEOUT", 0.1)
    monkeypatch.setattr(judge, "_POLL_INTERVAL", 0.06)
    with pytest.raises(TimeoutError):
        await judge._submit_queued(None, 74, "synthetic", "")
    assert [call.args[1] for call in request.await_args_list] == ["POST", "GET"]


@pytest.mark.parametrize("phase", ["language", "submission", "result"])
async def test_deadline_cancels_a_stalled_relay(secret_root, certificates, monkeypatch, phase):
    async def reply(method, target):
        if target == LANGUAGE_PATH and phase != "language":
            return 200, LANGUAGE, {}
        if method == "POST" and phase == "result":
            return 201, {"token": TOKEN}, {}
        await asyncio.Future()

    monkeypatch.setattr(judge, "_LANGUAGE_TIMEOUT", 0.4)
    monkeypatch.setattr(judge, "_SUBMISSION_TIMEOUT", 0.4)
    async with _relay(certificates, reply) as (origin, _, forwarded):
        _publish(secret_root, certificates, origin)
        cfg = judge.load_config(1, 2)
        with pytest.raises(TimeoutError):
            if phase == "language":
                await judge._verify_typescript_language(cfg, 74)
            else:
                await judge._submit_queued(cfg, 74, "synthetic", "")
    assert forwarded == {
        "language": [("GET", LANGUAGE_PATH)],
        "submission": [("POST", SUBMIT_PATH)],
        "result": [("POST", SUBMIT_PATH), ("GET", RESULT_PATH)],
    }[phase]


@pytest.mark.parametrize("language", [
    None,
    {"id": 62, "name": "JavaScript", "is_archived": False},
    {"id": 74, "name": "Java (21)", "is_archived": False},
    {"id": 62, "name": "Java (21)", "is_archived": True},
])
async def test_java_runs_outside_the_course_list_on_the_checked_language(monkeypatch, language):
    calls = []

    async def request(_cfg, method, target, body=b""):
        calls.append((method, target))
        if target == "/languages/62":
            return language or {"id": 62, "name": "Java (21)", "is_archived": False}
        if method == "POST":
            sent = json.loads(body)
            assert (sent["language_id"], base64.b64decode(sent["source_code"])) == (62, b"UEs=")
            return {"token": TOKEN}
        return {"status": {"id": 3}, "stdout": base64.b64encode(b"compile 0 -\n").decode()}

    load = Mock(return_value=None)
    monkeypatch.setattr(judge, "_load", load)
    monkeypatch.setattr(judge, "_request", request)
    if language:
        with pytest.raises(ValueError):
            await judge.run_java("UEs=")
        assert calls == [("GET", "/languages/62")]
    else:
        assert (await judge.run_java("UEs="))["stdout"] == "compile 0 -\n"
        assert calls == [("GET", "/languages/62"), ("POST", SUBMIT_PATH), ("GET", RESULT_PATH)]
    load.assert_called_once_with(None)
