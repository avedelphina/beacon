"""Open asks: a question one agent put to another is brought up again, in steps, until it is answered:
the one asked is reminded, then the one that waits is told to stop waiting, then people are told."""

import pytest

from backend import asks, board, bus, mailbox, mesh, notify, opstore, policy, scheduler, store
from backend.schemas import Agent, Host

MIN = 60


def _agent(id_, owner=None):
    return Agent.model_validate({"id": id_, "type": "hermes", "host": "h1", "owner": owner,
                                 "reach": {"endpoint": f"http://{id_}.test:9900", "board": True}})


@pytest.fixture
def crew(fleet, monkeypatch):
    monkeypatch.setenv(mesh.SECRET_ENV, "s")
    monkeypatch.setenv(mesh.PUBLIC_URL_ENV, "http://beacon.test:8642")
    store.upsert_host(Host.model_validate({"id": "h1", "address": "10.0.0.1", "ssh": {"user": "u", "key": "/k"}}))
    for agent in (_agent("alpha", "owner@example.com"), _agent("bravo"), _agent("charlie")):
        store.upsert_agent(agent)
    policy.save('rules:\n  - {from: ["alpha"], to: ["bravo", "charlie"]}\n', "test")
    monkeypatch.setattr(mailbox, "deliver_pending", lambda agent: None)
    told = []
    monkeypatch.setattr(notify, "_tell", lambda to, subject, body, **_: told.append((sorted(to), subject, body)))
    return told


def _mail(agent):
    with opstore.connect() as db:
        return [r["body"] for r in db.execute("SELECT body FROM mailbox WHERE recipient = ? AND sender = 'beacon'"
                                               " ORDER BY id", (agent,))]


def _start(ask):
    return ask["created_at"]


def test_a_silent_agent_is_reminded_twice_then_the_asker_is_told_then_people(crew):
    ask = asks.open_ask("alpha", "bravo", "Which key size do we use?", card_id=7)
    start = _start(ask)
    assert asks.remind(now=start + 10 * MIN) == 0 and _mail("bravo") == []

    assert asks.remind(now=start + 31 * MIN) == 1
    first, = _mail("bravo")
    assert "alpha asked you" in first and "Which key size" in first and "reminder 1 of 2" in first
    assert f'ask_close({ask["id"]}, "answered")' in first and "card #7" in first
    assert asks.remind(now=start + 32 * MIN) == 0                    # one step per wait

    assert asks.remind(now=start + 62 * MIN) == 1 and len(_mail("bravo")) == 2
    assert _mail("alpha") == []

    assert asks.remind(now=start + 93 * MIN) == 1
    stop, = _mail("alpha")
    assert "Do not keep waiting" in stop and "bravo has not answered" in stop and "ask_close" in stop
    assert crew == []

    assert asks.remind(now=start + 124 * MIN) == 1
    (people, subject, body), = crew
    assert "owner@example.com" in people and "unanswered" in subject and "alpha asked bravo" in body
    assert asks.remind(now=start + 10 * 3600) == 0                    # told once, and no more


def test_reminders_ride_the_target_own_pull_and_the_ask_goes_quiet_when_closed(crew):
    ask = asks.open_ask("alpha", "bravo", "Is the backup done?")
    late = _start(ask) + 40 * MIN
    assert asks.remind("charlie", now=late) == 0 and _mail("bravo") == []   # someone else's pull
    assert asks.remind("bravo", now=late) == 1

    closed = asks.close(ask["id"], "bravo", "declined", "that is charlie's")
    assert closed["state"] == "declined"
    assert "bravo closed your ask" in _mail("alpha")[-1] and "that is charlie's" in _mail("alpha")[-1]
    assert asks.remind(now=_start(ask) + 5 * 3600) == 0


def test_who_may_close_and_how(crew):
    ask = asks.open_ask("alpha", "bravo", "Question")
    with pytest.raises(asks.AskError, match="no ask"):
        asks.close(ask["id"], "charlie", "answered")
    with pytest.raises(asks.AskError, match="as the asker"):
        asks.close(ask["id"], "alpha", "declined")
    with pytest.raises(asks.AskError, match="as the one asked"):
        asks.close(ask["id"], "bravo", "withdrawn")
    assert asks.close(ask["id"], "alpha", "answered")["state"] == "answered"
    assert _mail("alpha") == []                                        # the asker closed it: nothing to tell
    with pytest.raises(asks.AskError, match="answered already"):
        asks.close(ask["id"], "alpha", "withdrawn")


