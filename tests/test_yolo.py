"""Yolo mode (backend/yolo.py): an owner's yes in advance. What matters most is what it must not answer."""

from backend import audit, board, chat, onboarding, opstore, store, workflow, yolo
from backend.ssh import SSHResult
from tests.test_app_devices import ANN, TOM, logged_in, secured  # noqa: F401 (fixture)
from tests.test_chat import browser
from tests.test_hermes_approvals import ask, held, listed, poll  # noqa: F401 (fixture)


def switch(client, hours, email=ANN, agent="annsbot"):
    return client.put(f"/api/agents/{agent}/yolo", json={"hours": hours}, headers=browser(client, email))


def request(clearance=4, to="human", kind=None, capability="deploy", options=None):
    card = board.create_card("beacon", "Roll it out", assignee="annsbot")["id"]
    kind = kind or ("approval" if clearance >= 4 else "review")
    return workflow.create(card_id=card, kind=kind, requester="annsbot", eligible_responder=to, capability=capability,
                           clearance=clearance, title="Next step", summary="Do the next step", options=options,
                           target=None, plan_revision="1", plan_hash="h")


def test_only_the_owner_switches_it_on_and_an_operator_may_only_switch_it_off(held):
    assert switch(held, 4, TOM).status_code == 403
    assert held.put("/api/agents/annsbot/yolo", json={"hours": 1},
                    headers={"Authorization": "Bearer mcp-secret"}).status_code == 403
    assert switch(held, 3).status_code == 400
    assert switch(held, 4).json()["until"] > 0
    assert list(held.get("/api/yolo", headers=browser(held, TOM)).json()) == ["annsbot"]
    assert switch(held, 0, TOM).json() == {"until": None} and yolo.active() == {}
    assert [a["detail"] for a in audit.recent() if a["capability"] == "set_yolo"] == ["yolo mode off", "yolo mode on for 4 h"]


def test_from_a_phone_switching_it_on_takes_face_id(held):
    phone = logged_in(held, email=ANN)
    auth = {"Authorization": f"Bearer {phone.token}"}
    assert held.put("/api/agents/annsbot/yolo", json={"hours": 1}, headers=auth).status_code == 403
    assert held.put("/api/agents/annsbot/yolo", json={"hours": 0}, headers=auth).status_code == 200


def test_a_held_command_is_approved_once_without_asking_anyone(held):
    switch(held, 1)
    assert ask(held).status_code == 200
    assert held.told == [] and listed(held).json()[0]["state"] == "answering"
    assert poll(held)["approvals"] == [{"request_id": "h1", "choice": "once"}]
    assert [a["via"] for a in audit.recent() if a["capability"] == "answer_hermes_approval"] == ["yolo"]
    switch(held, 0)
    ask(held, "h2")
    assert len(held.told) == 1 and poll(held)["approvals"] == []


def test_it_leaves_a_command_it_cannot_vouch_for(held):
    switch(held, 1)
    ask(held, "long", "x" * 9000)                              # too long to be shown whole
    ask(held, "guest", platform="beacon", chat="g7")           # a guest's conversation
    with opstore.connect() as db:                              # the operator may help: a Beacon chat may be theirs
        db.execute("INSERT INTO chat_help (agent, owner, until) VALUES ('annsbot', ?, 9e12)", (ANN,))
    ask(held, "helped", platform="beacon")
    assert poll(held)["approvals"] == []
    ask(held, "own", platform="telegram")
    assert [a["request_id"] for a in poll(held)["approvals"]] == ["own"]


def test_requests_up_to_cl4_that_the_owner_could_answer_are_approved(held):
    assert request()["state"] == "pending"                     # off
    switch(held, 24)
    done = request()
    assert (done["state"], done["answered_by"], done["on_behalf_of"]) == ("approved", "yolo", ANN)
    assert "yolo mode" in done["response"]["note"]
    assert request(clearance=2, to=ANN, kind="approval")["state"] == "approved"
    assert [a["via"] for a in audit.recent() if a["capability"] == "answer_workflow_by_yolo"] == ["yolo", "yolo"]


def test_requests_it_must_not_answer_wait(held):
    switch(held, 24)
    assert request(clearance=5)["state"] == "pending"
    assert request(clearance=3)["state"] == "pending"          # "human", and this owner is not an operator
    assert request(clearance=2, to=TOM, kind="approval")["state"] == "pending"      # another person's
    assert request(clearance=2, kind="decision", options=["a", "b"], to=ANN)["state"] == "pending"
    assert request(capability=onboarding.CAPABILITY)["state"] == "pending"          # Beacon would carry it out
    agent = store.get_agent("annsbot")
    store.upsert_agent(agent.model_copy(update={"owner": TOM}))                     # a new owner said nothing
    assert yolo.active() == {} and request()["state"] == "pending"


def test_a_plan_changed_while_it_is_on_is_approved_and_one_already_waiting_is_left(held):
    waiting = request()
    switch(held, 1)
    assert workflow.get(waiting["id"])["state"] == "pending"   # asked before the switch: still theirs to read
    changed = workflow.revise(waiting["id"], actor="annsbot", plan_revision="2", plan_hash="h2", summary="Do it otherwise")
    assert (changed["state"], changed["answered_by"]) == ("approved", "yolo")


def test_everyday_actions_run_without_confirm_while_it_is_on(held, fake_ssh):
    fake_ssh.result = SSHResult(ok=True, stdout="restarted", stderr="", returncode=0)
    assert held.post("/api/agents/annsbot/restart", headers=browser(held, ANN)).json()["would_run"] is True
    assert fake_ssh.calls == []                                # off: asked, nothing run
    switch(held, 1)
    assert held.post("/api/agents/annsbot/restart", headers=browser(held, ANN)).status_code == 200
    assert "gateway restart" in fake_ssh.last_command
    done = [a for a in audit.recent() if a["capability"] == "restart"]
    assert done[0]["via"] == "yolo" and done[0]["actor"] == ANN and "asked for by" in done[0]["detail"]


def test_yolo_confirms_only_the_everyday_capabilities_on_its_own_agent(held):
    switch(held, 1)
    assert yolo.covers_confirm("restart", "annsbot", 2)
    assert yolo.covers_confirm("deploy", "annsbot", 3)
    assert not yolo.covers_confirm("restart", "annsbot", 4)            # CL4: a human session, whatever yolo says
    assert not yolo.covers_confirm("set_agent_access", "annsbot", 4)
    assert not yolo.covers_confirm("secret_send", "annsbot", 2)        # not on the list: secrets and tokens never
    assert not yolo.covers_confirm("restart", "someone-else", 2)       # another agent: no yes from its owner
    assert not yolo.covers_confirm("disable_client", "annsbot", 2)
    store.upsert_agent(store.get_agent("annsbot").model_copy(update={"owner": TOM}))   # a new owner said nothing
    assert not yolo.covers_confirm("restart", "annsbot", 2)
    switch(held, 0)
