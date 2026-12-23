"""An owner talking with their agent (backend/chat.py, docs/chat-plan.md)."""

import base64
import json
import time

import pytest
from itsdangerous import TimestampSigner

from backend import apns, auth, chat, mesh, notify, opstore, store
from backend.schemas import Agent
from tests.test_app_devices import ANN, BOB, TOM, logged_in, secured  # noqa: F401 (fixture)

MCP = {"Authorization": "Bearer mcp-secret"}


@pytest.fixture
def chatting(secured, monkeypatch):
    """tom (an operator) owns tombot, ann (a member) annsbot, both with chat on; worker is bob's, chat off."""
    monkeypatch.setattr(chat, "POLL_SECONDS", 0)
    told = []
    monkeypatch.setattr(notify, "_tell", lambda *a, **k: told.append((a, k)))
    for id_, owner in (("tombot", TOM), ("annsbot", ANN)):
        store.upsert_agent(Agent.model_validate({"id": id_, "type": "hermes", "host": "h1", "owner": owner,
                                                 "reach": {"endpoint": f"http://{id_}.test:9900", "chat": True}}))
    secured.told = told
    return secured


def browser(client, email):
    payload = base64.b64encode(json.dumps({"user": {"email": email}}).encode()).decode()
    cookie = TimestampSigner(auth.SESSION_SECRET).sign(payload.encode()).decode()
    return {"Cookie": f"session={cookie}", "Origin": "https://testserver"}


def agent_headers(agent_id):
    return {"Authorization": f"Bearer {mesh.token(agent_id, mesh.BEACON_PEER)}", "X-Beacon-Chat-Plugin": "1",
            "X-Hermes-Version": "0.21.1"}


def pull(client, agent_id="tombot"):
    return client.get(f"/mesh/{agent_id}/chat", headers=agent_headers(agent_id)).json()["messages"]


def post(client, agent_id="tombot", **event):
    return client.post(f"/mesh/{agent_id}/chat", json=event, headers=agent_headers(agent_id))


def start(client, text="hello", agent="tombot", email=TOM):
    return client.post("/api/chat/threads", json={"agent": agent, "text": text}, headers=browser(client, email))


def messages(client, thread_id, email=TOM, since=None):
    path = f"/api/chat/threads/{thread_id}" + (f"?since={since}" if since is not None else "")
    return client.get(path, headers=browser(client, email)).json()


def test_a_message_goes_to_the_agent_and_the_answer_comes_back(chatting):
    thread = start(chatting).json()
    queued = pull(chatting)
    assert [(m["chat"], m["text"], m["quoted"]) for m in queued] == [(f"t{thread['id']}", "hello", None)]
    assert messages(chatting, thread["id"])["messages"][0]["state"] == "queued"
    post(chatting, type="receipt", ids=[queued[0]["id"]])
    assert pull(chatting) == []
    post(chatting, type="message", chat=f"t{thread['id']}", text="Hel", remote_id="r1", final=False)
    first = messages(chatting, thread["id"])
    assert [(m["sender"], m["state"]) for m in first["messages"]] == [("owner", "delivered"), ("agent", "delivered")]
    post(chatting, type="edit", remote_id="r1", text="Hello back", final=True)
    changed = messages(chatting, thread["id"], since=first["rev"])["messages"]
    assert [(m["text"], m["final"]) for m in changed] == [("Hello back", True)]
    assert chatting.get("/api/chat/agents", headers=browser(chatting, TOM)).json()[0]["hermes"] == "0.21.1"


def test_a_message_sent_twice_by_the_plugin_is_stored_once(chatting):
    for _ in range(2):
        post(chatting, type="message", text="done", remote_id="r1")
    [home] = chatting.get("/api/chat/threads", headers=browser(chatting, TOM)).json()
    assert home["origin"] == "home" and home["unread"] == 1
    assert len(messages(chatting, home["id"])["messages"]) == 1


