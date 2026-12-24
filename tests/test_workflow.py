"""Typed workflow request records and gates."""

import sqlite3
import time

import pytest

from backend import auth, board, opstore, store, workflow
from backend.schemas import Agent, Host
from backend.ssh import SSHResult


@pytest.fixture(autouse=True)
def _people(fleet, monkeypatch):
    """A request can only be addressed to someone who exists: an operator, or an
    agent. Most tests here address `reviewer@example.com` and `agent-b`."""
    monkeypatch.setattr(auth, "ALLOWED_EMAILS", frozenset({"reviewer@example.com"}))
    if not any(h.id == "wf-host" for h in store.list_hosts()):
        store.upsert_host(Host.model_validate({"id": "wf-host", "address": "10.0.0.9",
                                               "ssh": {"user": "u", "key": "/k"}}))
    store.upsert_agent(Agent.model_validate({"id": "agent-b", "type": "hermes", "host": "wf-host"}))


def _card():
    return board.create_card("beacon", "Push config")


def _binding():
    return workflow.plan_binding({"capability": "push_config", "target": {"agent_id": "a1"}, "desired": {"config": {"agent": {"max_turns": 42}}}})


def test_existing_operational_database_gets_workflow_tables(tmp_path, monkeypatch):
    state = tmp_path / "old-state"  # not the fixture's own state dir, which already exists
    state.mkdir()
    db_path = state / "beacon.db"
    with sqlite3.connect(db_path) as db:
        db.executescript("""
            CREATE TABLE cards (id INTEGER PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL,
                project TEXT, assignee TEXT, state TEXT NOT NULL, created_by TEXT NOT NULL,
                created_at REAL NOT NULL, updated_at REAL NOT NULL);
            CREATE TABLE card_events (id INTEGER PRIMARY KEY, card_id INTEGER NOT NULL,
                author TEXT NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL, context_id TEXT, created_at REAL NOT NULL);
        """)
    monkeypatch.setattr(opstore, "STATE_DIR", state)

    with opstore.connect() as db:
        tables = {row["name"] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"cards", "card_events", "workflow_requests", "workflow_events"} <= tables


def test_create_list_get_and_respond_records_history():
    card = _card()
    binding = _binding()
    request = workflow.create(
        card_id=card["id"], kind="review", requester="agent-a", eligible_responder="reviewer@example.com",
        capability="push_config", clearance=3, title="Review config", summary="Review the exact config plan",
        options=[], target={"agent_id": "a1"}, **binding,
    )
    assert request["state"] == "pending"
    assert workflow.list_requests(card_id=card["id"])[0]["id"] == request["id"]

    responded = workflow.respond(
        request["id"], actor="reviewer@example.com", human=True, action="approved", response={"note": "looks good"}, **binding,
    )
    assert responded["state"] == "approved"
    assert [event["kind"] for event in responded["events"]] == ["created", "responded"]
    assert responded["events"][-1]["payload"]["action"] == "approved"


def test_unauthorized_responder_is_rejected():
    request = workflow.create(
        card_id=_card()["id"], kind="approval", requester="beacon", eligible_responder="human",
        capability="set_policy", clearance=4, title="Approve policy", summary="Approve policy change",
        options=[], target={"scope": "fleet"}, **_binding(),
    )
    try:
        workflow.respond(request["id"], actor="agent-a", human=False, action="approved", response={}, **_binding())
    except workflow.UnauthorizedResponder:
        pass
    else:
        raise AssertionError("unauthorized actor was accepted")


def test_decision_option_validation_and_choice():
    binding = _binding()
    request = workflow.create(
        card_id=_card()["id"], kind="decision", requester="beacon", eligible_responder="beacon",
        capability="push_config", clearance=2, title="Choose rollout", summary="Choose one option",
        options=["canary", "all"], target={"agent_id": "a1"}, **binding,
    )
    try:
        workflow.respond(request["id"], actor="beacon", human=True, action="choose_option", response={"option": "later"}, **binding)
    except workflow.WorkflowError as exc:
        assert "canary" in str(exc)
    else:
        raise AssertionError("invalid decision option was accepted")
    chosen = workflow.respond(request["id"], actor="beacon", human=True, action="choose_option", response={"option": "canary"}, **binding)
    assert chosen["state"] == "approved"


def test_human_sentinel_requires_browser_session_for_agent_named_human():
    binding = _binding()
    request = workflow.create(
        card_id=_card()["id"], kind="review", requester="agent-a", eligible_responder="human",
        capability="push_config", clearance=3, title="Review", summary="Exact plan",
        options=[], target={}, **binding,
    )
    with pytest.raises(workflow.UnauthorizedResponder):
        workflow.respond(request["id"], actor="human", human=False, action="approved", response={}, **binding)
    assert workflow.get(request["id"])["state"] == "pending"


def test_expiry_and_stale_plan_are_visible():
    binding = _binding()
    request = workflow.create(
        card_id=_card()["id"], kind="review", requester="beacon", eligible_responder="human",
        capability="push_config", clearance=3, title="Expired review", summary="Short-lived review",
        options=[], target={"agent_id": "a1"}, expires_at=time.time() + 0.5, **binding,
    )
    time.sleep(0.6)  # a margin that the lookups in create() cannot eat
    assert workflow.get(request["id"])["state"] == "expired"

    fresh = workflow.create(
        card_id=_card()["id"], kind="review", requester="beacon", eligible_responder="human",
        capability="push_config", clearance=3, title="Stale review", summary="Changed plan",
        options=[], target={"agent_id": "a1"}, **binding,
    )
    changed = workflow.plan_binding({"capability": "push_config", "target": {"agent_id": "a1"}, "desired": {"config": {"agent": {"max_turns": 99}}}})
    try:
        workflow.respond(fresh["id"], actor="human", human=True, action="approved", response={}, **changed)
    except workflow.StalePlan:
        pass
    else:
        raise AssertionError("changed plan was accepted")
    assert workflow.get(fresh["id"])["state"] == "pending"


