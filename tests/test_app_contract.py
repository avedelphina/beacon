"""The JSON shapes the native apps decode, kept in apps/contract/ (docs/ios-app-plan.md, 3.4).

Each file is a real answer from the API, made here with fixed values. The test fails when a shape
changes (a field added, removed or changed in type) and the files were not regenerated, so a change
that could break an app is seen in the same PR. Regenerate with:

    BEACON_UPDATE_CONTRACT=1 .venv/bin/pytest tests/test_app_contract.py

and run the app's tests (apps/apple) against the new files. A change that breaks an app also raises
`api` (backend/app_devices.py).
"""

import base64
import json
import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner

from backend import auth, availability, board, chat, cron_store, inventory, mesh, opstore, secret_pipe, store, workflow
from backend.app import app
from backend.schemas import Agent, CronJob
from backend.ssh import SSHResult
from tests.conftest import make_host

CONTRACT = Path(__file__).resolve().parent.parent / "apps" / "contract"
NOW = 1_795_000_000.0


def _shape(value):
    """Keys and types, not values: ids and times differ from run to run."""
    if isinstance(value, dict):
        return {k: _shape(v) for k, v in sorted(value.items())}
    if isinstance(value, list):
        return [_shape(value[0])] if value else []
    return type(value).__name__


