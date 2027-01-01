"""アプリを起動する前に、使い捨てのコンテナで経路を検査する。"""

from contextlib import ExitStack
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from os import environ
from pathlib import Path
from socket import create_connection
from subprocess import Popen, run
from threading import Thread
from time import monotonic, sleep

ROUTES = {
    9000: [
        "/api/v1/health", "/api/v1/docs", "/api/v1/redoc",
        "/content/example", "/mcp", "/oauth/token",
    ],
    8000: ["/", "/healthz", "/api/auth/login", "/api/revalidate"],
    4000: ["/collab"],
}


class Backend(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.server.server_port == 8080 and "X-Learning-Ops-Key" in self.headers:
            self.send_error(400)
            return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(f"{self.server.server_port} {self.path}".encode())

    def log_message(self, *args):
        pass


def request(path, *, large=False):
    conn = HTTPConnection("127.0.0.1", 80, timeout=3)
    try:
        headers = {"X-Learning-Ops-Key": "external"}
        if large:
            headers["Content-Length"] = str(1024 * 1024 + 1)
        conn.request("GET", path, headers=headers)
        response = conn.getresponse()
        return response.status, response.getheader("Location") if response.status == 308 else response.read()
    finally:
        conn.close()


def configure(upstream):
    return run(["sh", "/app/start.sh", "--configure-nginx"],
               env={**environ, "LEARNHOUSE_LEARNING_OPS_UPSTREAM": upstream})


def check(upstream):
    configure(upstream).check_returncode()
    routes = dict(ROUTES)
    probe = "/learning-ops/healthz?test=1"
    if not upstream:
        routes[8000] = [*routes[8000], "/learning-ops", probe]
    elif upstream.startswith("127."):
        routes[8080] = [probe]
    # 起動前と起動直後の要求を同じワーカーに渡し、イメージ内の設定で調べる。
    config = Path("/tmp/check-nginx.conf")
    config.write_text(
        "worker_processes 1; events {} "
        "http { access_log off; include /etc/nginx/http.d/default.conf; }"
    )
    with ExitStack() as stack:
        nginx = stack.enter_context(Popen(["nginx", "-c", str(config), "-g", "daemon off;"]))
        stack.callback(nginx.terminate)
        deadline = monotonic() + 10
        while True:
            try:
                create_connection(("127.0.0.1", 80), timeout=1).close()
                break
            except ConnectionRefusedError:
                if nginx.poll() is not None or monotonic() >= deadline:
                    raise
                sleep(0.05)

        if upstream:
            if request("/learning-ops") != (308, "/learning-ops/"):
                raise SystemExit("学習運営サービスへの転送先が不正です")
            if request(probe, large=True)[0] != 413:
                raise SystemExit("1MBを超える本文を拒否しませんでした")
            if request(probe)[0] != 502:
                raise SystemExit("転送先がないときに502になりませんでした")

        for port, paths in routes.items():
            for path in paths:
                status, _ = request(path)
                if status != 502:
                    raise SystemExit(f"Expected 502 before startup on {path}, got {status}")

            server = stack.enter_context(HTTPServer(("127.0.0.1", port), Backend))
            Thread(target=server.serve_forever, daemon=True).start()
            stack.callback(server.shutdown)

            # 再試行すると転送先の復帰が遅れる不具合を見逃す。
            for path in paths:
                status, body = request(path)
                if status != 200 or body != f"{port} {path}".encode():
                    raise SystemExit(f"{path} did not reach port {port} immediately (HTTP {status})")


if __name__ == "__main__":
    for invalid in ("host:65536", "host:0", "host:80;return 200", "host:80\nother:81", "https://host:80"):
        if not configure(invalid).returncode:
            raise SystemExit("不正な転送先を受け入れました")
    for upstream in ("learning-ops.invalid:80", "127.0.0.1:8080", ""):
        check(upstream)
        print(f"nginx OK {upstream or '未設定'}")