def test_t3_push_config_requires_approved_exact_workflow(client, human_client, fake_ssh):
    client.put("/api/hosts/edge-01", json={
        "id": "edge-01", "address": "10.0.0.1",
        "ssh": {"user": "deploy", "key": "~/.ssh/id", "port": 22}, "tags": [],
    })
    client.put("/api/agents/a1", json={"id": "a1", "type": "hermes", "host": "edge-01",
                                       "desired": {"config": {"agent": {"max_turns": 42}}}})
    diff = client.get("/api/agents/a1/config-diff")
    fake_ssh.calls.clear()
    binding = diff.json()["workflow"]
    card = client.post("/api/board/cards", json={"title": "Config review"}).json()
    body = {
        "kind": "review", "eligible_responder": "human", "capability": "push_config", "clearance": 3,
        "title": "Review push", "summary": "Review config", "target": binding["target"],
        "plan_revision": binding["plan_revision"], "plan_hash": binding["plan_hash"],
    }
    request = client.post(f"/api/board/cards/{card['id']}/workflows", json=body).json()
    blocked = client.post("/api/agents/a1/config-diff?confirm=true")
    assert blocked.status_code == 400 and fake_ssh.calls == []
    approved = human_client.post(f"/api/workflows/{request['id']}/respond", json={"action": "approved", "response": {}, "plan_revision": binding["plan_revision"], "plan_hash": binding["plan_hash"]})
    assert approved.status_code == 200
    fake_ssh.stream_lines = ["[beacon] done", "__BEACON_EXIT__0"]
    executed = client.post(f"/api/agents/a1/config-diff?confirm=true&workflow_request_id={request['id']}")
    assert executed.status_code == 200 and "done" in executed.text
    assert workflow.get(request["id"])["state"] == "executed"


def test_t4_and_t5_workflow_responses_are_human_only(mcp_client, fake_ssh):
    for clearance, kind, capability in ((4, "approval", "set_policy"), (5, "approval", "decommission")):
        request = workflow.create(
            card_id=_card()["id"], kind=kind, requester="beacon", eligible_responder="human",
            capability=capability, clearance=clearance, title="Approval", summary="Human approval required",
            options=[], target={}, **_binding(),
        )
        response = mcp_client.post(f"/api/workflows/{request['id']}/respond", json={
            "action": "approved", "response": {}, **_binding(),
        })
        assert response.status_code == 403
        assert fake_ssh.calls == []


def test_t3_requester_cannot_self_approve():
    import pytest
    with pytest.raises(workflow.WorkflowError, match="different actors"):
        workflow.create(
            card_id=_card()["id"], kind="review", requester="beacon", eligible_responder="beacon",
            capability="push_config", clearance=3, title="Review", summary="Independent review required",
            options=[], target={}, **_binding(),
        )


def test_workflow_plan_binding_includes_host_destination(client, fake_ssh):
    client.put("/api/hosts/edge-01", json={
        "id": "edge-01", "address": "10.0.0.1",
        "ssh": {"user": "deploy", "key": "~/.ssh/id", "port": 22}, "tags": [],
    })
    client.put("/api/agents/a1", json={"id": "a1", "type": "hermes", "host": "edge-01",
                                       "desired": {"config": {"agent": {"max_turns": 42}}}})
    target = client.get("/api/agents/a1/config-diff").json()["workflow"]["target"]
    assert target["host_id"] == "edge-01" and target["host_address"] == "10.0.0.1"


def test_api_human_workflow_visibility_is_scoped(human_client):
    hidden = workflow.create(
        card_id=_card()["id"], kind="review", requester="agent-a", eligible_responder="agent-b",
        capability="push_config", clearance=3, title="Private review", summary="Agent-only",
        options=[], target={}, **_binding(),
    )
    visible = workflow.create(
        card_id=_card()["id"], kind="review", requester="agent-a", eligible_responder="human",
        capability="push_config", clearance=3, title="Human review", summary="Browser review",
        options=[], target={}, **_binding(),
    )
    listed = human_client.get("/api/workflows")
    assert listed.status_code == 200
    assert {item["id"] for item in listed.json()} == {visible["id"]}
    assert human_client.get(f"/api/workflows/{hidden['id']}").status_code == 403


def test_open_mode_without_session_cannot_self_approve_t3(client, fake_ssh):
    binding = _binding()
    request = workflow.create(
        card_id=_card()["id"], kind="review", requester="beacon", eligible_responder="human",
        capability="push_config", clearance=3, title="Review", summary="Requires a real operator", options=[], target={},
        plan_revision=binding["plan_revision"], plan_hash=binding["plan_hash"],
    )
    response = client.post(f"/api/workflows/{request['id']}/respond", json={
        "action": "approved", "response": {}, **binding,
    })
    assert response.status_code == 403


def test_t3_requester_cannot_self_approve_human_slot():
    binding = _binding()
    request = workflow.create(
        card_id=_card()["id"], kind="review", requester="requester@example.com", eligible_responder="human",
        capability="push_config", clearance=3, title="Review", summary="Independent review required",
        options=[], target={}, **binding,
    )
    import pytest
    with pytest.raises(workflow.UnauthorizedResponder):
        workflow.respond(request["id"], actor="requester@example.com", human=True, action="approved", response={}, **binding)