@pytest.fixture
def answers(fleet, fake_ssh, monkeypatch):
    monkeypatch.setattr(availability, "probe", lambda agent: (True, ""))
    fake_ssh.result = SSHResult(ok=True, returncode=0, stderr="", stdout=(
        "LoadState=loaded\nActiveState=active\nSubState=running\nMainPID=4321\nActiveEnterTimestamp=Thu 2026-11-26 08:00:00 UTC\n"))
    monkeypatch.setenv(mesh.SECRET_ENV, "contract-secret")
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(auth, "ALLOWED_EMAILS", frozenset({"tom@example.com"}))
    monkeypatch.setattr(board.mailbox, "deliver_pending", lambda agent: None)
    monkeypatch.setattr(workflow.time, "time", lambda: NOW)
    store.upsert_host(make_host("h1", terminal_node="node-1"))
    monkeypatch.setenv("BEACON_TERMINAL_URL", "https://teleport.example.com/web/cluster/c/console/node/{node}/{login}")
    store.upsert_agent(Agent.model_validate({"id": "alpha", "type": "hermes", "host": "h1", "owner": "ann@example.com",
                                             "tags": ["family-a"], "notes": "Kitchen assistant",
                                             "reach": {"endpoint": "http://alpha.test:9900", "board": True}}))
    with opstore.connect() as db:
        db.execute("INSERT INTO health_events (agent, state, detail, at) VALUES ('alpha', 'restarted', 'no answer twice', ?)", (NOW,))
    client = TestClient(app)
    payload = base64.b64encode(json.dumps({"user": {"email": "tom@example.com"}}).encode()).decode()
    client.cookies.set("session", TimestampSigner(auth.SESSION_SECRET).sign(payload.encode()).decode())
    client.headers["Origin"] = "http://testserver"
    client.post("/api/projects", json={"name": "infra", "goal": "Keys stay fresh", "done_when": "none expires"})
    card = client.post("/api/board/cards", json={"title": "Rotate the DNS key", "body": "Old key expires Friday.",
                                                 "assignee": "alpha", "project": "infra"}).json()
    client.post(f"/api/board/cards/{card['id']}/references", json={
        "provider": "gitea", "kind": "pull_request", "external_id": "42", "url": "https://git.example.com/infra/pulls/42",
        "label": "Rotate key"})
    binding = workflow.plan_binding({"rotate": "dns"})
    request = workflow.create(
        card_id=card["id"], kind="decision", requester="alpha", eligible_responder="human", capability="ask",
        clearance=2, title="Which key size?", summary="**P-256** or P-384?", options=["P-256", "P-384"], target={},
        consulted=[{"agent": "beta", "said": "P-256 is enough", "context_id": "ctx-1"}], urgent_reason="expires Friday",
        **binding)
    answers = {
        "workflow.json": client.get(f"/api/workflows/{request['id']}"),
        "workflows.json": client.get("/api/workflows", params={"state": "pending"}),
        "card.json": client.get(f"/api/board/cards/{card['id']}"),
        "version.json": client.get("/api/version"),
        "board.json": client.get("/api/board"),
        "agents.json": client.get("/api/agents"),
        "availability.json": client.get("/api/availability"),
        "health-events.json": client.get("/api/agents/alpha/health-events"),
        "status.json": client.get("/api/agents/alpha/status"),
        "logs.json": client.get("/api/agents/alpha/logs"),
        "terminal.json": client.get("/api/agents/alpha/terminal"),
        "restart-gate.json": client.post("/api/agents/alpha/restart"),
        "restart.json": client.post("/api/agents/alpha/restart?confirm=true"),
    }
    monkeypatch.setattr(secret_pipe, "names", lambda agent_id: ["db-password"])
    monkeypatch.setattr(secret_pipe, "put", lambda agent_id, name, data: f"beacon-secrets/inbox/{name}")
    monkeypatch.setattr(secret_pipe, "read", lambda agent_id, name: b"correct horse")
    monkeypatch.setattr(secret_pipe, "remove", lambda agent_id, name: None)
    answers |= {
        "secrets.json": client.get("/api/agents/alpha/secrets"),
        "secret-put.json": client.post("/api/agents/alpha/secrets", json={"name": "api-key", "value": "x", "confirm": True}),
        "secret-reveal.json": client.post("/api/agents/alpha/secrets/db-password/reveal?confirm=true"),
    }
    project_id = client.get("/api/projects").json()[0]["id"]
    client.post(f"/api/projects/{project_id}/milestones", json={"title": "New key live", "done_when": "all zones signed",
                                                               "due": "2026-12-01"})
    client.patch(f"/api/projects/{project_id}", json={"status": "Waiting for the approval",
                                                     "links": [{"url": "https://git.example.com/infra", "label": "repo"}]})
    # The other kind of project, made last: the list (clocks are frozen) keeps "infra" first.
    activity = client.post("/api/projects", json={"name": "housekeeping", "kind": "activity",
                                                  "goal": "Hosts stay patched and tidy"}).json()
    client.post(f"/api/projects/{activity['id']}/milestones", json={"title": "Disks under 80%", "done_when": "no host over 80%"})
    answers |= {
        "projects.json": client.get("/api/projects"),
        "project.json": client.get(f"/api/projects/{project_id}"),
        "project-activity.json": client.get(f"/api/projects/{activity['id']}"),
    }
    # A member gets trimmed views (backend/members.py); the app must decode those too.
    member = TestClient(app)
    member_payload = base64.b64encode(json.dumps({"user": {"email": "ann@example.com"}}).encode()).decode()
    member.cookies.set("session", TimestampSigner(auth.SESSION_SECRET).sign(member_payload.encode()).decode())
    member.headers["Origin"] = "http://testserver"
    answers |= {
        "agents-member.json": member.get("/api/agents"),
        "availability-member.json": member.get("/api/availability"),
        "status-member.json": member.get("/api/agents/alpha/status"),
        "card-member.json": member.get(f"/api/board/cards/{card['id']}"),
    }
    # Chat: ann owns alpha and talks with it; the agent's plugin answers.
    store.upsert_agent(store.get_agent("alpha").model_copy(update={
        "reach": store.get_agent("alpha").reach.model_copy(update={"chat": True})}))
    thread = member.post("/api/chat/threads", json={"agent": "alpha", "text": "Is the backup done?"}).json()
    plugin = {"Authorization": f"Bearer {mesh.token('alpha', mesh.BEACON_PEER)}", "X-Beacon-Chat-Plugin": "1.0.0",
              "X-Hermes-Version": "0.21.1"}
    chat.seen("alpha", "1.0.0", "0.21.1")
    client.post("/mesh/alpha/chat", headers=plugin,
                json={"type": "message", "chat": f"t{thread['id']}", "text": "Yes, at **02:00**.", "remote_id": "r1"})
    member.put("/api/profiles/alpha", json={"name": "Aster"})
    answers |= {
        "profiles.json": member.get("/api/profiles"),
        "chat-agents.json": member.get("/api/chat/agents"),
        "chat-threads.json": member.get("/api/chat/threads"),
        "chat-thread.json": member.get(f"/api/chat/threads/{thread['id']}"),
        "chat-sent.json": member.post(f"/api/chat/threads/{thread['id']}/messages", json={"text": "Thanks"}),
    }
    # What the agent says about its other conversations (Beacon passes it on as it comes).
    replies = {"list": {"sessions": [{"id": "s1", "source": "cli", "title": "", "preview": "Otter plans",
                                      "updated_at": NOW}], "hints": ["telegram:42"]},
               "history": {"messages": [{"role": "user", "text": "hello"}]}, "copy": {"ok": True}}
    # The agent's models, as its plugin lists them (backend/agent_models.py trims them to this shape).
    catalog = {"provider": "openrouter", "model": "anthropic/claude-sonnet-5.5",
               "providers": [{"slug": "openrouter", "name": "OpenRouter", "models": ["anthropic/claude-sonnet-5.5"],
                              "total": 340, "login": False, "tasks": True}],
               "tasks": [{"task": "vision", "name": "Vision", "about": "image/screenshot analysis",
                          "provider": "auto", "model": "", "custom": False}]}
    replies |= {"models": catalog, "set_model": {**catalog, "warning": "a paid model"}}
    real_sleep = chat.asyncio.sleep

    async def answer_then_sleep(seconds):
        for request in chat.pending_requests(store.get_agent("alpha")):
            chat.answered(store.get_agent("alpha"), request["id"], replies[request["kind"]], "")
        await real_sleep(0)

    monkeypatch.setattr(chat.asyncio, "sleep", answer_then_sleep)
    answers |= {
        "badge.json": member.get("/api/app/badge"),
        "chat-settings.json": client.put("/api/agents/alpha/chat",
                                         json={"chat": True, "chat_local": False, "chat_ids": ["telegram:1"],
                                               "chat_approvals": True, "confirm": True}),
        "chat-sessions.json": member.get("/api/chat/agents/alpha/sessions"),
        "chat-elsewhere.json": member.get("/api/chat/elsewhere"),
        "chat-history.json": member.get("/api/chat/agents/alpha/sessions/s1"),
        "chat-continued.json": member.post("/api/chat/agents/alpha/sessions/s1/continue", json={"title": "Otter plans"}),
    }
    chat.seen("alpha", "1.12.0", "1.0.8")
    answers |= {
        "agent-models.json": member.get("/api/chat/agents/alpha/models"),
        "agent-models-gate.json": member.put("/api/chat/agents/alpha/models",
                                             json={"task": "default", "provider": "openrouter", "model": "x/y"}),
        "agent-models-set.json": member.put("/api/chat/agents/alpha/models", json={
            "task": "default", "provider": "openrouter", "model": "anthropic/claude-sonnet-5.5", "confirm": True}),
    }
    client.post("/mesh/alpha/chat", headers=plugin, json={
        "type": "approval", "remote_id": "h1", "text": "rm -rf /tmp/build",
        "data": {"reason": "recursive delete", "platform": "telegram", "asked_by": "Sam", "seconds": 300}})
    answers["hermes-approvals.json"] = member.get("/api/hermes-approvals")
    client.post("/mesh/alpha/chat", headers=plugin, json={
        "type": "question", "remote_id": "q1", "text": "Stop the services?",
        "data": {"platform": "beacon", "asked_by": "", "chat": f"t{thread['id']}", "choices": ["Yes", "No"],
                 "multi": False, "seconds": 3600}})
    answers["hermes-questions.json"] = member.get("/api/hermes-questions")
    # A schedule whose last run failed, so that the run fields are pinned (the app's Schedules).
    cron_store.upsert_cron_job(CronJob(id="nightly", schedule="0 3 * * *", command={"action": "restart"},
                                       target_agent_ids=["alpha"], last_run_at="2026-11-26T08:00:00.123456+00:00",
                                       last_run_status="failed", last_run_output="=== alpha ===\nssh: timed out"))
    answers["cron-jobs.json"] = client.get("/api/cron-jobs")
    # The fleet's inventory, with a record that differs from the host, so that the populated shapes are pinned.
    # Last, so that the record's `desired` does not change what the answers above hold.
    store.upsert_agent(Agent.model_validate({**store.get_agent("alpha").model_dump(), "desired": {"hermes": "bbbbbbb", "env_keys": ["KEY"]}}))
    wanted = mesh.settings_wanted(store.get_agent("alpha"))
    inventory.record(store.get_agent("alpha"), inventory.Report(hermes="0.23.4"))  # so that there is a change to show
    inventory.record(store.get_agent("alpha"), inventory.Report(
        hermes="0.23.5", commit="a428f5344f77", runtime="systemd", active_state="active", sub_state="running",
        plugins=[inventory.Plugin(name="chat", version="1.2", status="enabled", source="git")],
        disk_free_mb=150000, disk_total_mb=200000, mem_free_mb=3000, mem_total_mb=8000,
        settings={"env:KEY": "missing"}, compared=wanted["digest"], backup_local_at=time.time() - 3600))
    answers["inventory.json"] = client.get("/api/inventory")
    answers["inventory-changes.json"] = client.get("/api/agents/alpha/inventory/changes")
    assert all(r.status_code == 200 for r in answers.values()), {k: r.text for k, r in answers.items()}
    return {k: r.json() for k, r in answers.items()}


