"""Transport behaviour provided by the vendored httpclient."""

from __future__ import annotations

import http.server
import threading

import pytest

from llm_comply import http as lc_http
from llm_comply._vendor.httpclient import ResponseTooLargeError


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        body = b'{"pad":"' + b"x" * 4096 + b'"}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def server():
    srv = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/"
    srv.shutdown()
    lc_http.close_client()


def test_standard_request_returns_body(server):
    status, data, _ = lc_http._standard_request(server, {}, {}, 5.0)
    assert status == 200
    assert len(data["pad"]) == 4096


def test_standard_request_caps_body(server, monkeypatch):
    monkeypatch.setattr(lc_http, "MAX_RESPONSE_BYTES", 1024)
    with pytest.raises(ResponseTooLargeError):
        lc_http._standard_request(server, {}, {}, 5.0)
