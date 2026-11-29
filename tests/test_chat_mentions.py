"""An owner bringing another of their agents into a conversation with "@name" (backend/chat.py)."""

import pytest

from backend import chat, policy, store
from backend.schemas import Agent
from tests.test_app_devices import ANN, TOM, secured  # noqa: F401 (fixtures)
from tests.test_chat import agent_headers, browser, chatting, messages, post, start  # noqa: F401


@pytest.fixture
def two(chatting):
    """tom owns tombot and helper; annsbot is ann's."""
    store.upsert_agent(Agent.model_validate({"id": "helper", "type": "hermes", "host": "h1", "owner": TOM,
                                             "reach": {"endpoint": "http://helper.test:9900", "chat": True}}))
    return chatting


def waiting(client, agent):
    return client.get(f"/mesh/{agent}/chat", headers=agent_headers(agent)).json()["messages"]


def take(client, agent):
    got = waiting(client, agent)
    post(client, agent, type="receipt", ids=[m["id"] for m in got])
    return got


def say(client, thread, text):
    return client.post(f"/api/chat/threads/{thread}/messages", json={"text": text}, headers=browser(client, TOM)).json()


def agent_says(client, agent, thread, text, remote):
    post(client, agent, type="message", chat=f"t{thread}", text=text, remote_id=remote)


def conversation(client):
    thread = start(client, "How is the backup?").json()["id"]
    take(client, "tombot")
    agent_says(client, "tombot", thread, "It failed at 02:00.", "a1")
    return thread


def test_a_mention_goes_to_that_agent_with_what_was_said_quoted(two):
    thread = conversation(two)
    sent = say(two, thread, "@helper what do you think?")
    assert sent["agent"] == "helper" and waiting(two, "tombot") == []
    [got] = take(two, "helper")
    assert got["chat"] == f"t{thread}" and got["text"] == "@helper what do you think?"
    assert got["context"] == [{"who": "owner", "text": "How is the backup?"}, {"who": "tombot", "text": "It failed at 02:00."}]
    agent_says(two, "helper", thread, "Check the disk.", "h1")
    post(two, "helper", type="edit", remote_id="h1", text="Check the disk first.")
    last = messages(two, thread)["messages"][-1]
    assert (last["agent"], last["text"]) == ("helper", "Check the disk first.")
    # Back to the thread's own agent: it is told what it missed, and only that.
    say(two, thread, "And you?")
    [got] = take(two, "tombot")
    assert [(c["who"], c["text"]) for c in got["context"]] == [("owner", "@helper what do you think?"), ("helper", "Check the disk first.")]
    say(two, thread, "Thanks")
    assert take(two, "tombot")[0]["context"] == []


def test_a_plain_conversation_carries_no_context(two):
    thread = conversation(two)
    say(two, thread, "Retry it.")
    assert take(two, "tombot")[0]["context"] == []


def test_the_policy_decides_whose_words_travel(two):
    thread = conversation(two)
    policy.save('rules:\n  - {from: ["helper"], to: ["tombot"]}\n', "test")  # not the other way
    say(two, thread, "@helper look")
    [got] = take(two, "helper")
    assert got["context"] == [{"who": "owner", "text": "How is the backup?"}, {"who": "tombot", "text": None}]
    assert "02:00" not in str(got)


def test_only_the_owners_own_chat_agents_can_be_mentioned(two):
    thread = conversation(two)
    for text in ("@annsbot look", "@worker look", "@nobody look", "mail me@helper.example.com"):
        assert say(two, thread, text)["agent"] is None
    assert waiting(two, "helper") == [] and len(take(two, "tombot")) == 4
    assert two.get("/mesh/annsbot/chat", headers=agent_headers("annsbot")).json()["messages"] == []


def test_an_agents_own_mention_does_nothing(two):
    thread = conversation(two)
    agent_says(two, "tombot", thread, "@helper please take over", "a2")
    assert waiting(two, "helper") == []


def test_an_agent_not_brought_in_cannot_write_into_the_thread(two):
    thread = conversation(two)
    agent_says(two, "helper", thread, "uninvited", "h9")
    assert "uninvited" not in [m["text"] for m in messages(two, thread)["messages"]]  # it went to helper's home thread


def test_two_mentioned_each_take_it_once(two):
    thread = conversation(two)
    sent = say(two, thread, "@helper @tombot compare notes")
    assert sent["agent"] == "helper,tombot"
    take(two, "helper")
    state = lambda: next(m["state"] for m in messages(two, thread)["messages"] if m["id"] == sent["id"])
    assert state() == "queued" and waiting(two, "helper") == []
    take(two, "tombot")
    assert state() == "delivered"


def test_stop_reaches_everyone_and_approve_only_the_last_speaker(two):
    thread = conversation(two)
    say(two, thread, "@helper run it")
    take(two, "helper")
    agent_says(two, "helper", thread, "requires approval /approve", "h1")
    say(two, thread, "/approve")
    assert [m["text"] for m in take(two, "helper")] == ["/approve"] and waiting(two, "tombot") == []
    say(two, thread, "/stop")
    assert [m["text"] for m in take(two, "helper")] == ["/stop"] and [m["text"] for m in take(two, "tombot")] == ["/stop"]


def test_the_notice_names_who_wrote_and_opens_the_conversation(two):
    thread = conversation(two)
    say(two, thread, "@helper hi")
    take(two, "helper")
    two.told.clear()
    from backend import opstore
    with opstore.connect() as db:
        db.execute("UPDATE chat_threads SET notified = 0, read_at = 0")
    agent_says(two, "helper", thread, "hello", "h1")
    args, kwargs = two.told[-1]
    assert args[1] == "helper sent you a message" and kwargs["about"] == {"agent": "tombot", "thread": thread, "from": "helper"}