def test_the_notification_payloads_match_what_beacon_sends():
    """What APNs delivers to the app (backend/apns.py): the app picks the category's actions and the
    request to open from these. Values matter here, not only shapes: the category names must be the
    ones the app registers."""
    from backend import apns
    sent = {
        "approve": apns.payload("alpha needs your answer", about={"workflow": 17, "clearance": 3, "kind": "approval", "card": 4}),
        "human": apns.payload("URGENT: alpha needs your answer", urgent=True,
                              about={"workflow": 18, "clearance": 4, "kind": "approval", "card": 4}),
        "open": apns.payload("alpha needs your answer", about={"workflow": 19, "clearance": 2, "kind": "decision", "card": 5}),
        "plain": apns.payload("alpha has not synced for 2 hours"),
        "secret": apns.payload("alpha has a secret for you", about={"agent": "alpha"}),
        "project": apns.payload("project infra is paused", about={"project": 3}),
        "chat": apns.payload("alpha sent you a message", about={"agent": "alpha", "thread": 5}),
        "hermes": apns.payload("alpha asks to run a command", urgent=True, about={"approval": 6}),
        "question": apns.payload("alpha has a question for you", urgent=True, about={"question": 8}),
        "cards": apns.payload("2 board cards not moving", about={"cards": [4, 7]}, badge=3),
    }
    path = CONTRACT / "apns.json"
    if os.environ.get("BEACON_UPDATE_CONTRACT"):
        path.write_text(json.dumps(sent, indent=2, sort_keys=True) + "\n")
    assert json.loads(path.read_text()) == sent, "Beacon's APNs payloads changed: regenerate apps/contract"