def test_what_arrives_while_a_poll_waits_is_unread_until_the_next_one(chatting, monkeypatch):
    # A poll cannot tell that its asker has gone, so it must not mark read what comes while it waits.
    thread = start(chatting).json()
    rev = messages(chatting, thread["id"])["rev"]
    monkeypatch.setattr(chat, "POLL_SECONDS", 5)
    real = chat.asyncio.sleep

    async def arrives(seconds):
        monkeypatch.setattr(chat.asyncio, "sleep", real)
        post(chatting, type="message", chat=f"t{thread['id']}", text="late", remote_id="r9")

    monkeypatch.setattr(chat.asyncio, "sleep", arrives)
    got = messages(chatting, thread["id"], since=rev)
    assert [m["text"] for m in got["messages"]] == ["late"]
    unread = lambda: chatting.get("/api/chat/threads", headers=browser(chatting, TOM)).json()[0]["unread"]
    assert unread() == 1
    monkeypatch.setattr(chat, "POLL_SECONDS", 0)
    messages(chatting, thread["id"], since=got["rev"])  # whoever is still there asks again
    assert unread() == 0


def test_only_the_owner_operators_included_in_the_refusal(chatting):
    thread = start(chatting, agent="annsbot", email=ANN).json()
    # tom is an operator, and still gets nothing of ann's. He may talk as a guest (tests/test_guest.py),
    # which an agent whose plugin has not shown it can take one refuses.
    assert start(chatting, agent="annsbot", email=TOM).status_code == 409
    assert chatting.get(f"/api/chat/threads/{thread['id']}", headers=browser(chatting, TOM)).status_code == 404
    assert chatting.get("/api/chat/threads", headers=browser(chatting, TOM)).json() == []
    assert start(chatting, agent="tombot", email=ANN).status_code == 404
    assert [a["id"] for a in chatting.get("/api/chat/agents", headers=browser(chatting, ANN)).json()] == ["annsbot"]


def test_no_ai_client_and_no_other_agent_gets_in(chatting):
    assert chatting.get("/api/chat/threads", headers=MCP).status_code == 403
    assert chatting.post("/api/chat/threads", json={"agent": "tombot", "text": "x"}, headers=MCP).status_code == 403
    assert chatting.get("/api/chat/threads", headers=agent_headers("tombot")).status_code == 401
    # Another agent's token opens nothing of this one's.
    assert chatting.get("/mesh/tombot/chat", headers=agent_headers("annsbot")).status_code == 401


def test_chat_off_means_off(chatting):
    store.upsert_agent(store.get_agent("tombot").model_copy(update={"owner": BOB}))
    assert chatting.get("/mesh/worker/chat", headers=agent_headers("worker")).status_code == 409
    assert chatting.post("/api/chat/threads", json={"agent": "worker", "text": "x"},
                         headers=browser(chatting, TOM)).status_code == 404