def test_third_actor_cannot_execute_approved_request():
    binding = _binding()
    request = workflow.create(
        card_id=_card()["id"], kind="review", requester="requester@example.com", eligible_responder="reviewer@example.com",
        capability="push_config", clearance=3, title="Review", summary="Exact plan",
        options=[], target={}, **binding,
    )
    workflow.respond(request["id"], actor="reviewer@example.com", human=False, action="approved", response={}, **binding)
    import pytest
    with pytest.raises(workflow.UnauthorizedWorkflowAccess):
        workflow.authorize(request_id=request["id"], capability="push_config", clearance=3, actor="third-party", human=False,
                           target={}, **binding)


def test_concurrent_authorize_only_claims_once():
    import concurrent.futures
    binding = _binding()
    request = workflow.create(
        card_id=_card()["id"], kind="review", requester="requester@example.com", eligible_responder="reviewer@example.com",
        capability="push_config", clearance=3, title="Review", summary="Exact plan",
        options=[], target={}, **binding,
    )
    workflow.respond(request["id"], actor="reviewer@example.com", human=False, action="approved", response={}, **binding)

    def claim():
        try:
            workflow.authorize(request_id=request["id"], capability="push_config", clearance=3, actor="requester@example.com", human=False,
                               target={}, **binding)
            return "claimed"
        except workflow.WorkflowError:
            return "blocked"

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: claim(), range(2))) == ["blocked", "claimed"]


    import pytest
    binding = _binding()
    request = workflow.create(
        card_id=_card()["id"], kind="review", requester="requester@example.com", eligible_responder="reviewer@example.com",
        capability="push_config", clearance=3, title="Review", summary="Exact plan",
        options=[], target={}, **binding,
    )
    workflow.respond(request["id"], actor="reviewer@example.com", human=False, action="approved", response={}, **binding)
    workflow.authorize(request_id=request["id"], capability="push_config", clearance=3, actor="requester@example.com", human=False,
                       target={}, **binding)
    with pytest.raises(workflow.WorkflowError, match="claimed"):
        workflow.authorize(request_id=request["id"], capability="push_config", clearance=3, actor="requester@example.com", human=False,
                           target={}, **binding)
    workflow.mark_executed(request["id"], "requester@example.com")
    assert workflow.get(request["id"])["state"] == "executed"


def test_concurrent_push_posts_run_driver_once(client, human_client, fake_ssh):
    from concurrent.futures import ThreadPoolExecutor

    client.put("/api/hosts/edge-01", json={
        "id": "edge-01", "address": "10.0.0.1",
        "ssh": {"user": "deploy", "key": "~/.ssh/id", "port": 22}, "tags": [],
    })
    client.put("/api/agents/a1", json={"id": "a1", "type": "hermes", "host": "edge-01",
                                       "desired": {"config": {"agent": {"max_turns": 42}}}})
    binding = client.get("/api/agents/a1/config-diff").json()["workflow"]
    card = client.post("/api/board/cards", json={"title": "Review"}).json()
    request = client.post(f"/api/board/cards/{card['id']}/workflows", json={
        "kind": "review", "eligible_responder": "human", "capability": "push_config", "clearance": 3,
        "title": "Review", "summary": "Review exact plan", "target": binding["target"],
        "plan_revision": binding["plan_revision"], "plan_hash": binding["plan_hash"],
    }).json()
    human_client.post(f"/api/workflows/{request['id']}/respond", json={"action": "approved", "response": {}, **binding})
    fake_ssh.stream_lines = ["done", "__BEACON_EXIT__0"]
    fake_ssh.calls.clear()
    path = f"/api/agents/a1/config-diff?confirm=true&workflow_request_id={request['id']}"
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: client.post(path), range(2)))
    assert sorted(response.status_code for response in responses) == [200, 400]
    assert len(fake_ssh.calls) == 1
    assert workflow.get(request["id"])["state"] == "executed"



def test_workflow_stream_closes_nested_iterators(monkeypatch):
    import asyncio
    from backend.routes import agent_ops as routes

    class Closable:
        def __init__(self):
            self.closed = False
        def __iter__(self):
            return self
        def __next__(self):
            if self.closed:
                raise StopIteration
            return "first"
        def close(self):
            self.closed = True

    source = Closable()
    monkeypatch.setattr(workflow, "mark_execution_outcome", lambda *args: None)
    response = routes._workflow_stream(source, 999999, "actor")
    body = response.body_iterator
    async def first_and_close():
        await body.__anext__()
        await body.aclose()

    asyncio.run(first_and_close())
    assert source.closed


def test_push_plan_binds_ssh_key_profile_and_type(client, human_client, fake_ssh):
    client.put("/api/hosts/edge-01", json={
        "id": "edge-01", "address": "10.0.0.1",
        "ssh": {"user": "deploy", "key": "~/.ssh/old", "port": 22}, "tags": [],
    })
    client.put("/api/agents/a1", json={"id": "a1", "type": "hermes", "host": "edge-01", "profile": "old-profile",
                                       "desired": {"config": {"agent": {"max_turns": 42}}}})
    old = client.get("/api/agents/a1/config-diff").json()["workflow"]
    card = client.post("/api/board/cards", json={"title": "Review"}).json()
    request = client.post(f"/api/board/cards/{card['id']}/workflows", json={
        "kind": "review", "eligible_responder": "human", "capability": "push_config", "clearance": 3,
        "title": "Review", "summary": "Review exact plan", "target": old["target"],
        "plan_revision": old["plan_revision"], "plan_hash": old["plan_hash"],
    }).json()
    human_client.post(f"/api/workflows/{request['id']}/respond", json={"action": "approved", "response": {}, **old})
    client.put("/api/hosts/edge-01", json={
        "id": "edge-01", "address": "10.0.0.1",
        "ssh": {"user": "deploy", "key": "~/.ssh/new", "port": 22}, "tags": [],
    })
    client.put("/api/agents/a1", json={"id": "a1", "type": "hermes", "host": "edge-01", "profile": "new-profile",
                                       "desired": {"config": {"agent": {"max_turns": 42}}}})
    response = client.post(f"/api/agents/a1/config-diff?confirm=true&workflow_request_id={request['id']}&plan_revision={old['plan_revision']}&plan_hash={old['plan_hash']}")
    assert response.status_code == 409
    assert workflow.get(request["id"])["state"] == "stale"


