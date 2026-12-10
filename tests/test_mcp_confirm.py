"""The MCP server passes confirm on to Beacon's API: the API's gate decides, so yolo mode reaches MCP callers too."""

import asyncio
import importlib.util
import pathlib

import pytest
from fastapi.testclient import TestClient

from backend import store, yolo
from backend.app import app
from backend.schemas import Agent
from backend.ssh import SSHResult
from tests.conftest import make_host

ANN = "ann@example.com"


@pytest.fixture
def mcp_server(monkeypatch):
    """mcp/server.py loaded as a module (it lives outside the package), its HTTP calls sent to the test app."""
    path = pathlib.Path(__file__).resolve().parent.parent / "mcp" / "server.py"
    monkeypatch.syspath_prepend(str(path.parent))  # its own `from auth import ...`
    spec = importlib.util.spec_from_file_location("beacon_mcp_server", path)
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    client = TestClient(app)

    async def post(path, json=None, timeout=120):
        return server._unwrap(client.post(path, json=json or {}))

    monkeypatch.setattr(server, "_post", post)
    return server


def test_mcp_restart_is_described_until_yolo_covers_it(fleet, fake_ssh, mcp_server):
    store.upsert_host(make_host("h1"))
    store.upsert_agent(Agent.model_validate({"id": "a1", "type": "hermes", "host": "h1", "owner": ANN}))
    fake_ssh.result = SSHResult(ok=True, stdout="restarted", stderr="", returncode=0)

    asked = asyncio.run(mcp_server.restart("a1"))
    assert asked["would_run"] is True and fake_ssh.calls == []

    yolo.switch(ANN, "a1", 1)
    asyncio.run(mcp_server.restart("a1"))
    assert "gateway restart" in fake_ssh.last_command
