"""Turning chat on from the app (PUT /api/agents/{id}/chat): an operator, at CL4."""

import json

from backend import audit, store
from tests.test_app_devices import ANN, TOM, logged_in, secured  # noqa: F401 (fixtures)
from tests.test_chat import MCP, browser

PATH = "/api/agents/worker/chat"
ON = {"chat": True, "chat_local": True, "chat_ids": ["telegram:1"], "confirm": True}


def test_an_operator_turns_chat_on_and_nothing_else_changes(secured):
    before = store.get_agent("worker")
    answer = secured.put(PATH, json=ON, headers=browser(secured, TOM))
    assert answer.json() == {"chat": True, "chat_local": True, "chat_ids": ["telegram:1"], "chat_approvals": False}
    after = store.get_agent("worker")
    assert after.reach.chat and after.reach.chat_local and after.reach.board == before.reach.board
    assert after.model_dump() | {"reach": None} == before.model_dump() | {"reach": None}
    assert audit.recent()[0]["capability"] == "set_agent_access"


def test_command_approvals_are_kept_by_a_client_that_does_not_send_them(secured):
    tom = browser(secured, TOM)
    assert secured.put(PATH, json=ON | {"chat_approvals": True}, headers=tom).json()["chat_approvals"] is True
    assert secured.put(PATH, json=ON, headers=tom).json()["chat_approvals"] is True  # an older app
    assert secured.put(PATH, json=ON | {"chat_approvals": False}, headers=tom).json()["chat_approvals"] is False


def test_without_confirm_it_only_says_what_it_would_do(secured):
    answer = secured.put(PATH, json={"chat": True}, headers=browser(secured, TOM)).json()
    assert answer["would_run"] and answer["clearance"] == "CL4" and not store.get_agent("worker").reach.chat


def test_the_app_needs_face_id(secured):
    device = logged_in(secured)
    assert secured.put(PATH, json=ON, headers=device.headers()).status_code == 403
    body = json.dumps(ON).encode()
    signed = device.headers("PUT", PATH, body) | {"Content-Type": "application/json"}
    assert secured.put(PATH, content=body, headers=signed).status_code == 200
    assert store.get_agent("worker").reach.chat


def test_no_member_and_no_ai_client(secured):
    assert secured.put(PATH, json=ON, headers=MCP).status_code == 403
    assert secured.put("/api/agents/annsbot/chat", json=ON, headers=browser(secured, ANN)).status_code == 403
    assert not store.get_agent("worker").reach.chat and not store.get_agent("annsbot").reach.chat


def test_bad_ids_and_unknown_agents_are_refused(secured):
    tom = browser(secured, TOM)
    assert secured.put(PATH, json=ON | {"chat_ids": ["no colon"]}, headers=tom).status_code == 422
    assert secured.put("/api/agents/nobody/chat", json=ON, headers=tom).status_code == 404