def test_without_login_there_is_no_chat(chatting, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    assert chatting.get("/api/chat/threads").status_code == 403


def test_the_app_needs_face_id_before_chat(chatting):
    device = logged_in(chatting)
    assert chatting.get("/api/chat/threads", headers=device.headers()).status_code == 423
    assert chatting.post("/api/chat/unlock", headers=device.headers()).status_code == 403
    signed = device.headers("POST", "/api/chat/unlock")
    assert chatting.post("/api/chat/unlock", headers=signed).status_code == 200
    sent = chatting.post("/api/chat/threads", json={"agent": "tombot", "text": "hi"}, headers=device.headers())
    assert sent.status_code == 200
    with opstore.connect() as db:
        db.execute("UPDATE chat_grants SET expires_at = ?", (time.time() - 1,))
    assert chatting.get("/api/chat/threads", headers=device.headers()).status_code == 423


def test_a_silent_key_opens_chat_and_confirms_nothing(chatting):
    device = logged_in(chatting)
    quiet = type(device)()
    quiet.token, quiet.id = device.token, device.id

    def silently(signer=quiet):
        signed = signer.headers("POST", "/api/chat/unlock")
        signed["X-Beacon-Presence-Signature"] = signed.pop("X-Beacon-Signature")
        return chatting.post("/api/chat/unlock", headers=signed)

    assert silently().status_code == 409                          # none registered yet
    path, body = "/api/app/devices/self/presence-key", json.dumps({"public_key": quiet.public}).encode()
    put = lambda headers: chatting.put(path, content=body, headers=headers | {"Content-Type": "application/json"})
    assert put(device.headers()).status_code == 403               # a token alone names no key
    assert put(quiet.headers("PUT", path, body)).status_code == 403   # nor does the key name itself
    assert put(device.headers("PUT", path, body)).status_code == 200  # only after Face ID
    assert chatting.get("/api/chat/threads", headers=device.headers()).status_code == 423
    assert silently(device).status_code == 403                    # signed by the wrong key
    assert silently().status_code == 200
    assert chatting.get("/api/chat/threads", headers=device.headers()).status_code == 200
    # It stands for Face ID nowhere else: sent as the confirming signature, it does not check out.
    other = quiet.headers("POST", "/api/chat/unlock")
    assert chatting.post("/api/chat/unlock", headers=other).status_code == 403


def test_a_silent_key_named_at_login_opens_chat_without_face_id(chatting):
    device, quiet = type(logged_in(chatting))(), type(logged_in(chatting))()
    assert device.login(chatting, presence_key="not a key").status_code == 400
    assert device.login(chatting, presence_key=quiet.public).status_code == 200
    quiet.token, quiet.id = device.token, device.id
    signed = quiet.headers("POST", "/api/chat/unlock")
    signed["X-Beacon-Presence-Signature"] = signed.pop("X-Beacon-Signature")
    assert chatting.post("/api/chat/unlock", headers=signed).status_code == 200
    assert chatting.get("/api/chat/threads", headers=device.headers()).status_code == 200


@pytest.mark.parametrize("text, status", [
    ("/stop", 200), ("/new", 200), ("/approve", 200), ("/deny", 200), ("  /deny  ", 200),
    ("/approve always", 400), ("/yolo", 400), ("/resume x", 400), ("", 400), ("x" * (chat.MAX_BODY + 1), 413),
])
def test_only_a_few_commands_pass(chatting, text, status):
    assert start(chatting, text).status_code == status


def test_a_queued_message_can_be_taken_back_and_expires(chatting):
    thread = start(chatting).json()
    [first] = messages(chatting, thread["id"])["messages"]
    assert chatting.delete(f"/api/chat/messages/{first['id']}", headers=browser(chatting, TOM)).status_code == 200
    assert pull(chatting) == []
    second = chatting.post(f"/api/chat/threads/{thread['id']}/messages", json={"text": "again"},
                           headers=browser(chatting, TOM)).json()
    with opstore.connect() as db:
        db.execute("UPDATE chat_messages SET expires_at = ? WHERE id = ?", (time.time() - 1, second["id"]))
    chat.purge()
    assert pull(chatting) == []
    assert [m["state"] for m in messages(chatting, thread["id"])["messages"]] == ["cancelled", "expired"]


def test_a_delivered_message_cannot_be_taken_back(chatting):
    thread = start(chatting).json()
    [queued] = pull(chatting)
    post(chatting, type="receipt", ids=[queued["id"]])
    assert chatting.delete(f"/api/chat/messages/{queued['id']}", headers=browser(chatting, TOM)).status_code == 409
    assert thread["id"]


def test_a_reply_carries_what_it_answers(chatting):
    post(chatting, type="message", text="Shall I rotate the key?", remote_id="r1")
    [home] = chatting.get("/api/chat/threads", headers=browser(chatting, TOM)).json()
    [asked] = messages(chatting, home["id"])["messages"]
    chatting.post(f"/api/chat/threads/{home['id']}/messages", json={"text": "yes", "reply_to": asked["id"]},
                  headers=browser(chatting, TOM))
    [queued] = pull(chatting)
    assert (queued["chat"], queued["quoted"]) == ("home", "Shall I rotate the key?")


def test_history_is_gone_after_thirty_days(chatting):
    thread = start(chatting).json()
    old = time.time() - chat.KEEP_SECONDS - 1
    with opstore.connect() as db:
        db.execute("UPDATE chat_messages SET created_at = ?", (old,))
        db.execute("UPDATE chat_threads SET updated_at = ?", (old,))
    chat.purge()
    assert chatting.get(f"/api/chat/threads/{thread['id']}", headers=browser(chatting, TOM)).status_code == 404
    with opstore.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0] == 0


