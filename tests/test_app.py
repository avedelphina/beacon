"""FastAPI TestClient tests — the confirm-gate as callers actually see it
(a plain HTTP client, not a call into backend.drivers.hermes directly), plus
CRUD and error handling. Same fleet/fake_ssh fixtures as the driver tests,
so nothing here touches a real filesystem path outside tmp_path or a real
network.
"""

import pytest

from backend.ssh import SSHResult


@pytest.fixture
def host_and_agent(client):
    client.put("/api/hosts/edge-01", json={
        "id": "edge-01", "address": "10.0.0.1",
        "ssh": {"user": "deploy", "key": "~/.ssh/id_ed25519", "port": 22}, "tags": [],
    })
    client.put("/api/agents/a1", json={"id": "a1", "type": "hermes", "host": "edge-01", "desired": {}})
    return "a1"


# ---------------------------------------------------------------------------
# Host / agent CRUD
# ---------------------------------------------------------------------------


def test_host_crud(client):
    r = client.put("/api/hosts/edge-01", json={
        "id": "edge-01", "address": "10.0.0.1",
        "ssh": {"user": "deploy", "key": "~/.ssh/id", "port": 22}, "tags": ["prod"],
    })
    assert r.status_code == 200

    r = client.get("/api/hosts/edge-01")
    assert r.status_code == 200
    assert r.json()["address"] == "10.0.0.1"

    r = client.get("/api/hosts")
    assert len(r.json()) == 1

    r = client.delete("/api/hosts/edge-01")
    assert r.status_code == 200
    assert client.get("/api/hosts/edge-01").status_code == 404


def test_host_put_id_mismatch_returns_400(client):
    r = client.put("/api/hosts/edge-01", json={
        "id": "different-id", "address": "10.0.0.1",
        "ssh": {"user": "deploy", "key": "~/.ssh/id", "port": 22}, "tags": [],
    })
    assert r.status_code == 400


def test_host_bad_ssh_config_returns_422(client):
    # Both key and config_file set — Pydantic validation, caught before
    # store.py ever sees it.
    r = client.put("/api/hosts/edge-01", json={
        "id": "edge-01", "address": "10.0.0.1",
        "ssh": {"user": "deploy", "key": "~/.ssh/id", "config_file": "/tbot/ssh_config", "port": 22}, "tags": [],
    })
    assert r.status_code == 422


def test_agent_requires_existing_host(client):
    r = client.put("/api/agents/a1", json={"id": "a1", "type": "hermes", "host": "no-such-host", "desired": {}})
    assert r.status_code == 404


def test_agent_crud(client, host_and_agent):
    r = client.get("/api/agents/a1")
    assert r.status_code == 200
    assert r.json()["host"] == "edge-01"

    r = client.delete("/api/agents/a1")
    assert r.status_code == 200
    assert client.get("/api/agents/a1").status_code == 404


def test_get_missing_agent_returns_404(client):
    assert client.get("/api/agents/nope").status_code == 404


# ---------------------------------------------------------------------------
# Clearance registry endpoint
# ---------------------------------------------------------------------------


def test_clearances_endpoint(client):
    r = client.get("/api/clearances")
    assert r.status_code == 200
    body = r.json()
    assert body["status"]["clearance"] == "CL0"
    assert body["decommission"]["clearance"] == "CL4"


# ---------------------------------------------------------------------------
# Confirm-gate: the whole point of this branch — a plain HTTP call must be
# gated exactly like an MCP client always was, not just the SDK client.
# ---------------------------------------------------------------------------


def test_restart_without_confirm_does_not_touch_ssh(client, host_and_agent, fake_ssh):
    r = client.post("/api/agents/a1/restart")
    assert r.status_code == 200
    body = r.json()
    assert body["would_run"] is True
    assert body["clearance"] == "CL2"
    assert fake_ssh.calls == []  # the whole point: nothing ran


def test_restart_with_confirm_runs(client, host_and_agent, fake_ssh):
    fake_ssh.result = SSHResult(ok=True, stdout="restarted", stderr="", returncode=0)
    r = client.post("/api/agents/a1/restart?confirm=true")
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert len(fake_ssh.calls) == 1


def test_version_endpoint(client):
    from backend.app import VERSION
    from backend.app_devices import API
    assert client.get("/api/version").json() == {"version": VERSION, "api": API}


def test_restart_interrupt_is_its_own_cl3_gate(client, host_and_agent, fake_ssh):
    r = client.post("/api/agents/a1/restart/interrupt")
    assert r.json()["would_run"] is True and r.json()["clearance"] == "CL3"
    assert fake_ssh.calls == []
    fake_ssh.result = SSHResult(ok=True, stdout="", stderr="", returncode=0)
    assert client.post("/api/agents/a1/restart/interrupt?confirm=true").json()["ok"] is True
    assert "gateway restart --yes" in fake_ssh.last_command