@pytest.mark.parametrize("name", [
    "workflow.json", "workflows.json", "card.json", "version.json", "board.json", "agents.json", "availability.json",
    "health-events.json", "status.json", "logs.json", "terminal.json", "restart-gate.json", "restart.json", "agents-member.json",
    "secrets.json", "secret-put.json", "secret-reveal.json", "projects.json", "project.json", "project-activity.json",
    "card-member.json",
    "availability-member.json", "status-member.json", "chat-agents.json", "chat-threads.json", "chat-thread.json",
    "chat-sent.json", "chat-sessions.json", "chat-elsewhere.json", "chat-history.json", "chat-continued.json", "badge.json", "chat-settings.json",
    "agent-models.json", "agent-models-gate.json", "agent-models-set.json", "profiles.json", "hermes-approvals.json",
    "hermes-questions.json", "inventory.json", "inventory-changes.json", "cron-jobs.json"])
def test_the_apps_contract_files_match_the_api(answers, name):
    path = CONTRACT / name
    if os.environ.get("BEACON_UPDATE_CONTRACT"):
        path.write_text(json.dumps(answers[name], indent=2, sort_keys=True) + "\n")
    assert path.exists(), f"{path} is missing: run with BEACON_UPDATE_CONTRACT=1"
    assert _shape(json.loads(path.read_text())) == _shape(answers[name]), (
        f"the API's answer for {name} changed shape: regenerate apps/contract (see this module's docstring)")


def test_the_tones_beacon_names_are_the_ones_the_app_ships():
    from typing import get_args

    from backend import app_devices

    tones = [t for t in get_args(app_devices.Tone) if t not in ("default", "none", "custom")]
    path = CONTRACT / "sounds.json"
    if os.environ.get("BEACON_UPDATE_CONTRACT"):
        path.write_text(json.dumps(tones, indent=2) + "\n")
    assert json.loads(path.read_text()) == tones, "Beacon's tones changed: regenerate apps/contract"
    bundled = Path(__file__).resolve().parent.parent / "apps" / "apple" / "Beacon" / "Sounds"
    assert sorted(f.stem for f in bundled.glob("*.wav")) == sorted(tones)