def test_a_new_owner_does_not_see_the_old_owners_chat_nor_send_it_on(chatting):
    thread = start(chatting, "private").json()
    store.upsert_agent(store.get_agent("tombot").model_copy(update={"owner": ANN}))
    assert pull(chatting) == []  # what tom queued does not reach the agent any more
    assert chatting.get(f"/api/chat/threads/{thread['id']}", headers=browser(chatting, ANN)).status_code == 404
    assert chatting.get("/api/chat/threads", headers=browser(chatting, ANN)).json() == []
    assert chatting.get(f"/api/chat/threads/{thread['id']}", headers=browser(chatting, TOM)).status_code == 404


def test_one_notice_until_read_and_never_the_words(chatting):
    for n in range(3):
        post(chatting, type="message", text=f"secret plan {n}", remote_id=f"r{n}")
    assert len(chatting.told) == 1
    args, kwargs = chatting.told[0]
    assert args[0] == {TOM} and args[1] == "tombot sent you a message" and "secret" not in str(chatting.told)
    assert kwargs["email"] is False and kwargs["about"]["agent"] == "tombot"
    assert apns.payload(args[1], about=kwargs["about"])["beacon"]["thread"] == kwargs["about"]["thread"]
    aps = apns.payload(args[1], about=kwargs["about"])["aps"]
    assert aps["category"] == "CHAT" and aps["mutable-content"] == 1  # no actions: the app's extension reads it


def test_turning_chat_on_takes_a_person(chatting):
    record = store.get_agent("worker").model_dump()
    record["reach"]["chat"] = True
    assert chatting.put("/api/agents/worker", json=record, headers=MCP).status_code == 403
    assert chatting.put("/api/agents/worker", json=record, headers=browser(chatting, TOM)).status_code == 200


def test_deleting_a_conversation(chatting):
    thread = start(chatting).json()
    assert chatting.delete(f"/api/chat/threads/{thread['id']}", headers=browser(chatting, TOM)).status_code == 200
    assert chatting.get("/api/chat/threads", headers=browser(chatting, TOM)).json() == []
    assert pull(chatting) == []


def test_a_conversation_is_pinned_and_renamed_by_whose_it_is(chatting):
    older = start(chatting, "older").json()
    newer = start(chatting, "newer").json()
    tom = browser(chatting, TOM)
    patch = lambda body, who=tom: chatting.patch(f"/api/chat/threads/{older['id']}", json=body, headers=who)
    listed = lambda: [(t["title"], t["pinned"]) for t in chatting.get("/api/chat/threads", headers=tom).json()]
    assert listed() == [("newer", False), ("older", False)]
    assert patch({"pinned": True}).json()["pinned"] is True
    assert listed() == [("older", True), ("newer", False)]          # pinned stays on top
    assert patch({"title": "  Key   rotation "}).json()["title"] == "Key rotation"
    assert patch({"title": "   "}).status_code == 422
    assert patch({"title": "mine now"}, browser(chatting, ANN)).status_code == 404
    assert patch({"pinned": False}).status_code == 200
    assert listed() == [("newer", False), ("Key rotation", False)]  # renaming did not move it