def test_restart_agent_gate_and_run(client, host_and_agent, fake_ssh):
    r = client.post("/api/agents/a1/restart-agent")
    assert r.json()["would_run"] is True and r.json()["clearance"] == "CL3"
    assert fake_ssh.calls == []
    fake_ssh.result = SSHResult(ok=True, stdout="", stderr="", returncode=0)
    assert client.post("/api/agents/a1/restart-agent?confirm=true").json()["ok"] is True
    assert "systemctl --user restart" in fake_ssh.last_command


def test_deploy_without_confirm_does_not_touch_ssh(client, host_and_agent, fake_ssh):
    r = client.post("/api/agents/a1/deploy")
    assert r.status_code == 200
    assert r.json()["would_run"] is True
    assert fake_ssh.calls == []


def test_deploy_with_confirm_runs(client, host_and_agent, fake_ssh):
    fake_ssh.stream_lines = ["[beacon] done", "__BEACON_EXIT__0"]
    r = client.post("/api/agents/a1/deploy?confirm=true")
    assert r.status_code == 200
    assert "[beacon] done" in r.text
    assert len(fake_ssh.calls) == 1


def test_streamed_operation_ends_with_a_plain_outcome_and_hides_the_exit_marker(client, host_and_agent, fake_ssh):
    """The response is 200 whatever the remote command did, so the last line says how it ended."""
    for lines, expected in (
        (["[beacon] done", "__BEACON_EXIT__0"], "✓ succeeded (exit 0)"),
        (["[beacon] boom", "__BEACON_EXIT__3"], "✗ failed (exit 3)"),
        (["[beacon] hung", "__BEACON_EXIT__none"], "✗ did not finish"),
    ):
        fake_ssh.stream_lines = lines
        text = client.post("/api/agents/a1/deploy?confirm=true").text
        assert "__BEACON_EXIT__" not in text
        assert text.rstrip("\n").splitlines()[-1].startswith("[beacon] " + expected)


def test_decommission_without_confirm_does_not_touch_ssh(client, host_and_agent, fake_ssh):
    r = client.post("/api/agents/a1/decommission", json={})
    assert r.status_code == 200
    body = r.json()
    assert body["would_run"] is True
    assert body["clearance"] == "CL4"
    assert fake_ssh.calls == []


def test_decommission_purge_without_confirm_shows_t5(client, host_and_agent, fake_ssh):
    r = client.post("/api/agents/a1/decommission", json={"purge": True})
    assert r.json()["clearance"] == "CL5"
    assert fake_ssh.calls == []


def test_decommission_with_confirm_runs_and_archives(client, host_and_agent, fake_ssh):
    fake_ssh.stream_lines = ["[beacon] done", "__BEACON_EXIT__0"]
    r = client.post("/api/agents/a1/decommission", json={"confirm": True})
    assert r.status_code == 200
    assert "archived" in r.text
    assert client.get("/api/agents/a1").status_code == 404  # archived out of the live fleet


def test_decommission_with_failed_remote_step_leaves_record_in_place(client, fake_ssh):
    client.put("/api/hosts/edge-01", json={
        "id": "edge-01", "address": "10.0.0.1",
        "ssh": {"user": "deploy", "key": "~/.ssh/id_ed25519", "port": 22}, "tags": [],
    })
    client.put("/api/agents/a1", json={
        "id": "a1", "type": "hermes", "host": "edge-01", "desired": {"os_user": "hermes-svc"},
    })
    fake_ssh.stream_lines = ["userdel: user still has running processes", "__BEACON_EXIT__1"]

    r = client.post("/api/agents/a1/decommission", json={"confirm": True, "remove_user": True})

    assert r.status_code == 200
    assert "nothing archived" in r.text
    assert client.get("/api/agents/a1").status_code == 200


def test_apply_fix_without_confirm_does_not_touch_ssh(client, host_and_agent, fake_ssh):
    r = client.post("/api/agents/a1/reconcile", json={"fix": "start"})
    assert r.status_code == 200
    assert r.json()["would_run"] is True
    assert fake_ssh.calls == []


def test_apply_fix_with_confirm_runs(client, host_and_agent, fake_ssh):
    # What Reconcile finds now: installed but stopped, so it offers "start".
    fake_ssh.result = SSHResult(ok=True, stderr="", returncode=0, stdout=(
        "HERMES_PRESENT=yes\nPROFILE_DIR=yes\nLoadState=loaded\nActiveState=inactive\nSubState=dead\nLINGER=yes"))
    r = client.post("/api/agents/a1/reconcile", json={"fix": "start", "confirm": True})
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_apply_fix_refuses_what_reconcile_does_not_offer(client, host_and_agent, fake_ssh):
    fake_ssh.result = SSHResult(ok=False, stdout="", stderr="Failed to connect to bus", returncode=1)
    r = client.post("/api/agents/a1/reconcile", json={"fix": "install-and-start", "confirm": True})
    assert r.status_code == 400
    assert "Nothing was changed" in r.json()["detail"]
    assert not any("gateway install" in call for call in fake_ssh.calls)