def test_caller_cannot_substitute_an_old_plan_binding(client, human_client, fake_ssh):
    client.put("/api/hosts/edge-01", json={
        "id": "edge-01", "address": "10.0.0.1",
        "ssh": {"user": "deploy", "key": "~/.ssh/id", "port": 22}, "tags": [],
    })
    client.put("/api/agents/a1", json={"id": "a1", "type": "hermes", "host": "edge-01",
                                       "desired": {"config": {"agent": {"max_turns": 42}}}})
    old = client.get("/api/agents/a1/config-diff").json()["workflow"]
    card = client.post("/api/board/cards", json={"title": "Review"}).json()
    request = client.post(f"/api/board/cards/{card['id']}/workflows", json={
        "kind": "review", "eligible_responder": "human", "capability": "push_config", "clearance": 3,
        "title": "Review", "summary": "Review exact plan", "target": old["target"],
        "plan_revision": old["plan_revision"], "plan_hash": old["plan_hash"],
    }).json()
    human_client.post(f"/api/workflows/{request['id']}/respond", json={"action": "approved", "response": {}, **old})
    fake_ssh.calls.clear()
    client.put("/api/agents/a1", json={"id": "a1", "type": "hermes", "host": "edge-01",
                                       "desired": {"config": {"agent": {"max_turns": 99}}}})
    response = client.post(f"/api/agents/a1/config-diff?confirm=true&workflow_request_id={request['id']}&plan_revision={old['plan_revision']}&plan_hash={old['plan_hash']}")
    assert response.status_code == 409 and fake_ssh.calls == []
    assert workflow.get(request["id"])["state"] == "stale"


def test_expired_response_persists_expiry_event():
    binding = _binding()
    request = workflow.create(
        card_id=_card()["id"], kind="review", requester="beacon", eligible_responder="reviewer@example.com",
        capability="push_config", clearance=3, title="Expiring review", summary="Short-lived review",
        options=[], target={"agent_id": "a1"}, expires_at=time.time() + 0.5, **binding,
    )
    time.sleep(0.6)  # a margin that the lookups in create() cannot eat
    import pytest
    with pytest.raises(workflow.WorkflowError, match="expired"):
        workflow.respond(request["id"], actor="reviewer@example.com", human=True,
                         action="approved", response={}, **binding)
    stored = workflow.get(request["id"])
    assert stored["state"] == "expired" and stored["events"][-1]["kind"] == "expired"


def test_failed_and_uncertain_execution_consume_approval(client, human_client, fake_ssh):
    client.put("/api/hosts/edge-01", json={
        "id": "edge-01", "address": "10.0.0.1",
        "ssh": {"user": "deploy", "key": "~/.ssh/id", "port": 22}, "tags": [],
    })
    client.put("/api/agents/a1", json={"id": "a1", "type": "hermes", "host": "edge-01",
                                       "desired": {"config": {"agent": {"max_turns": 42}}}})
    binding = client.get("/api/agents/a1/config-diff").json()["workflow"]
    card = client.post("/api/board/cards", json={"title": "Review"}).json()
    request = client.post(f"/api/board/cards/{card['id']}/workflows", json={
        "kind": "review", "eligible_responder": "human", "capability": "push_config", "clearance": 3,
        "title": "Review", "summary": "Review exact plan", "target": binding["target"],
        "plan_revision": binding["plan_revision"], "plan_hash": binding["plan_hash"],
    }).json()
    human_client.post(f"/api/workflows/{request['id']}/respond", json={"action": "approved", "response": {}, **binding})
    fake_ssh.stream_lines = ["failed", "__BEACON_EXIT__7"]
    response = client.post(f"/api/agents/a1/config-diff?confirm=true&workflow_request_id={request['id']}")
    assert response.status_code == 200 and workflow.get(request["id"])["state"] == "failed"

    second = workflow.create(
        card_id=card["id"], kind="review", requester="beacon", eligible_responder="human",
        capability="push_config", clearance=3, title="Review 2", summary="Review exact plan",
        options=[], target=binding["target"], plan_revision=binding["plan_revision"], plan_hash=binding["plan_hash"],
    )
    human_client.post(f"/api/workflows/{second['id']}/respond", json={"action": "approved", "response": {}, **binding})
    fake_ssh.stream_lines = ["partial"]
    response = client.post(f"/api/agents/a1/config-diff?confirm=true&workflow_request_id={second['id']}")
    assert response.status_code == 200 and workflow.get(second["id"])["state"] == "execution_uncertain"


