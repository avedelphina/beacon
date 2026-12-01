"""The operator as a guest (docs/guest-help.md): they talk, the agent uses no tools for them
unless its owner says so, and the owner sees it."""

from backend import audit, chat, mesh, opstore, store
from tests.test_app_devices import logged_in, secured  # noqa: F401  (what the chat fixture builds on)
from tests.test_chat import ANN, MCP, TOM, browser, chatting, messages, post, start  # noqa: F401  (the fixture)

NEW = "1.10.0"


def pull(client, agent="annsbot", plugin=NEW, helping=None, hermes="0.23.5"):
    headers = {"Authorization": f"Bearer {mesh.token(agent, mesh.BEACON_PEER)}", "X-Beacon-Chat-Plugin": plugin,
               "X-Hermes-Version": hermes}
    if helping is not None:
        headers["X-Beacon-Helping"] = helping
    return client.get(f"/mesh/{agent}/chat", headers=headers).json()


def guest_thread(client):
    pull(client)  # the plugin shows it is new enough
    return start(client, "can I look?", agent="annsbot", email=TOM).json()


def put_help(client, hours, email=ANN):
    return client.put("/api/chat/agents/annsbot/help", json={"hours": hours}, headers=browser(client, email))


def threads(client, email):
    return client.get("/api/chat/threads", headers=browser(client, email)).json()


def test_an_operator_talks_as_a_guest_and_the_owner_reads(chatting):
    pull(chatting, plugin="1.9.0")
    assert start(chatting, agent="annsbot", email=TOM).status_code == 409  # an old plugin would run it as the owner's
    pull(chatting, hermes="0.21.2")
    assert start(chatting, agent="annsbot", email=TOM).status_code == 409  # and an old Hermes might not stop a call
    thread = guest_thread(chatting)
    assert thread["guest"] == TOM
    [message] = pull(chatting)["messages"]
    assert message["chat"] == f"g{thread['id']}" and message["guest"] == {"name": "tom"} and message["context"] == []
    assert pull(chatting, plugin="1.9.0")["messages"] == []  # never to a plugin that does not know guests
    # The owner sees it, is told, reads it and does not write in it; no one else sees it.
    assert [t["guest"] for t in threads(chatting, ANN)] == [TOM]
    assert any("started a conversation with annsbot" in a[1] for a, _ in chatting.told)
    assert messages(chatting, thread["id"], email=ANN)["messages"][0]["text"] == "can I look?"
    said = chatting.post(f"/api/chat/threads/{thread['id']}/messages", json={"text": "hi"}, headers=browser(chatting, ANN))
    assert said.status_code == 409
    assert chatting.get(f"/api/chat/threads/{thread['id']}", headers=MCP).status_code == 403
    assert [a["id"] for a in chatting.get("/api/chat/agents", headers=browser(chatting, ANN)).json()] == ["annsbot"]
    pull(chatting)  # the new plugin again: the last to report decides what is offered
    mine = chatting.get("/api/chat/agents", headers=browser(chatting, TOM)).json()
    assert {a["id"]: a["guest"] for a in mine} == {"tombot": False, "annsbot": True}


def test_only_the_owner_lets_the_operator_help_and_stopping_stops(chatting):
    thread = guest_thread(chatting)
    assert pull(chatting)["help"] == {}
    assert put_help(chatting, 4, email=TOM).status_code == 404  # not the operator's to switch
    assert put_help(chatting, 3).status_code == 400
    assert put_help(chatting, 4).json()["help_until"]
    [(where, left)] = pull(chatting, helping="0")["help"].items()  # a switch answers at once
    assert where == f"g{thread['id']}" and 4 * 3600 - 60 < left <= 4 * 3600
    assert messages(chatting, thread["id"])["help_until"]
    assert put_help(chatting, 0).json()["help_until"] is None and pull(chatting, helping="1")["help"] == {}
    said = [a for a in audit.recent() if a["capability"] == "grant_operator_help"]
    assert [a["target"] for a in said] == ["annsbot", "annsbot"] and {a["actor"] for a in said} == {ANN}


def test_what_a_guest_cannot_do(chatting):
    thread = guest_thread(chatting)
    url = f"/api/chat/threads/{thread['id']}/messages"
    for command in ("/approve", "/deny", "/new"):
        assert chatting.post(url, json={"text": command}, headers=browser(chatting, TOM)).status_code == 400
    assert chatting.post(url, json={"text": "/stop"}, headers=browser(chatting, TOM)).status_code == 200
    assert chatting.post(url, json={"text": "@tombot look"}, headers=browser(chatting, TOM)).status_code == 200
    assert [m["chat"] for m in pull(chatting)["messages"]] == [f"g{thread['id']}"] * 3  # brought no one else in
    assert [m["chat"] for m in pull(chatting, "tombot")["messages"]] == []
    upload = chatting.post(f"/api/chat/files?agent=annsbot&thread={thread['id']}&name=a.txt", content=b"x",
                           headers=browser(chatting, TOM))
    assert upload.status_code in (400, 404)
    # A file the agent offers reaches a guest only while the owner lets them help.
    offer = dict(type="message", kind="file", chat=f"g{thread['id']}", text="env", offer="o1", size=3, remote_id="f1")
    assert post(chatting, "annsbot", **offer).status_code == 403
    put_help(chatting, 1)
    assert post(chatting, "annsbot", **offer).status_code == 200


def test_a_guest_thread_is_never_mixed_with_the_owners(chatting):
    thread = guest_thread(chatting)
    # The owner's chat id for the same number lands in the home thread, not here.
    post(chatting, "annsbot", type="message", chat=f"t{thread['id']}", text="for my owner", remote_id="r1")
    assert [m["text"] for m in messages(chatting, thread["id"], email=ANN)["messages"]] == ["can I look?"]
    assert post(chatting, "annsbot", type="message", chat="g999", text="x", remote_id="r2").status_code == 404
    told = len(chatting.told)
    post(chatting, "annsbot", type="message", chat=f"g{thread['id']}", text="an answer", remote_id="r3")
    assert len(chatting.told) == told  # the guest is at the page; the owner was told at the start
    # Another owner of the agent: the guest's thread under the earlier one is closed.
    a = store.get_agent("annsbot")
    store.upsert_agent(a.model_copy(update={"owner": "bob@example.com"}))
    assert chatting.get(f"/api/chat/threads/{thread['id']}", headers=browser(chatting, TOM)).status_code == 409
    # ann owns nothing now: no session of hers is a member's any more.
    assert put_help(chatting, 1).status_code in (401, 404) and pull(chatting)["messages"] == []


def test_an_app_sees_guest_conversations_only_when_it_asks(chatting):
    guest_thread(chatting)
    device = logged_in(chatting)  # tom, an operator
    assert chatting.post("/api/chat/unlock", headers=device.headers("POST", "/api/chat/unlock")).status_code == 200
    get = lambda path: chatting.get(path, headers=device.headers()).json()
    assert [t for t in get("/api/chat/threads") if t["guest"]] == []        # an older app: only its own
    assert [a["id"] for a in get("/api/chat/agents")] == ["tombot"]
    asked = [t for t in get("/api/chat/threads?guests=true") if t["guest"]]
    assert [t["guest"] for t in asked] == [TOM]
    agents = {a["id"]: a for a in get("/api/chat/agents?guests=true")}
    assert agents["annsbot"]["guest"] is True and agents["tombot"]["guest"] is False