def test_a_title_follows_the_conversation_until_the_person_names_it(chatting, monkeypatch):
    asked = []

    async def write(agent, kind, session="", chat="", timeout=None, data=None):
        asked.append((kind, chat, data))
        return {"title": f'"## Name {len(asked)}"\nand more'}

    monkeypatch.setattr(chat, "ask", write)
    thread = start(chatting, "please look at the disk").json()
    new = {"Authorization": agent_headers("tombot")["Authorization"], "X-Beacon-Chat-Plugin": "1.11.0"}
    say = lambda n, headers=new, **more: chatting.post("/mesh/tombot/chat", headers=headers, json={
        "type": "message", "chat": f"t{thread['id']}", "text": f"answer {n}", "remote_id": f"r{n}"} | more)
    title = lambda: chatting.get("/api/chat/threads", headers=browser(chatting, TOM)).json()[0]["title"]

    assert chatting.get("/mesh/tombot/chat", headers=agent_headers("tombot")).status_code == 200  # an older plugin
    say(0, headers=agent_headers("tombot"))
    assert asked == [] and title() == "please look at the disk"
    chatting.get("/mesh/tombot/chat", headers=new)
    say(1, kind="activity")                      # a tool call is not something said
    assert asked == []
    say(2)
    [(kind, where, data)] = asked
    assert (kind, where) == ("title", f"t{thread['id']}") and data["current"] == "please look at the disk"
    assert [m["role"] for m in data["messages"]] == ["owner", "agent", "agent"]
    assert title() == "Name 1"
    say(2)                                       # sent again after a lost answer: asked once
    for n in range(3, 12):
        say(n)
    assert len(asked) == 1                       # nine more is not yet ten
    say(12)
    assert len(asked) == 2 and title() == "Name 2" and len(asked[1][2]["messages"]) == chat.TITLE_MESSAGES
    chatting.patch(f"/api/chat/threads/{thread['id']}", json={"title": "Mine"}, headers=browser(chatting, TOM))
    for n in range(13, 40):
        say(n)
    assert len(asked) == 2 and title() == "Mine"


# --- the agent writes first -----------------------------------------------------

def to_owner(client, text, agent_id="tombot", message_id="m1", token=None, method="SendMessage"):
    return client.post("/a2a/owner", headers={"Authorization": f"Bearer {token or mesh.token(agent_id, 'owner')}"},
                       json={"jsonrpc": "2.0", "id": "1", "method": method,
                             "params": {"message": {"role": "ROLE_USER", "messageId": message_id,
                                                    "parts": [{"text": text}]}}}).json()


def test_an_agent_with_chat_gets_its_owner_as_a_peer(chatting, monkeypatch):
    monkeypatch.setenv("BEACON_PUBLIC_URL", "https://beacon.test")
    peers = {p["name"]: p for p in mesh.config("tombot")["outbound"]}
    assert peers["owner"]["url"] == "https://beacon.test/a2a/owner"
    assert "owner" not in {p["name"] for p in mesh.config("worker")["outbound"]}
    card = chatting.get("/a2a/owner/.well-known/agent-card.json").json()
    assert card["url"] == "https://beacon.test/a2a/owner" and "your own owner" in card["description"]


def test_what_an_agent_writes_first_reaches_its_owner_and_only_them(chatting):
    answer = to_owner(chatting, "The disk is almost full.")
    assert answer["result"]["task"]["status"]["state"] == "TASK_STATE_COMPLETED"
    to_owner(chatting, "The disk is almost full.")  # sent again: stored once
    [home] = chatting.get("/api/chat/threads", headers=browser(chatting, TOM)).json()
    assert home["origin"] == "home" and home["agent"] == "tombot"
    assert [m["text"] for m in messages(chatting, home["id"])["messages"]] == ["The disk is almost full."]
    assert chatting.told[0][0][0] == {TOM} and "disk" not in str(chatting.told)
    to_owner(chatting, "Hello Ann", agent_id="annsbot")
    assert len(chatting.get("/api/chat/threads", headers=browser(chatting, TOM)).json()) == 1


