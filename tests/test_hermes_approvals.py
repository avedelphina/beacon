"""Hermes's command approvals, answered by the agent's owner (backend/hermes_approvals.py)."""

import time

import pytest

from backend import apns, audit, chat, hermes_approvals, notify, opstore, store
from tests.test_app_devices import ANN, TOM, logged_in, secured  # noqa: F401 (fixture)
from tests.test_chat import agent_headers, browser, post


@pytest.fixture
def held(secured, monkeypatch):
    monkeypatch.setattr(chat, "POLL_SECONDS", 0)
    told = []
    monkeypatch.setattr(notify, "_tell", lambda *a, **k: told.append((a, k)))
    store.upsert_agent(store.get_agent("annsbot").model_copy(update={
        "reach": store.get_agent("annsbot").reach.model_copy(update={"chat": True, "chat_approvals": True})}))
    secured.told = told
    return secured


def ask(client, request_id="h1", command="rm -rf /tmp/x", platform="telegram", **data):
    return post(client, "annsbot", type="approval", remote_id=request_id, text=command,
                data={"reason": "recursive delete", "platform": platform, "asked_by": "Sam", "seconds": 300} | data)


def poll(client):
    return client.get("/mesh/annsbot/chat", headers=agent_headers("annsbot")).json()


def listed(client, email=ANN):
    return client.get("/api/hermes-approvals", headers=browser(client, email))


def respond(client, approval_id, choice, email=ANN):
    return client.post(f"/api/hermes-approvals/{approval_id}", json={"choice": choice}, headers=browser(client, email))


def test_the_owner_sees_it_answers_once_and_the_agent_gets_that(held):
    assert poll(held)["relay_approvals"] is True
    assert ask(held).status_code == 200 and ask(held).status_code == 200  # sent again: one
    [item] = listed(held).json()
    assert (item["command"], item["platform"], item["asked_by"], item["state"]) == ("rm -rf /tmp/x", "telegram", "Sam", "pending")
    assert len(held.told) == 1
    args, kwargs = held.told[0]
    assert args[0] == {ANN} and args[1] == "annsbot asks to run a command" and "rm -rf" not in str(held.told)
    assert kwargs["about"] == {"approval": item["id"]} and kwargs["bucket"] == "approval"
    assert notify.waiting_for(ANN)["requests"] == 1
    assert respond(held, item["id"], "always").status_code == 422
    assert respond(held, item["id"], "once").json()["state"] == "answering"
    assert respond(held, item["id"], "deny").status_code == 409
    assert poll(held)["approvals"] == [{"request_id": "h1", "choice": "once"}]
    assert poll(held)["approvals"] == []  # handed out once
    post(held, "annsbot", type="approval_settled", remote_id="h1", text="approved")
    assert listed(held).json()[0]["state"] == "approved" and notify.waiting_for(ANN)["requests"] == 0
    [action] = [a for a in audit.recent() if a["capability"] == "answer_hermes_approval"]
    assert "approved once" in action["detail"] and "rm -rf" not in str(action)


def test_only_the_owner_never_an_ai_client_and_only_where_turned_on(held):
    ask(held)
    item = listed(held).json()[0]
    assert listed(held, TOM).json() == [] and respond(held, item["id"], "deny", TOM).status_code == 404
    mcp = {"Authorization": "Bearer mcp-secret"}
    assert held.get("/api/hermes-approvals", headers=mcp).status_code == 403
    assert held.post(f"/api/hermes-approvals/{item['id']}", json={"choice": "once"}, headers=mcp).status_code == 403
    store.upsert_agent(store.get_agent("annsbot").model_copy(update={
        "reach": store.get_agent("annsbot").reach.model_copy(update={"chat_approvals": False})}))
    assert ask(held, "h2").status_code == 409 and listed(held).json() == []
    assert poll(held)["relay_approvals"] is False and respond(held, item["id"], "once").status_code == 404


def test_from_a_phone_approving_takes_face_id_and_denying_does_not(held):
    phone = logged_in(held, email=ANN)
    ask(held), ask(held, "h2")
    first, second = sorted(i["id"] for i in held.get("/api/hermes-approvals", headers=phone.headers()).json())
    path, body = f"/api/hermes-approvals/{first}", b'{"choice":"once"}'
    sent = lambda headers: held.post(path, content=body, headers=headers | {"Content-Type": "application/json"})
    assert sent(phone.headers()).status_code == 403
    assert sent(phone.headers("POST", path, body)).status_code == 200
    assert held.post(f"/api/hermes-approvals/{second}", json={"choice": "deny"}, headers=phone.headers()).status_code == 200


def test_a_command_cut_short_can_only_be_denied_and_hidden_characters_are_shown(held):
    ask(held, command="echo " + "a" * hermes_approvals.MAX_COMMAND + "; rm -rf /")
    ask(held, "h2", command="ls ‮gnp.sh\x1b[2K")
    odd, long = listed(held).json()
    assert odd["command"] == "ls \\u202egnp.sh\\u001b[2K"
    assert long["cut"] is True and respond(held, long["id"], "once").status_code == 409
    assert respond(held, long["id"], "deny").status_code == 200


def test_it_expires_a_beacon_chat_one_does_not_notify_twice_and_a_loop_is_stopped(held, monkeypatch):
    ask(held, platform="beacon")
    assert held.told == []
    with opstore.connect() as db:
        db.execute("UPDATE hermes_approvals SET expires_at = ?", (time.time() - 1,))
    item = listed(held).json()[0]
    assert item["state"] == "expired" and respond(held, item["id"], "once").status_code == 409
    monkeypatch.setattr(hermes_approvals, "MAX_PER_HOUR", 1)
    assert ask(held, "h2").status_code == 429


