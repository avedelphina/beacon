"""An agent served by another agent's gateway (reach.via): the door's tokens, the child's path."""

import pytest
from pydantic import ValidationError

from backend import mailbox, mesh, policy, rename, store
from backend.schemas import Agent
from tests.conftest import make_host

NET = "n"


def _agent(id_, host="h1", **reach):
    return Agent.model_validate({"id": id_, "type": "hermes", "host": host,
                                 "reach": {"endpoint": f"http://100.64.0.1:9900/{id_}", "network": NET, **reach}})


@pytest.fixture
def house(fleet, monkeypatch):
    monkeypatch.setenv(mesh.SECRET_ENV, "test-mesh-secret")
    monkeypatch.setenv(mesh.PUBLIC_URL_ENV, "http://beacon.test")
    store.upsert_host(make_host("h1"))
    store.upsert_host(make_host("h2"))
    for agent in (_agent("door"), _agent("kid", via="door"), _agent("caller", host="h2"), _agent("stranger", host="h2")):
        store.upsert_agent(agent)
    policy.save("rules:\n  - {from: [caller], to: [kid]}\n", "ann@example.com")


def test_callers_get_the_doors_token_and_the_door_lets_them_in(house):
    peers = {p["name"]: p for p in mesh.config("caller")["outbound"]}
    assert peers["kid-direct"]["url"].endswith("/kid") and peers["kid-direct"]["token"] == mesh.token("caller", "door")
    # Through Beacon's mailbox the caller still names the child; Beacon delivers with the door's token.
    assert peers["kid"]["url"] == "http://beacon.test/a2a/kid" and peers["kid"]["token"] == mesh.token("caller", "kid")
    assert "door" not in peers  # no rule for the door itself
    inbound = mesh.config("door")["inbound"]
    assert inbound["caller"] == mesh.token("caller", "door") and "stranger" not in inbound
    kid = store.get_agent("kid")
    assert mesh.call_token(mesh.BEACON_PEER, kid) == mesh.token(mesh.BEACON_PEER, "door")
    assert mailbox._delivery_token({"sender": "caller", "kind": "message"}, "kid") == mesh.token("caller", "door")


def test_a_served_agent_has_no_sync_and_its_door_stays(house):
    with pytest.raises(ValueError, match="served by door"):
        mesh.install_script("kid")
    with pytest.raises(ValidationError, match="no sync"):
        _agent("other", via="door", board=True)
    for bad in (_agent("kid2", via="kid"), _agent("kid2", via="nobody"), _agent("kid2", host="h2", via="door"),
                _agent("door", via="door")):
        with pytest.raises(store.DoorInUse):
            store.upsert_agent(bad)
    with pytest.raises(store.DoorInUse):
        store.delete_agent("door")
    with pytest.raises(store.DoorInUse):
        store.archive_agent("door")


def test_renaming_the_door_keeps_the_children_behind_it(house):
    rename.rename("door", "front", apply=True)
    assert store.get_agent("kid").reach.via == "front"