def test_push_config_without_confirm_does_not_touch_ssh(client, fake_ssh):
    client.put("/api/hosts/edge-01", json={
        "id": "edge-01", "address": "10.0.0.1",
        "ssh": {"user": "deploy", "key": "~/.ssh/id", "port": 22}, "tags": [],
    })
    client.put("/api/agents/a1", json={"id": "a1", "type": "hermes", "host": "edge-01", "desired": {"config": {"agent": {"max_turns": 42}}}})

    r = client.post("/api/agents/a1/config-diff")
    assert r.status_code == 200
    assert r.json()["would_run"] is True
    assert fake_ssh.calls == []


def test_update_plugin_without_confirm_does_not_touch_ssh(client, host_and_agent, fake_ssh):
    r = client.post("/api/agents/a1/plugins/deltachat-platform/update")
    assert r.status_code == 200
    assert r.json()["would_run"] is True
    assert fake_ssh.calls == []


def test_update_agent_without_confirm_does_not_touch_ssh(client, host_and_agent, fake_ssh):
    r = client.post("/api/agents/a1/update")
    assert r.status_code == 200
    assert r.json()["would_run"] is True
    assert fake_ssh.calls == []


# ---------------------------------------------------------------------------
# Read-only endpoints stay ungated
# ---------------------------------------------------------------------------


def test_status_never_gated(client, host_and_agent, fake_ssh):
    fake_ssh.result = SSHResult(ok=True, stdout="ActiveState=active\nSubState=running\nMainPID=1\nLoadState=loaded", stderr="", returncode=0)
    r = client.get("/api/agents/a1/status")
    assert r.status_code == 200
    assert r.json()["state"] == "active"


def test_reconcile_check_never_gated(client, host_and_agent, fake_ssh):
    fake_ssh.result = SSHResult(ok=False, stdout="", stderr="", returncode=None)
    r = client.get("/api/agents/a1/reconcile")
    assert r.status_code == 200
    assert r.json()[0]["id"] == "unreachable"


# ---------------------------------------------------------------------------
# MCP bearer credentials are service credentials, not human approval.
# ---------------------------------------------------------------------------


def test_mcp_bearer_can_still_run_t2_restart(mcp_client, fake_ssh):
    # Ensure the restriction is not accidentally applied to ordinary CL2 work.
    mcp_client.put("/api/hosts/edge-01", json={
        "id": "edge-01", "address": "10.0.0.1",
        "ssh": {"user": "deploy", "key": "~/.ssh/id_ed25519", "port": 22}, "tags": [],
    })
    mcp_client.put("/api/agents/a1", json={"id": "a1", "type": "hermes", "host": "edge-01", "desired": {}})
    fake_ssh.result = SSHResult(ok=True, stdout="restarted", stderr="", returncode=0)

    r = mcp_client.post("/api/agents/a1/restart?confirm=true")

    assert r.status_code == 200
    assert len(fake_ssh.calls) == 1


@pytest.mark.parametrize(
    ("path", "payload", "clearance"),
    [
        ("/api/agents/a1/update?confirm=true", None, "CL4"),
        ("/api/agents/a1/decommission", {"purge": True, "confirm": True}, "CL5"),
    ],
)
def test_mcp_bearer_cannot_execute_human_only_actions(mcp_client, fake_ssh, path, payload, clearance):
    mcp_client.put("/api/hosts/edge-01", json={
        "id": "edge-01", "address": "10.0.0.1",
        "ssh": {"user": "deploy", "key": "~/.ssh/id_ed25519", "port": 22}, "tags": [],
    })
    mcp_client.put("/api/agents/a1", json={"id": "a1", "type": "hermes", "host": "edge-01", "desired": {}})

    r = mcp_client.post(path, json=payload)

    assert r.status_code == 403
    assert clearance in r.json()["detail"]
    assert fake_ssh.calls == []


def test_the_page_and_the_api_are_revalidated_not_reused_blindly(client):
    """An upgrade must not leave a browser running an old app.js beside a new index.html."""
    for path in ("/", "/app.js", "/styles.css", "/api/version"):
        assert client.get(path).headers["cache-control"] == "no-cache", path
    assert client.get("/app.js").headers["etag"]  # so revalidating is a cheap 304


def test_deleting_a_host_that_agents_use_answers_409_naming_them(client, host_and_agent):
    refused = client.delete("/api/hosts/edge-01")
    assert refused.status_code == 409 and "a1" in refused.json()["detail"]
    assert client.delete("/api/agents/a1").status_code == 200
    assert client.delete("/api/hosts/edge-01").status_code == 200