def test_driver_stream_exception_consumes_approval(client, human_client, fake_ssh):
    client.put("/api/hosts/edge-01", json={
        "id": "edge-01", "address": "10.0.0.1",
        "ssh": {"user": "deploy", "key": "~/.ssh/id", "port": 22}, "tags": [],
    })
    client.put("/api/agents/a1", json={"id": "a1", "type": "hermes", "host": "edge-01",
                                       "desired": {"config": {"agent": {"max_turns": 42}}}})
    binding = client.get("/api/agents/a1/config-diff").json()["workflow"]
    card = client.post("/api/board/cards", json={"title": "Review"}).json()
    request = client.post(f"/api/board/cards/{card['id']}/workflows", json={
        "kind": "review", "eligible_responder": "human", "capability": "push_config", "clearance": 3,
        "title": "Review", "summary": "Review exact plan", "target": binding["target"],
        "plan_revision": binding["plan_revision"], "plan_hash": binding["plan_hash"],
    }).json()
    human_client.post(f"/api/workflows/{request['id']}/respond", json={"action": "approved", "response": {}, **binding})
    fake_ssh.stream_error = RuntimeError("driver failed before first output")
    response = client.post(f"/api/agents/a1/config-diff?confirm=true&workflow_request_id={request['id']}")
    assert response.status_code == 502
    assert workflow.get(request["id"])["state"] == "execution_uncertain"


# --- who a request can be addressed to -------------------------------------


def _ask(requester, responder, **extra):
    return workflow.create(
        card_id=_card()["id"], kind="approval", requester=requester, eligible_responder=responder,
        capability="ask", clearance=extra.pop("clearance", 2), title="Expose the dashboard", summary="On the tailnet only",
        options=[], target={}, **_binding(), **extra,
    )


def test_a_name_nobody_has_is_refused_with_advice():
    """The bug: a request addressed to a first name sat pending, answerable by no one and visible to no one."""
    for name in ("alex", "Alex", "someone@nowhere.example"):
        with pytest.raises(workflow.WorkflowError, match='Use "human"'):
            _ask("beacon", name)
    assert workflow.list_requests() == []


def test_a_person_can_be_addressed_by_email_if_an_operator_or_an_owner(monkeypatch):
    store.upsert_agent(Agent.model_validate({"id": "family-bot", "type": "hermes", "host": "wf-host",
                                             "owner": "Owner@Example.com"}))
    for email in ("reviewer@example.com", "Owner@Example.com"):
        request = _ask("beacon", email)
        assert request["eligible_responder"] == email.casefold()  # stored one way, whatever the case typed

    # The person it names sees it and answers it, whichever case their login uses.
    binding = _binding()
    mine = workflow.list_requests(actor="OWNER@example.com", human=True)
    assert [r["eligible_responder"] for r in mine] == ["owner@example.com"]
    done = workflow.respond(mine[0]["id"], actor="OWNER@example.com", human=True, action="approved",
                            response={}, **binding)
    assert done["state"] == "approved"
    # Nobody else's request is theirs.
    assert workflow.list_requests(actor="stranger@example.com", human=True) == []


def test_human_still_means_any_operator(human_client):
    request = _ask("beacon", "human")
    assert [r["id"] for r in workflow.list_requests(actor="reviewer@example.com", human=True)] == [request["id"]]


def test_an_agent_looks_up_owners_only_of_agents_it_may_reach(client, monkeypatch):
    from backend import board_mcp, mesh, policy
    for agent_id, owner in (("family-bot", "owner@example.com"), ("other-bot", "private@example.com"), ("alpha", None)):
        store.upsert_agent(Agent.model_validate({"id": agent_id, "type": "hermes", "host": "wf-host", "owner": owner,
                                                 "reach": {"endpoint": f"http://{agent_id}.test:9900"}}))
    # alpha may call family-bot only.
    monkeypatch.setattr(policy, "load", lambda: policy.parse(
        'rules:\n  - {from: [alpha], to: [family-bot]}\n'))

    assert board_mcp.owner_lookup("alpha", "family-bot") == {
        "agent": "family-bot", "owner": "owner@example.com", "ask_with": "owner@example.com"}
    assert board_mcp.owner_lookup("family-bot")["owner"] == "owner@example.com"  # its own, by default
    assert board_mcp.owner_lookup("alpha")["ask_with"] == "human"  # no owner: ask any operator
    with pytest.raises(PermissionError):
        board_mcp.owner_lookup("alpha", "other-bot")  # may not call it, so may not learn its owner
    with pytest.raises(PermissionError):
        board_mcp.owner_lookup("alpha", "no-such-agent")
    assert board_mcp.owner_lookup(mesh.BEACON_PEER, "other-bot")["owner"] == "private@example.com"


def _t3_request(**kw):
    binding = _binding()
    request = workflow.create(
        card_id=_card()["id"], kind="review", requester="agent-a", eligible_responder="reviewer@example.com",
        capability="push_config", clearance=3, title="Review config", summary="v1", options=[],
        target={"agent_id": "a1"}, **binding, **kw)
    return request, binding


def test_requester_revises_after_changes_requested_and_responder_approves():
    request, old = _t3_request()
    workflow.respond(request["id"], actor="reviewer@example.com", human=True, action="changes_requested",
                     response={"note": "max_turns too high"}, **old)
    new = workflow.plan_binding({"capability": "push_config", "target": {"agent_id": "a1"}, "v": 2})

    revised = workflow.revise(request["id"], actor="agent-a", summary="v2, max_turns lowered", **new)
    assert revised["state"] == "pending" and revised["summary"] == "v2, max_turns lowered"
    assert revised["response"] is None and revised["plan_hash"] == new["plan_hash"]
    assert [e["kind"] for e in revised["events"]] == ["created", "responded", "revised"]

    with pytest.raises(workflow.StalePlan):
        workflow.respond(request["id"], actor="reviewer@example.com", human=True, action="approved",
                         response={}, **old)
    approved = workflow.respond(request["id"], actor="reviewer@example.com", human=True, action="approved",
                                response={}, **new)
    assert approved["state"] == "approved"