def test_the_owner_peer_refuses_what_it_should(chatting, monkeypatch):
    assert to_owner(chatting, "x", token="nonsense")["error"]["code"] == -32050
    assert to_owner(chatting, "x", agent_id="worker")["error"]["code"] == -32052  # chat is off
    assert to_owner(chatting, "x", method="tasks/get")["error"]["code"] == -32601
    monkeypatch.setattr(chat, "MAX_OWNER_CALLS_PER_HOUR", 1)
    to_owner(chatting, "one", message_id="a")
    assert to_owner(chatting, "two", message_id="b")["error"]["code"] == -32003


def test_no_agent_may_be_called_owner():
    with pytest.raises(ValueError, match="reserved"):
        Agent.model_validate({"id": "owner", "type": "hermes", "host": "h1"})


# --- other conversations --------------------------------------------------------

def plugin_answers(client, monkeypatch, replies, agent_id="tombot"):
    """Stand in for the plugin: each time the owner's request waits, take it and answer it."""
    seen = []
    real = chat.asyncio.sleep

    async def sleep(seconds):
        for request in pull_requests(client, agent_id):
            seen.append(request)
            reply = replies[request["kind"]]
            post(client, agent_id, type="answer", request=request["id"], **reply)
        await real(0)

    monkeypatch.setattr(chat.asyncio, "sleep", sleep)
    return seen


def pull_requests(client, agent_id):
    return client.get(f"/mesh/{agent_id}/chat", headers=agent_headers(agent_id)).json()["requests"]


def test_the_owner_lists_reads_and_continues_a_conversation(chatting, monkeypatch):
    asked = plugin_answers(chatting, monkeypatch, {
        "list": {"data": {"sessions": [{"id": "s1", "source": "cli"}], "hints": []}},
        "history": {"data": {"messages": [{"role": "user", "text": "private words"}]}},
        "copy": {"data": {"ok": True}}})
    tom = browser(chatting, TOM)
    assert chatting.get("/api/chat/agents/tombot/sessions", headers=tom).json()["sessions"][0]["id"] == "s1"
    assert chatting.get("/api/chat/agents/tombot/sessions/s1", headers=tom).json()["messages"][0]["text"] == "private words"
    with opstore.connect() as db:  # none of it is kept
        assert "private words" not in "\n".join(db.iterdump())
    thread = chatting.post("/api/chat/agents/tombot/sessions/s1/continue", json={"title": "Otter plans"}, headers=tom).json()
    assert thread["origin"] == "continued" and thread["title"] == "Otter plans"
    assert asked[-1] == asked[-1] | {"kind": "copy", "session": "s1", "chat": f"t{thread['id']}"}
    chatting.post(f"/api/chat/threads/{thread['id']}/messages", json={"text": "go on"}, headers=tom)
    assert pull(chatting)[0]["chat"] == f"t{thread['id']}"


def test_elsewhere_asks_every_own_agent_that_is_connected(chatting, monkeypatch):
    plugin_answers(chatting, monkeypatch, {"list": {"data": {"sessions": [{"id": "s1", "source": "telegram"}], "hints": []}}})
    store.upsert_agent(Agent.model_validate({"id": "quietbot", "type": "hermes", "host": "h1", "owner": TOM,
                                             "reach": {"endpoint": "http://quietbot.test:9900", "chat": True}}))
    pull(chatting)  # tombot's plugin is there
    found = {a["agent"]: a for a in chatting.get("/api/chat/elsewhere", headers=browser(chatting, TOM)).json()}
    assert found["tombot"] == {"agent": "tombot", "sessions": [{"id": "s1", "source": "telegram"}], "problem": None}
    assert found["quietbot"]["problem"] == "not connected"  # never pulled: not asked
    assert "annsbot" not in found and "worker" not in found  # only their own
    assert chatting.get("/api/chat/elsewhere", headers=MCP).status_code == 403


