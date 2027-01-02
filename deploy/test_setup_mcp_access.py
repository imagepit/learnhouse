"""Accessの設定スクリプトを、偽のCloudflareと偽のsecurityで試す。実物のKeychainは使わない。"""
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("setup_mcp_access", Path(__file__).with_name("setup_mcp_access.py"))
setup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(setup)

SECRETS = ("synthetic-id.access", "synthetic-secret", "synthetic-api-token")
SECURITY = """import json, sys
from pathlib import Path
root = Path(__file__).parent
with open(root / 'calls', 'a') as f:
    print(json.dumps([sys.argv[1:], sys.stdin.read()]), file=f)
if (root / 'fail').exists():
    print('synthetic-failure', file=sys.stderr)
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def handle_any(self):
        server = self.server
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        path = self.path.removeprefix("/accounts/account/access/")
        server.calls.append((self.command, path, json.loads(body) if body else None))
        status, result = 200, {"id": "app1"}
        if self.headers["Authorization"] != "Bearer synthetic-api-token" or path == server.broken:
            status = 403
        elif self.command == "GET":
            result = [{"name": name} for name in server.existing] if "page=1" in path else []
        elif path == "service_tokens":
            result = {"id": "token1", "client_id": SECRETS[0], "client_secret": SECRETS[1]}
        self.send_response(status)
        self.end_headers()
        self.wfile.write(json.dumps({"success": status == 200, "result": result, "errors": SECRETS}).encode())

    do_GET = do_POST = do_DELETE = handle_any


class SetupMcpAccessTest(unittest.TestCase):
    def setUp(self):
        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.server.calls, self.server.existing, self.server.broken = [], [], None
        thread = Thread(target=self.server.serve_forever, args=(0.05,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        command = self.root / "security"
        command.write_text(f"#!{sys.executable}\n{SECURITY}")
        command.chmod(0o755)
        for patcher in (
            patch.object(setup, "API", f"http://127.0.0.1:{self.server.server_port}"),
            patch.object(setup, "SECURITY", str(command)),
            patch.dict(os.environ, {"CLOUDFLARE_API_TOKEN": SECRETS[2], "CLOUDFLARE_ACCOUNT_ID": "account"}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def execute(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = setup.main()
        for secret in SECRETS:
            self.assertNotIn(secret, out.getvalue() + err.getvalue())
        return code, out.getvalue(), err.getvalue()

    def keychain(self):
        calls = self.root / "calls"
        return [json.loads(line) for line in calls.read_text().splitlines()] if calls.exists() else []

    def changes(self):
        return [(method, path) for method, path, _ in self.server.calls if method != "GET"]

    def test_creates_one_token_one_app_and_one_policy(self):
        code, out, err = self.execute()
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out)["destinations"], 5)
        self.assertEqual(self.changes(), [
            ("POST", "service_tokens"), ("POST", "apps"), ("POST", "apps/app1/policies")])
        app, policy = (body for method, path, body in self.server.calls if path.startswith("apps") and body)
        self.assertEqual([item["uri"] for item in app["destinations"]], [
            "learnhouse.image-pit.com/mcp",
            "learnhouse.image-pit.com/.well-known/oauth-protected-resource",
            "learnhouse.image-pit.com/.well-known/oauth-authorization-server",
            "learnhouse.image-pit.com/oauth/register",
            "learnhouse.image-pit.com/oauth/token",
        ])
        self.assertEqual(policy["decision"], "non_identity")
        self.assertEqual(policy["include"], [{"service_token": {"token_id": "token1"}}])
        # 値は標準入力だけで渡り、引数には出ない。
        self.assertEqual([argv for argv, _ in self.keychain()], [["-i"], ["-i"]])
        self.assertIn("-s learnhouse-access-client-id -w synthetic-id.access", self.keychain()[0][1])
        self.assertIn("-s learnhouse-access-client-secret -w synthetic-secret", self.keychain()[1][1])

    def test_existing_settings_are_left_alone(self):
        for name in ("LearnHouse MCP", "learnhouse-mcp"):
            with self.subTest(name):
                self.server.existing = [name]
                self.assertEqual(self.execute()[0], 1)
        self.assertEqual((self.changes(), self.keychain()), ([], []))

    def test_keychain_failure_removes_the_token(self):
        (self.root / "fail").touch()
        self.assertEqual(self.execute()[0], 1)
        self.assertEqual(self.changes(), [("POST", "service_tokens"), ("DELETE", "service_tokens/token1")])

    def test_refused_app_or_policy_leaves_nothing_behind(self):
        self.server.broken = "apps"
        self.assertEqual(self.execute()[0], 1)
        self.assertEqual(self.changes()[-1], ("DELETE", "service_tokens/token1"))
        self.server.calls.clear()
        self.server.broken = "apps/app1/policies"
        self.assertEqual(self.execute()[0], 1)
        self.assertEqual(self.changes()[-2:], [("DELETE", "apps/app1"), ("DELETE", "service_tokens/token1")])

    def test_needs_credentials_from_the_wrapper(self):
        with patch.dict(os.environ):
            del os.environ["CLOUDFLARE_API_TOKEN"]
            self.assertEqual(self.execute()[0], 1)
        self.assertEqual(self.server.calls, [])


if __name__ == "__main__":
    unittest.main()