def test_only_the_requester_revises_and_a_new_binding_is_needed():
    request, binding = _t3_request()
    new = workflow.plan_binding({"v": 2})
    workflow.respond(request["id"], actor="reviewer@example.com", human=True, action="changes_requested",
                     response={"note": "no"}, **binding)
    with pytest.raises(workflow.UnauthorizedWorkflowAccess):
        workflow.revise(request["id"], actor="reviewer@example.com", **new)
    with pytest.raises(workflow.WorkflowError, match="unchanged"):
        workflow.revise(request["id"], actor="agent-a", **binding)
    assert workflow.get(request["id"])["state"] == "changes_requested"


def test_question_takes_a_text_answer_not_options():
    binding = _binding()
    request = workflow.create(
        card_id=_card()["id"], kind="question", requester="beacon", eligible_responder="beacon",
        capability="ask", clearance=1, title="Which region?", summary="Tell me the region", options=[], target={}, **binding,
    )
    with pytest.raises(workflow.WorkflowError):
        workflow.create(
            card_id=_card()["id"], kind="question", requester="beacon", eligible_responder="beacon",
            capability="ask", clearance=1, title="Bad", summary="Options are not for questions", options=["a"], target={}, **binding,
        )
    with pytest.raises(workflow.WorkflowError):
        workflow.respond(request["id"], actor="beacon", human=True, action="approved", response={}, **binding)
    with pytest.raises(workflow.WorkflowError, match="needs text"):
        workflow.respond(request["id"], actor="beacon", human=True, action="answered", response={"text": " "}, **binding)
    answered = workflow.respond(request["id"], actor="beacon", human=True, action="answered",
                                response={"text": "  eu-west  "}, **binding)
    assert answered["state"] == "answered"
    assert answered["response"] == {"text": "eu-west"}
    assert workflow.list_requests(actor="beacon", include_done=False) == []


def test_question_can_be_declined_and_answer_is_only_for_questions():
    binding = _binding()
    request = workflow.create(
        card_id=_card()["id"], kind="question", requester="beacon", eligible_responder="beacon",
        capability="ask", clearance=1, title="Anything?", summary="Optional", options=[], target={}, **binding,
    )
    declined = workflow.respond(request["id"], actor="beacon", human=True, action="rejected", response={}, **binding)
    assert declined["state"] == "rejected"
    decision = workflow.create(
        card_id=_card()["id"], kind="decision", requester="beacon", eligible_responder="beacon",
        capability="ask", clearance=1, title="Pick", summary="Pick one", options=["a"], target={}, **binding,
    )
    with pytest.raises(workflow.WorkflowError, match="only question requests"):
        workflow.respond(decision["id"], actor="beacon", human=True, action="answered", response={"text": "x"}, **binding)


def test_question_cannot_be_clearance_three_without_review():
    with pytest.raises(workflow.WorkflowError):
        workflow.validate_kind_for_clearance("question", 3)
    workflow.validate_kind_for_clearance("question", 2)


def _card_history(card_id, kinds=("workflow",)):
    return [e for e in board.get_card(card_id)["events"] if e["kind"] in kinds]


def test_every_workflow_change_is_on_the_cards_history_with_actor_and_context():
    card = _card()
    binding = _binding()
    request = workflow.create(
        card_id=card["id"], kind="review", requester="beacon", eligible_responder="human",
        capability="push_config", clearance=3, title="Review the push", summary="Exact plan",
        options=[], target={}, context_id="ctx-1", **binding)
    workflow.respond(request["id"], actor="human", human=True, action="changes_requested",
                     response={"note": "add a canary"}, context_id="ctx-2", **binding)
    revised = workflow.plan_binding({"revised": True})
    workflow.revise(request["id"], actor="beacon", summary="Now with a canary", context_id="ctx-3", **revised)
    workflow.respond(request["id"], actor="human", human=True, action="approved", response={},
                     context_id="ctx-4", **revised)
    workflow.authorize(request_id=request["id"], capability="push_config", clearance=3, actor="beacon",
                       human=False, target={}, **revised)
    workflow.mark_executed(request["id"], "beacon")

    events = _card_history(card["id"])
    assert [(e["author"], e["context_id"]) for e in events] == [
        ("beacon", "ctx-1"), ("human", "ctx-2"), ("beacon", "ctx-3"), ("human", "ctx-4"), ("beacon", None), ("beacon", None)]
    label = f"workflow !{request['id']} (review) Review the push"
    assert [e["body"] for e in events] == [
        f"{label}: asked human",
        f"{label}: changes_requested: add a canary",
        f"{label}: plan revised, pending again",
        f"{label}: approved",
        f"{label}: approved -> claimed",
        f"{label}: claimed -> executed",
    ]
    assert all(e["created_at"] for e in events)
    # The detailed ledger is still the request's own history.
    assert [e["kind"] for e in workflow.get(request["id"])["events"]][:3] == ["created", "responded", "revised"]


def test_an_approval_does_not_expire():
    """expires_at is the time to answer. An approved request past it is still approved, and the
    requester can still act on it and report: agents took expiry for a closed change window."""
    binding = _binding()
    request = workflow.create(
        card_id=_card()["id"], kind="review", requester="beacon", eligible_responder="human",
        capability="push_config", clearance=3, title="Approved", summary="Short-lived",
        options=[], target={"agent_id": "a1"}, expires_at=time.time() + 0.5, **binding,
    )
    workflow.respond(request["id"], actor="human", human=True, action="approved", response={}, **binding)
    time.sleep(0.6)
    assert workflow.get(request["id"])["state"] == "approved"
    assert workflow.expire_due() == 0
    done = workflow.report(request["id"], actor="beacon", outcome="executed", note="done")
    assert done["state"] == "executed"


