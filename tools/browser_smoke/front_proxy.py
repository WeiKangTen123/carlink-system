"""A small stand-in for infra/nginx.conf, for the browser smoke: the browser
talks to one address, as it does in production, and this passes each
request on the way nginx does there:

    /api/<path>                      -> the api, /<path>
    /files/<path>                    -> the api, /files/<path>
    /reports/<id>/download[.xlsx]    -> the api (PDF and Excel downloads)
    everything else                  -> the dashboard (next start)

So the dashboard is built exactly as production builds it
(NEXT_PUBLIC_API_BASE_URL=/api, NEXT_PUBLIC_FILES_BASE_URL=""), the same
build CI makes. Host is passed through (the api's same-site check compares
it with Origin), with X-Real-IP / X-Forwarded-For as nginx sets them.
Standard library only; HTTP/1.0 to the browser (one request per
connection), bodies streamed through. Not production code: test only.
"""
from __future__ import annotations

import http.client
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_DOWNLOAD = re.compile(r"^/reports/[^/]+/(download|download\.xlsx)(\?.*)?$")
# Hop-by-hop headers: never passed on (RFC 9110 7.6.1).
_HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer",
        "transfer-encoding", "upgrade", "proxy-connection"}


def route(path: str, api: tuple[str, int], dashboard: tuple[str, int]) -> tuple[tuple[str, int], str]:
    """(upstream, path there) for a request path, as infra/nginx.conf routes it."""
    if path.startswith("/api/"):
        return api, path[len("/api"):]
    if path.startswith("/files/") or _DOWNLOAD.match(path):
        return api, path
    return dashboard, path


def make_handler(api: tuple[str, int], dashboard: tuple[str, int], log: list | None = None):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def log_message(self, fmt, *args):  # quiet; the smoke keeps its own record
            return

        def _proxy(self):
            upstream, path = route(self.path, api, dashboard)
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else None
            headers = {k: v for k, v in self.headers.items() if k.lower() not in _HOP}
            client_ip = self.client_address[0]
            headers["X-Real-IP"] = client_ip
            headers["X-Forwarded-For"] = client_ip
            conn = http.client.HTTPConnection(*upstream, timeout=300)
            try:
                conn.request(self.command, path, body=body, headers=headers)
                resp = conn.getresponse()
                if log is not None:
                    log.append((self.command, self.path, resp.status))
                self.send_response_only(resp.status, resp.reason)
                for k, v in resp.getheaders():
                    if k.lower() not in _HOP and k.lower() != "content-length":
                        self.send_header(k, v)
                data_len = resp.getheader("Content-Length")
                if data_len is not None:
                    self.send_header("Content-Length", data_len)
                self.send_header("Connection", "close")
                self.end_headers()
                if self.command != "HEAD":
                    while True:
                        chunk = resp.read1(65536) if hasattr(resp, "read1") else resp.read(65536)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        self.wfile.flush()
            except (ConnectionError, OSError) as exc:
                if log is not None:
                    log.append((self.command, self.path, f"proxy error: {type(exc).__name__}"))
                try:
                    self.send_error(502, "upstream unreachable")
                except OSError:
                    pass
            finally:
                conn.close()

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = _proxy

    return Handler


class _Server(ThreadingHTTPServer):
    # A browser opens many connections at once (HTTP/1.0 here: one request
    # each); the standard library's backlog of 5 refused some on Windows.
    request_queue_size = 128
    daemon_threads = True


class FrontProxy:
    """The proxy on (host, port), serving in a daemon thread."""

    def __init__(self, host: str, port: int, api: tuple[str, int], dashboard: tuple[str, int]):
        self.log: list = []
        self.server = _Server((host, port), make_handler(api, dashboard, self.log))
        self.thread = threading.Thread(target=self.server.serve_forever, name="front-proxy", daemon=True)

    def start(self) -> "FrontProxy":
        self.thread.start()
        return self

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
