"""The stdio proxy inside beacon.mcpb, run with Node against a stand-in for /board/mcp."""

import json
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

PROXY = Path(__file__).parent.parent / "backend" / "desktop_proxy.js"


class Board(BaseHTTPRequestHandler):
    def do_POST(self):
        message = json.loads(self.rfile.read(int(self.headers["content-length"])))
        if self.headers["authorization"] != "Bearer good":
            return self._answer(401, {"detail": "no"})
        if "id" not in message:
            return self._answer(202, None)
        result = {"protocolVersion": "2025-06-18"} if message["method"] == "initialize" else {
            "sent_version": self.headers["mcp-protocol-version"]}
        self._answer(200, {"jsonrpc": "2.0", "id": message["id"], "result": result})

    def _answer(self, status, body):
        data = b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


@pytest.fixture
def board():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Board)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/board/mcp"
    server.shutdown()


def _talk(url, token, *messages):
    """Send each message, reading the reply to each request before the next, as an MCP client does."""
    proxy = subprocess.Popen(["node", str(PROXY)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True,
                             env={"PATH": str(Path(shutil.which("node")).parent), "BEACON_URL": url, "BEACON_TOKEN": token})
    try:
        replies = []
        for message in messages:
            proxy.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
            proxy.stdin.flush()
            if "id" in message:
                replies.append(json.loads(proxy.stdout.readline()))
        rest, _ = proxy.communicate(timeout=30)
        assert rest == ""  # a notification gets no line
        return replies
    finally:
        proxy.kill()


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_the_proxy_forwards_with_the_token_and_reports_a_refused_one(board):
    first, listed = _talk(board, "Bearer good", {"id": 0, "method": "initialize"},
                          {"method": "notifications/initialized"}, {"id": 1, "method": "tools/list"})
    assert first["result"]["protocolVersion"] == "2025-06-18"
    assert listed["result"]["sent_version"] == "2025-06-18"

    (refused,) = _talk(board, "bad", {"id": 0, "method": "initialize"})
    assert refused["id"] == 0 and "refused the token" in refused["error"]["message"]