def test_expiry_and_a_stale_plan_reach_the_cards_history():
    card = _card()
    binding = _binding()
    request = workflow.create(
        card_id=card["id"], kind="review", requester="beacon", eligible_responder="human",
        capability="push_config", clearance=3, title="Short", summary="Short-lived",
        options=[], target={}, expires_at=time.time() + 0.5, **binding)
    time.sleep(0.6)
    workflow.get(request["id"])
    stale = workflow.create(
        card_id=card["id"], kind="review", requester="beacon", eligible_responder="human",
        capability="push_config", clearance=3, title="Stale", summary="Changed",
        options=[], target={}, **binding)
    with pytest.raises(workflow.StalePlan):
        workflow.respond(stale["id"], actor="human", human=True, action="approved", response={},
                         **workflow.plan_binding({"other": 1}))

    bodies = [e["body"] for e in _card_history(card["id"])]
    assert bodies[1].endswith(": expired without an answer")
    assert bodies[-1].endswith(": asked human")  # a refused answer changes nothing


def test_a_failed_notice_costs_neither_the_request_nor_the_card_history(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("mail server down")
    monkeypatch.setattr(workflow.notify, "workflow_created", boom)
    monkeypatch.setattr(workflow.notify, "workflow_answered", boom)
    card = _card()
    binding = _binding()

    request = workflow.create(card_id=card["id"], kind="decision", requester="beacon", eligible_responder="beacon",
                              capability="ask", clearance=1, title="Pick", summary="Pick one", options=["a"], target={}, **binding)
    answered = workflow.respond(request["id"], actor="beacon", human=True, action="choose_option",
                                response={"option": "a"}, **binding)

    assert answered["state"] == "approved"
    assert [e["body"].split(": ", 1)[1] for e in _card_history(card["id"])] == ["asked beacon", "approved: a"]


def _taker():
    store.upsert_agent(Agent.model_validate({"id": "taker", "type": "hermes", "host": "wf-host",
                                             "reach": {"endpoint": "http://taker.test:9900"}}))


def _handoff(card, responder="taker", **extra):
    binding = _binding()
    request = workflow.create(
        card_id=card["id"], kind="handoff", requester="beacon", eligible_responder=responder,
        capability="handoff", clearance=1, title="Take the migration", summary="You know the host best",
        options=[], target={}, **extra, **binding)
    return request, binding


@pytest.fixture
def quiet_notices(monkeypatch):
    """No mailbox traffic to the made-up agent."""
    monkeypatch.setattr(workflow.notify, "workflow_created", lambda *a, **k: None)
    monkeypatch.setattr(workflow.notify, "workflow_answered", lambda *a, **k: None)


def test_an_accepted_handoff_gives_the_card_to_the_agent_that_accepted_it(quiet_notices):
    _taker()
    card = board.create_card("beacon", "Migrate host", assignee=None)
    request, binding = _handoff(card, context_id="ctx-h")

    done = workflow.respond(request["id"], actor="taker", human=False, action="approved",
                            response={"note": "on it"}, context_id="ctx-h2", **binding)

    assert done["state"] == "approved"
    assert board.get_card(card["id"])["assignee"] == "taker"
    assign, = _card_history(card["id"], ("assign",))
    assert assign["author"] == "taker" and assign["context_id"] == "ctx-h2"
    assert assign["body"] == f"- -> taker (handoff !{request['id']} accepted)"
    assert _card_history(card["id"])[-1]["body"].endswith("approved: on it")


def test_a_declined_handoff_or_one_to_a_person_changes_nothing(quiet_notices):
    _taker()
    card = board.create_card("beacon", "Migrate host")
    declined, binding = _handoff(card)
    workflow.respond(declined["id"], actor="taker", human=False, action="rejected", response={"note": "no capacity"}, **binding)
    to_human, binding = _handoff(card, responder="human")
    workflow.respond(to_human["id"], actor="human", human=True, action="approved", response={}, **binding)

    assert board.get_card(card["id"])["assignee"] is None
    assert _card_history(card["id"], ("assign",)) == []
    assert workflow.get(declined["id"])["state"] == "rejected"


def test_handoff_rules_are_fixed(quiet_notices):
    _taker()
    card = board.create_card("beacon", "Migrate host")
    binding = _binding()
    with pytest.raises(workflow.WorkflowError, match="no options"):
        workflow.create(card_id=card["id"], kind="handoff", requester="beacon", eligible_responder="taker",
                        capability="handoff", clearance=1, title="T", summary="S", options=["x"], target={}, **binding)
    with pytest.raises(workflow.WorkflowError):  # CL3 and above need a review or an approval
        workflow.create(card_id=card["id"], kind="handoff", requester="beacon", eligible_responder="taker",
                        capability="handoff", clearance=3, title="T", summary="S", options=[], target={}, **binding)
    request, binding = _handoff(card)
    for action in ("choose_option", "answered"):
        with pytest.raises(workflow.WorkflowError):
            workflow.respond(request["id"], actor="taker", human=False, action=action, response={"text": "x"}, **binding)
    workflow.respond(request["id"], actor="taker", human=False, action="changes_requested", response={"note": "which host?"}, **binding)
    with pytest.raises(workflow.WorkflowError):  # a second answer on a request that is no longer pending
        workflow.respond(request["id"], actor="taker", human=False, action="approved", response={}, **binding)
    assert board.get_card(card["id"])["assignee"] is None


def _new_request(card, **over):
    fields = dict(card_id=card["id"], kind="approval", requester="agent-a", eligible_responder="human",
                  capability="deploy", clearance=4, title="Upgrade", summary="Upgrade the service", options=None,
                  target={}, **workflow.plan_binding({"v": 1}))
    return workflow.create(**{**fields, **over})


def _yes(request, **over):
    return workflow.respond(request["id"], actor="human", human=True, action="approved", response={},
                            **{"plan_revision": request["plan_revision"], "plan_hash": request["plan_hash"], **over})


def test_a_pending_request_is_updated_and_an_answer_to_the_old_text_is_refused():
    request = _new_request(_card())
    new = workflow.revise(request["id"], actor="agent-a", summary="Upgrade, then check", **workflow.plan_binding({"v": 2}))
    assert new["state"] == "pending" and new["id"] == request["id"]
    with pytest.raises(workflow.StalePlan):
        _yes(request)
    # An old binding cannot come back for a new text.
    with pytest.raises(workflow.WorkflowError, match="used before"):
        workflow.revise(request["id"], actor="agent-a", summary="Something else", **workflow.plan_binding({"v": 1}))
    assert _yes(new)["state"] == "approved"
    with pytest.raises(workflow.WorkflowError, match="replaces"):
        workflow.revise(request["id"], actor="agent-a", **workflow.plan_binding({"v": 3}))


def test_what_a_lock_screen_can_approve_does_not_change_under_the_person(monkeypatch):
    monkeypatch.setattr(workflow.notify, "_people_to_ask", lambda request: {"ann@example.com"})
    request = _new_request(_card(), clearance=2)
    with pytest.raises(workflow.WorkflowError, match="lock screen"):
        workflow.revise(request["id"], actor="agent-a", **workflow.plan_binding({"v": 2}))


def test_the_requester_withdraws_even_an_approval():
    request = _new_request(_card())
    _yes(request)
    with pytest.raises(workflow.UnauthorizedWorkflowAccess):
        workflow.withdraw(request["id"], actor="agent-b", reason="no")
    assert workflow.withdraw(request["id"], actor="agent-a", reason="main moved")["state"] == "withdrawn"
    with pytest.raises(workflow.WorkflowError, match="nothing to withdraw"):
        workflow.withdraw(request["id"], actor="agent-a", reason="again")


def test_the_requester_reports_the_outcome_of_an_approval():
    card = _card()
    request = _new_request(card)
    link = [{"url": "https://git.example.com/pr/1", "label": "PR"}]
    with pytest.raises(workflow.WorkflowError, match="not approved"):
        workflow.report(request["id"], actor="agent-a", outcome="executed", note="done")
    _yes(request)
    with pytest.raises(ValueError):
        workflow.report(request["id"], actor="agent-a", outcome="executed", note="done",
                        links=[{"url": "javascript:alert(1)"}])
    done = workflow.report(request["id"], actor="agent-a", outcome="executed", note="merged", links=link)
    assert done["state"] == "executed" and done["report"]["by"] == "agent-a"
    assert "not checked by Beacon" in _card_history(card["id"])[-1]["body"]


def test_a_replacement_withdraws_the_old_request_and_names_it():
    card = _card()
    old = _new_request(card)
    _yes(old)
    board.update_card("beacon", card["id"], state="blocked", blocked_reason="waiting", waiting_on="ci")
    with opstore.connect() as db:
        db.execute("UPDATE cards SET waiting_on = ? WHERE id = ?", (f"workflow:{old['id']}", card["id"]))
    with pytest.raises(workflow.UnauthorizedWorkflowAccess):
        _new_request(card, requester="agent-b", replaces=old["id"])
    with pytest.raises(workflow.WorkflowError, match="another card"):
        _new_request(_card(), replaces=old["id"])
    new = _new_request(card, replaces=old["id"])
    assert new["replaces_id"] == old["id"] and new["state"] == "pending"
    assert workflow.get(old["id"])["state"] == "withdrawn"
    assert board.get_card(card["id"])["waiting_on"] == f"workflow:{new['id']}"


def test_an_enrollment_request_is_not_rewritten():
    request = _new_request(_card(), capability="enroll")
    with pytest.raises(workflow.WorkflowError, match="enroll_request"):
        workflow.revise(request["id"], actor="agent-a", **workflow.plan_binding({"v": 2}))


def test_a_list_looks_up_its_caller_once_however_long_it_is(monkeypatch):
    for _ in range(3):
        workflow.create(card_id=_card()["id"], kind="approval", requester="agent-a", eligible_responder="human",
                        capability="push_config", clearance=4, title="Push", summary="Exact plan", options=[],
                        target={}, **_binding())
    asked = []
    real = workflow._delegate
    monkeypatch.setattr(workflow, "_delegate", lambda actor: asked.append(actor) or real(actor))
    assert len(workflow.list_requests(actor="reviewer@example.com", human=True)) == 3
    assert len(asked) == 2  # once to choose the rows, once to annotate them


def test_what_is_fetched_is_compressed_and_what_is_posted_is_not(client):
    fetched = client.get("/app.js", headers={"Accept-Encoding": "gzip"})
    assert fetched.headers["content-encoding"] == "gzip" and "function" in fetched.text
    assert "content-encoding" not in client.get("/app.js", headers={"Accept-Encoding": "identity"}).headers
    posted = client.post("/api/board/cards", json={"title": "Long", "body": "line\n" * 1000},
                         headers={"Accept-Encoding": "gzip"})
    assert posted.status_code == 200, posted.text
    assert len(posted.content) > 1000 and "content-encoding" not in posted.headers