def test_an_ask_is_a_way_to_reach_so_the_access_policy_decides(crew):
    with pytest.raises(asks.AskError, match="may not call"):
        asks.open_ask("bravo", "alpha", "Hello?")
    with pytest.raises(asks.AskError, match="not an agent"):
        asks.open_ask("alpha", "nobody", "Hello?")
    with pytest.raises(asks.AskError, match="yourself"):
        asks.open_ask("alpha", "alpha", "Hello?")
    ask = asks.open_ask("alpha", "bravo", "Hello?")
    assert asks.open_ask("alpha", "bravo", "Hello?")["id"] == ask["id"]  # the same question is the same ask
    policy.save('rules: []\n', "test")                                    # no longer allowed: no reminder goes out
    assert asks.remind(now=_start(ask) + 40 * MIN) == 0 and _mail("bravo") == []
    assert asks.list_asks("alpha") == []                                  # and it is closed, not nagging


def test_too_many_open_asks_is_a_loop(crew):
    for n in range(asks.MAX_OPEN):
        asks.open_ask("alpha", "bravo", f"Question {n}")
    with pytest.raises(asks.AskError, match="open asks"):
        asks.open_ask("alpha", "charlie", "One more")


def _relay_without_answer(monkeypatch):
    def slow(*args, **kwargs):
        raise bus.Unreachable("no answer in time", uncertain=True)
    monkeypatch.setattr(bus, "call", slow)


def test_a_relayed_message_with_no_answer_is_an_ask_until_the_answer_comes(crew, monkeypatch):
    _relay_without_answer(monkeypatch)
    task = mailbox.send("alpha", "bravo", "Can you check the relay config?", "ctx-1")
    assert task["state"] == "TASK_STATE_WORKING"
    ask, = asks.list_asks("alpha")
    assert ask["target"] == "bravo" and ask["mailbox_id"] == int(task["task_id"].removeprefix("mbx-"))

    assert asks.remind(now=ask["created_at"] + 40 * MIN) == 1
    assert "Can you check the relay config?" in _mail("bravo")[-1]

    mailbox._record_result(ask["mailbox_id"], "yes, done")                  # the answer arrives by push
    assert asks.remind(now=ask["created_at"] + 80 * MIN) == 0
    assert asks.list_asks("alpha") == [] and asks.list_asks("alpha", include_closed=True)[0]["state"] == "answered"


def test_a_message_beacon_cannot_deliver_yet_is_not_nagged(crew, monkeypatch):
    def down(*args, **kwargs):
        raise bus.Unreachable("connection refused", transient=True)
    monkeypatch.setattr(bus, "call", down)
    mailbox.send("alpha", "bravo", "Are you there?", "ctx-1")
    assert asks.list_asks("alpha") == []                                    # held: nobody has it, so nobody is asked


def test_beacon_as_caller_is_not_tracked(crew, monkeypatch):
    _relay_without_answer(monkeypatch)
    mailbox.send(mesh.BEACON_PEER, "bravo", "From an MCP client", None)
    assert asks.list_asks(mesh.BEACON_PEER) == []


def test_the_scheduler_tick_runs_the_asks(crew, monkeypatch):
    calls = []
    monkeypatch.setattr(asks, "remind", lambda: calls.append(1))
    scheduler.housekeeping()
    assert calls == [1]


def test_a_card_waiting_on_a_silent_agent_also_tells_the_agent_that_waits(crew, monkeypatch):
    card = board.create_card("beacon", "Pick the key size", assignee="alpha", state="doing")
    board.update_card("alpha", card["id"], state="blocked", blocked_reason="waiting", waiting_on="bravo")
    day = 86400
    with opstore.connect() as db:
        db.execute("UPDATE cards SET updated_at = 0, created_at = 0 WHERE id = ?", (card["id"],))
        db.execute("DELETE FROM mailbox")
    board.remind(now=1.1 * day)                                        # bravo: reminder 1
    board.remind(now=2.2 * day)                                        # reminder 2
    assert _mail("alpha") == []
    board.remind(now=3.3 * day)                                        # people; and alpha is told to stop waiting
    stop, = _mail("alpha")
    assert "has waited on bravo" in stop and "Do not keep waiting" in stop
    board.remind(now=9 * day)
    assert len(_mail("alpha")) == 1                                    # once