def test_a_copy_that_fails_leaves_no_conversation(chatting, monkeypatch):
    plugin_answers(chatting, monkeypatch, {"copy": {"error": "no such conversation"}})
    tom = browser(chatting, TOM)
    refused = chatting.post("/api/chat/agents/tombot/sessions/s9/continue", json={}, headers=tom)
    assert refused.status_code == 502 and "no such conversation" in refused.json()["detail"]
    assert chatting.get("/api/chat/threads", headers=tom).json() == []


def test_other_conversations_are_the_owners_only_and_need_the_agent(chatting, monkeypatch):
    monkeypatch.setattr(chat, "REQUEST_SECONDS", 0.3)
    assert chatting.get("/api/chat/agents/annsbot/sessions", headers=browser(chatting, TOM)).status_code == 404
    assert chatting.get("/api/chat/agents/tombot/sessions", headers=MCP).status_code == 403
    assert chatting.get("/api/chat/agents/tombot/sessions", headers=browser(chatting, TOM)).status_code == 504
    assert chatting.get("/api/chat/agents/tombot/sessions/..%2Fx", headers=browser(chatting, TOM)).status_code in (400, 404)


def test_ids_on_other_platforms_are_checked_and_changing_them_takes_a_person(chatting):
    record = store.get_agent("tombot").model_dump()
    record["reach"]["chat_ids"] = ["telegram:123"]
    assert chatting.put("/api/agents/tombot", json=record, headers=MCP).status_code == 403
    assert chatting.put("/api/agents/tombot", json=record, headers=browser(chatting, TOM)).status_code == 200
    record["reach"]["chat_ids"] = ["no colon"]
    assert chatting.put("/api/agents/tombot", json=record, headers=browser(chatting, TOM)).status_code == 422


def test_activity_is_stored_but_neither_unread_nor_announced(chatting):
    thread = start(chatting).json()
    post(chatting, type="message", kind="activity", chat=f"t{thread['id']}", text="terminal · ls", remote_id="a1", final=False)
    post(chatting, type="edit", kind="activity", remote_id="a1", text="terminal · ls\nread_file", final=True)
    [listed] = chatting.get("/api/chat/threads", headers=browser(chatting, TOM)).json()
    assert listed["unread"] == 0 and listed["last"] == "hello" and chatting.told == []
    entry = messages(chatting, thread["id"])["messages"][-1]
    assert (entry["kind"], entry["text"], entry["final"]) == ("activity", "terminal · ls\nread_file", True)


def test_search_finds_words_without_case_or_diacritics_in_ones_own_conversations_only(chatting):
    def find(words, email=TOM):
        return chatting.get("/api/chat/search", params={"q": words}, headers=browser(chatting, email)).json()

    mine = start(chatting, "Please check the   ČERTIFICATE on the proxy").json()
    other = start(chatting, "nothing here").json()
    start(chatting, "certificate for Ann", agent="annsbot", email=ANN)
    pull(chatting)
    post(chatting, type="message", chat=f"t{other['id']}", text="x " * 200 + "Straße 100% done_", remote_id="r1")
    post(chatting, type="message", chat=f"t{other['id']}", text="terminal: secretword", remote_id="r2", kind="activity")

    [hit] = find("certificate on")
    assert hit["id"] == mine["id"] and hit["message_id"] and "ČERTIFICATE on the proxy" in hit["match"]
    [deep] = find("strasse 100%")
    assert deep["id"] == other["id"] and deep["match"].startswith("…") and "Straße 100% done_" in deep["match"]
    assert [t["id"] for t in find("certificate", ANN)] != [mine["id"]] and len(find("certificate", ANN)) == 1
    assert find("secretword") == [] and find("   ") == [] and find("_x%") == []
    chatting.patch(f"/api/chat/threads/{other['id']}", json={"title": "Quarterly plan"}, headers=browser(chatting, TOM))
    [named] = find("quarterly")
    assert named["id"] == other["id"] and named["message_id"] is None
    assert chatting.get("/api/chat/search?q=certificate", headers=MCP).status_code == 403