def test_the_notification_offers_the_command_nowhere():
    body = apns.payload("alpha asks to run a command", urgent=True, about={"approval": 7})
    assert body["aps"]["category"] == "HERMES" and body["aps"]["interruption-level"] == "time-sensitive"
    assert body["beacon"] == {"approval": 7}


# --- questions of its clarify tool ------------------------------------------------

def question(client, request_id="c1", platform="telegram", multi=False, choices=("Stop them (Recommended)", "Leave them"),
             chat_id=""):
    return post(client, "annsbot", type="question", remote_id=request_id, text="Stop the services?",
                data={"platform": platform, "asked_by": "Sam", "chat": chat_id, "choices": list(choices) or None,
                      "multi": multi, "seconds": 3600})


def questions(client, email=ANN):
    return client.get("/api/hermes-questions", headers=browser(client, email))


def reply(client, question_id, email=ANN, **body):
    return client.post(f"/api/hermes-questions/{question_id}", json=body, headers=browser(client, email))


def test_a_question_is_answered_by_number_words_or_skip_and_only_once(held):
    assert question(held).status_code == 200
    [item] = questions(held).json()
    assert item["question"] == "Stop the services?" and item["choices"] == ["Stop them (Recommended)", "Leave them"]
    assert listed(held).json() == []  # not a command: an app that knows only those must not see it
    args, kwargs = held.told[0]
    assert args[1] == "annsbot has a question for you" and "services" not in str(held.told)
    assert kwargs["about"] == {"question": item["id"]}
    assert notify.waiting_for(ANN)["requests"] == 1
    for wrong in ({}, {"picked": [2]}, {"picked": [0, 1]}, {"picked": [0], "skip": True}, {"text": "   "}):
        assert reply(held, item["id"], **wrong).status_code == 400, wrong
    assert respond(held, item["id"], "once").status_code == 404  # not an approval
    assert reply(held, item["id"], picked=[1]).json()["state"] == "answering"
    assert reply(held, item["id"], skip=True).status_code == 409
    assert poll(held)["questions"] == [{"request_id": "c1", "picked": [1]}] and poll(held)["questions"] == []
    post(held, "annsbot", type="approval_settled", remote_id="c1", text="answered")
    assert questions(held).json()[0]["state"] == "answered"
    question(held, "c2", multi=True), question(held, "c3", choices=())
    two = {q["multi"]: q["id"] for q in questions(held).json() if q["state"] == "pending"}
    assert reply(held, two[True], picked=[0, 1]).status_code == 200
    assert reply(held, two[False], text="after six").status_code == 200
    assert {"request_id": "c3", "text": "after six"} in poll(held)["questions"]


def test_a_beacon_chats_question_needs_no_opt_in_and_names_its_conversation(held):
    thread = held.post("/api/chat/threads", json={"agent": "annsbot", "text": "deploy"}, headers=browser(held, ANN)).json()
    store.upsert_agent(store.get_agent("annsbot").model_copy(update={
        "reach": store.get_agent("annsbot").reach.model_copy(update={"chat_approvals": False})}))
    assert question(held, "t1", platform="telegram").status_code == 409
    assert question(held, "b1", platform="beacon", chat_id=f"t{thread['id']}").status_code == 200
    [item] = questions(held).json()
    assert item["thread_id"] == thread["id"]
    assert held.told == [] and notify.waiting_for(ANN)["requests"] == 0  # the chat message says it already
    assert questions(held, TOM).json() == [] and reply(held, item["id"], TOM, skip=True).status_code == 404
    assert reply(held, item["id"], skip=True).status_code == 200
    assert poll(held)["questions"] == [{"request_id": "b1", "skip": True}]


def test_from_a_phone_an_answer_takes_the_chats_face_id_grant(held):
    phone = logged_in(held, email=ANN)
    question(held)
    [item] = held.get("/api/hermes-questions", headers=phone.headers()).json()
    path = f"/api/hermes-questions/{item['id']}"
    assert held.post(path, json={"picked": [0]}, headers=phone.headers()).status_code == 423
    unlock = phone.headers("POST", "/api/chat/unlock", b"")
    assert held.post("/api/chat/unlock", headers=unlock).status_code == 200
    assert held.post(path, json={"picked": [0]}, headers=phone.headers()).status_code == 200
    mcp = {"Authorization": "Bearer mcp-secret"}
    assert held.get("/api/hermes-questions", headers=mcp).status_code == 403


def test_a_question_notice_has_no_answers_on_it():
    body = apns.payload("alpha has a question for you", urgent=True, about={"question": 3})
    assert body["aps"]["category"] == "HERMES_Q" and body["beacon"] == {"question": 3}


def test_a_database_from_0_47_gains_the_question_columns(fleet):
    with opstore.connect() as db:
        db.execute("DROP TABLE hermes_approvals")
        db.execute("CREATE TABLE hermes_approvals (id INTEGER PRIMARY KEY AUTOINCREMENT, agent TEXT NOT NULL,"
                   " owner TEXT NOT NULL, request_id TEXT NOT NULL, command TEXT NOT NULL, cut INTEGER NOT NULL,"
                   " reason TEXT NOT NULL, platform TEXT NOT NULL, asked_by TEXT NOT NULL, created_at REAL NOT NULL,"
                   " expires_at REAL NOT NULL, choice TEXT, sent INTEGER NOT NULL DEFAULT 0, outcome TEXT,"
                   " UNIQUE (agent, request_id))")
    with opstore.connect() as db:
        assert {"kind", "choices", "multi", "thread_id", "answer"} <= {
            r[1] for r in db.execute("PRAGMA table_info(hermes_approvals)")}
