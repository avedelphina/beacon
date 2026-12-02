"""The agent's board read tools run, and respect the intake setting.

These call the registered tool functions themselves, so a signature mistake
(a tool body using `ctx` that its signature does not take) fails here, not
in an agent's conversation."""

from types import SimpleNamespace

import pytest

from backend import board, board_mcp, intake, store, workflow
from backend.schemas import Agent, Host


@pytest.fixture
def reader(fleet, monkeypatch):
    """An agent that calls the board tools; its author is its own id."""
    store.upsert_host(Host.model_validate({"id": "h-tools", "address": "10.0.0.8", "ssh": {"user": "u", "key": "/k"}}))
    store.upsert_agent(Agent.model_validate({"id": "reader", "type": "hermes", "host": "h-tools",
                                             "reach": {"endpoint": "http://reader.test:9900"}}))
    monkeypatch.setattr(board_mcp, "author_for", lambda token: "reader")
    return SimpleNamespace(headers={"authorization": "Bearer agent-token"})


def _tool(name):
    return board_mcp.build()._tool_manager.get_tool(name).fn


def test_board_list_and_board_card_run_for_an_agent(reader):
    card = board.create_card("beacon", "Plain card")

    listed = _tool("board_list")(ctx=reader)
    assert [c["id"] for c in listed] == [card["id"]]
    assert _tool("board_card")(ctx=reader, card_id=card["id"])["id"] == card["id"]


def test_intake_cards_are_hidden_from_agents_until_the_setting_allows_them(reader):
    intake_card = intake.record("forge", "push", b"{}")
    board.create_card("beacon", "Plain card")

    assert intake_card["id"] not in [c["id"] for c in _tool("board_list")(ctx=reader)]
    with pytest.raises(store.NotFound):
        _tool("board_card")(ctx=reader, card_id=intake_card["id"])

    intake.set_visibility("operator@example.com", members=False, agents=True)
    assert intake_card["id"] in [c["id"] for c in _tool("board_list")(ctx=reader)]
    assert _tool("board_card")(ctx=reader, card_id=intake_card["id"])["id"] == intake_card["id"]


def test_a_fleet_agent_reads_requests_it_takes_no_part_in_but_cannot_answer_them(reader):
    store.upsert_agent(Agent.model_validate({"id": "asker", "type": "hermes", "host": "h-tools",
                                             "reach": {"endpoint": "http://asker.test:9900", "board": True}}))

    def ask(card):
        binding = workflow.plan_binding({"card": card})
        return workflow.create(card_id=card, kind="approval", requester="asker", eligible_responder="human",
                               capability="push_config", clearance=4, title="Two agents, one plan",
                               summary="asker pushes, reader verifies", options=[], target={}, **binding), binding

    request, binding = ask(board.create_card("beacon", "Plain card")["id"])
    hidden = ask(intake.record("forge", "push", b"{}")["id"])[0]

    assert _tool("workflow_list")(ctx=reader) == []
    assert [r["id"] for r in _tool("workflow_list")(ctx=reader, all_requests=True)] == [request["id"]]
    assert _tool("workflow_get")(ctx=reader, request_id=request["id"])["summary"] == "asker pushes, reader verifies"
    with pytest.raises(store.NotFound):
        _tool("workflow_get")(ctx=reader, request_id=hidden["id"])
    with pytest.raises(workflow.UnauthorizedWorkflowAccess):
        _tool("workflow_respond")(ctx=reader, request_id=request["id"], action="approved", **binding)
    with pytest.raises(workflow.UnauthorizedWorkflowAccess):
        _tool("workflow_withdraw")(ctx=reader, request_id=request["id"], reason="not mine")
