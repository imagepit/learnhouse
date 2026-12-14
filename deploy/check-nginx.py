"""Run inside a disposable app image, before starting the real services."""

from contextlib import ExitStack
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from socket import create_connection
from subprocess import Popen
from threading import Thread
from time import monotonic, sleep

ROUTES = {
    9000: [
        "/api/v1/health", "/api/v1/docs", "/api/v1/redoc",
        "/content/example", "/mcp", "/oauth/token",
    ],
    8000: ["/", "/api/auth/login", "/api/revalidate"],
    4000: ["/collab"],
}


class Backend(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(f"{self.server.server_port} {self.path}".encode())

    def log_message(self, *args):
        pass


def request(path):
    conn = HTTPConnection("127.0.0.1", 80, timeout=3)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


def check():
    # One worker keeps the failed probe and the next request on the same
    # upstream state. Use the actual location blocks shipped in the image.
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

        for port, paths in ROUTES.items():
            for path in paths:
                status, _ = request(path)
                if status != 502:
                    raise SystemExit(f"Expected 502 before startup on {path}, got {status}")

            server = stack.enter_context(HTTPServer(("127.0.0.1", port), Backend))
            Thread(target=server.serve_forever, daemon=True).start()
            stack.callback(server.shutdown)

            # No retries: waiting out the upstream failure timeout hides the bug.
            for path in paths:
                status, body = request(path)
                if status != 200 or body != f"{port} {path}".encode():
                    raise SystemExit(f"{path} did not reach port {port} immediately (HTTP {status})")


if __name__ == "__main__":
    check()
