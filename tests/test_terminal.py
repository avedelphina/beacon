"""The Terminal link: an operator gets it wherever the host has one, a member only to a user
that holds nothing of anyone else's."""

from backend import store, terminal
from backend.schemas import Agent
from tests.conftest import make_host
from tests.test_members import ANN, people  # noqa: F401  (the fixture)

TEMPLATE = "https://teleport.example.com/web/cluster/example/console/node/{node}/{login}"


def _agent(id_, owner, **desired):
    store.upsert_agent(Agent.model_validate({"id": id_, "type": "hermes", "host": "h2", "owner": owner, "desired": desired}))


def test_who_gets_a_terminal_link(people, monkeypatch):
    store.upsert_host(make_host("h2", user="root", terminal_node="0c1d-node"))
    _agent("own", ANN, os_user="own")
    _agent("asroot", ANN)
    _agent("shared", ANN, os_user="house")
    _agent("neighbour", "bob@example.com", os_user="house")
    _agent("boxed", ANN, os_user="boxed", container="c1")

    def link(who, id_):
        return people[who].get(f"/api/agents/{id_}/terminal").json()["url"]

    assert link("tom", "own") is None  # not set up: no link at all
    monkeypatch.setenv(terminal.URL_ENV, TEMPLATE)
    own = "https://teleport.example.com/web/cluster/example/console/node/0c1d-node/own"
    assert link("tom", "own") == own and link("ann", "own") == own
    # An operator's follows the agent's user, root where it has none.
    assert link("tom", "asroot").endswith("/0c1d-node/root") and link("tom", "shared").endswith("/house")
    # A member: not root, not a user someone else's agent runs as, not a container.
    assert [link("ann", i) for i in ("asroot", "shared", "boxed")] == [None, None, None]
    assert people["ann"].get("/api/agents/neighbour/terminal").status_code == 404  # not theirs at all
    assert link("tom", "a1") is None  # its host has no node id
