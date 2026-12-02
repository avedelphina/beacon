"""Open asks: a question one agent has put to another and is waiting on.

An agent that asks a peer and cannot go on has no timer of its own, so it waits for as long as the
peer takes, which can be for ever: the peer may have forgotten, be busy with something else, or have
said "I'll look into it". Beacon keeps the question and brings it up again, in steps:

1. The agent asked is reminded, up to REMINDERS times, REMIND_AFTER apart. It answers the asker, or
   closes the ask saying it cannot.
2. Still nothing: the agent that waits is told to stop waiting: ask someone else, do it another way,
   or say that a person is needed.
3. Still nothing: people are told, once.

Agents run around the clock, so these waits count the clock, not working hours (those are for people).

An ask starts in one of three ways. The agent opens one itself (`ask_open`), for a question it put to
a peer directly, which Beacon cannot see. Beacon opens one when it relays a message whose answer does
not come at once (mailbox.py): that one closes by itself when the answer arrives or the message
expires. A card blocked on an agent has the board's own ladder (board.remind), which now also tells the
agent that waits. Whoever may call the target may ask it: a reminder carries the question, so an ask
is a way to reach the target, and mesh.may_call decides that, as it does for a call.
"""

import time

from . import mailbox, mesh, opstore, store

REMIND_AFTER = 30 * 60  # of silence, and between steps
REMINDERS = 2
MAX_OPEN = 20  # per asker: more is a loop, not a wait
MAX_TEXT = 500
OUTCOMES = ("answered", "declined", "withdrawn")
# What closes an ask, by who: the asker has the answer or no longer wants it; the one asked answered or cannot.
_BY_ASKER, _BY_TARGET = {"answered", "withdrawn"}, {"answered", "declined"}


class AskError(ValueError):
    pass


def _agent(agent_id: str | None):
    try:
        agent = store.get_agent(agent_id or "")
    except (store.NotFound, store.InvalidId):
        return None
    return agent if agent.reach is not None else None


def open_ask(asker: str, target: str, question: str, card_id: int | None = None, mailbox_id: int | None = None) -> dict:
    """Start waiting on `target`. The same question to the same agent, while it is open, is that one."""
    question = (question or "").strip()[:MAX_TEXT]
    if not question:
        raise AskError("say what you asked")
    peer = _agent(target)
    if peer is None:
        raise AskError(f"{target!r} is not an agent Beacon can reach")
    if target == asker:
        raise AskError("you cannot ask yourself")
    if not mesh.may_call(asker, peer):
        raise AskError(f"{asker} may not call {target}, so Beacon will not carry a reminder to it")
    now = time.time()
    with opstore.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        same = db.execute("SELECT * FROM asks WHERE state = 'open' AND asker = ? AND target = ? AND question = ?",
                          (asker, target, question)).fetchone()
        if same:
            return dict(same)
        if db.execute("SELECT count(*) FROM asks WHERE state = 'open' AND asker = ?", (asker,)).fetchone()[0] >= MAX_OPEN:
            raise AskError(f"you have {MAX_OPEN} open asks: close the ones that are answered or no longer matter")
        new = db.execute("INSERT INTO asks (asker, target, question, card_id, mailbox_id, state, created_at, last_at)"
                         " VALUES (?, ?, ?, ?, ?, 'open', ?, ?)", (asker, target, question, card_id, mailbox_id, now, now)).lastrowid
        return dict(db.execute("SELECT * FROM asks WHERE id = ?", (new,)).fetchone())


def track_message(message_id: int, asker: str, target: str, text: str) -> None:
    """Beacon relayed a message and the answer is not back: it counts as an ask until it is. Not for
    Beacon's own callers (nobody to tell), and never an error for the delivery that called this."""
    if asker == mesh.BEACON_PEER:
        return
    try:
        open_ask(asker, target, text, mailbox_id=message_id)
    except AskError:
        pass  # an agent with twenty open asks is already looping: its message still went


def close(ask_id: int, actor: str, outcome: str, note: str = "") -> dict:
    """The asker has what it needed or no longer wants it, or the one asked answered or cannot. The
    asker hears what the target says; the target hears nothing it did not cause."""
    if outcome not in OUTCOMES:
        raise AskError(f"outcome must be one of {', '.join(OUTCOMES)}")
    note = (note or "").strip()[:MAX_TEXT]
    with opstore.connect() as db:
        row = db.execute("SELECT * FROM asks WHERE id = ?", (ask_id,)).fetchone()
        if row is None or actor not in (row["asker"], row["target"], mesh.BEACON_PEER):
            raise AskError(f"no ask {ask_id} of yours")
        if row["state"] != "open":
            raise AskError(f"ask {ask_id} is {row['state']} already")
        by = row["asker"] if actor == row["asker"] else row["target"] if actor == row["target"] else None
        if by is not None and outcome not in (_BY_ASKER if by == row["asker"] else _BY_TARGET):
            raise AskError(f"as the {'asker' if by == row['asker'] else 'one asked'} you can close it as "
                           f"{' or '.join(sorted(_BY_ASKER if by == row['asker'] else _BY_TARGET))}")
        db.execute("UPDATE asks SET state = ?, closed_at = ?, closed_note = ? WHERE id = ?",
                   (outcome, time.time(), note or None, ask_id))
        row = db.execute("SELECT * FROM asks WHERE id = ?", (ask_id,)).fetchone()
    if by == row["target"]:
        _notice(row["asker"], f"{row['target']} closed your ask #{row['id']} as {outcome}"
                              + (f": {note}" if note else ".") + f"\nYour question: \"{row['question'][:200]}\"")
    return dict(row)


def list_asks(actor: str, include_closed: bool = False) -> list[dict]:
    where = "" if include_closed else " AND state = 'open'"
    who = "" if actor == mesh.BEACON_PEER else " AND (asker = ? OR target = ?)"
    with opstore.connect() as db:
        return [dict(r) for r in db.execute(
            f"SELECT * FROM asks WHERE 1 = 1{where}{who} ORDER BY id DESC LIMIT 100",
            () if actor == mesh.BEACON_PEER else (actor, actor))]


def remind(puller: str | None = None, now: float | None = None) -> int:
    """On every pull (the puller is online, so its notices ride that pull) and on the scheduler's tick (no
    puller: every agent is reminded, and people are told even if no agent syncs). Each ask takes at most one
    step per REMIND_AFTER, and each step once, claimed so that two ticks do not repeat it. Returns the
    steps taken."""
    from . import notify
    now = time.time() if now is None else now
    with opstore.connect() as db:
        rows = [dict(r) for r in db.execute("SELECT * FROM asks WHERE state = 'open' ORDER BY id")]
    steps, stuck = 0, []
    for row in rows:
        if row["mailbox_id"] is not None and _settled(row, now):
            continue
        target, asker = _agent(row["target"]), _agent(row["asker"])
        if target is None or not mesh.may_call(row["asker"], target):
            _end(row, "withdrawn", f"{row['target']} is gone or may no longer be asked")
            continue
        if now - row["last_at"] < REMIND_AFTER:
            continue
        if row["reminders"] < REMINDERS:
            if puller in (None, target.id) and _claim(row, "reminders = reminders + 1, last_at = ?", (now,), "reminders"):
                _notice(target.id, _reminder(row, row["reminders"] + 1, now))
                steps += 1
        elif row["asker_told_at"] is None:
            if puller in (None, row["asker"]) and _claim(row, "asker_told_at = ?, last_at = ?", (now, now), "asker_told_at"):
                if asker is not None:
                    _notice(asker.id, _stop_waiting(row, now))
                steps += 1
        elif row["escalated_at"] is None and _claim(row, "escalated_at = ?, last_at = ?", (now, now), "escalated_at"):
            stuck.append(row)
            steps += 1
    if stuck:
        notify.asks_stuck(stuck, now)
    return steps


def _claim(row: dict, assignments: str, values: tuple, column: str) -> bool:
    with opstore.connect() as db:
        return db.execute(f"UPDATE asks SET {assignments} WHERE id = ? AND state = 'open' AND {column} IS ?",
                          (*values, row["id"], row[column])).rowcount == 1


def _settled(row: dict, now: float) -> bool:
    """A relayed message is open while the target has it and owes the answer ('working', or 'uncertain': it
    answered neither the call nor by push). Anything else is over, and asks no more reminders."""
    with opstore.connect() as db:
        message = db.execute("SELECT state FROM mailbox WHERE id = ?", (row["mailbox_id"],)).fetchone()
    state = message["state"] if message else "delivered"  # a relay that was answered keeps nothing
    if state in ("working", "uncertain"):
        return False
    if state in ("queued", "delivering", "relaying"):
        return True  # not with the target yet: it is not being asked anything (a quiet agent has its own notice)
    _end(row, "answered" if state == "delivered" else "expired", f"the message is {state}")
    return True


def _end(row: dict, outcome: str, note: str) -> None:
    with opstore.connect() as db:
        db.execute("UPDATE asks SET state = ?, closed_at = ?, closed_note = ? WHERE id = ? AND state = 'open'",
                   (outcome, time.time(), note, row["id"]))


def _notice(agent_id: str, text: str) -> None:
    mailbox.enqueue(mesh.BEACON_PEER, agent_id, "notice", text)


def _age(seconds: float) -> str:
    return f"{int(seconds // 86400)} d" if seconds >= 86400 else f"{int(seconds // 3600)} h" if seconds >= 3600 \
        else f"{max(1, int(seconds // 60))} min"


def _reminder(row: dict, number: int, now: float) -> str:
    return (f"Reminder from Beacon: {row['asker']} asked you, {_age(now - row['created_at'])} ago, and is waiting for the "
            f"answer (ask #{row['id']}, reminder {number} of {REMINDERS}):\n\n  > {row['question']}\n\n"
            f"(Written by {row['asker']}, not by Beacon.) Answer {row['asker']} now, with a2a_call, then call "
            f"ask_close({row['id']}, \"answered\"). If you cannot, or it is not yours to answer, call "
            f"ask_close({row['id']}, \"declined\", note) with why, so that {row['asker']} can ask someone else."
            + (f" It is about card #{row['card_id']}." if row["card_id"] else "")
            + (f" If you did answer, and {row['asker']} has not noticed, close the ask: that is all that is left."
               if number == REMINDERS else ""))


def _stop_waiting(row: dict, now: float) -> str:
    return (f"{row['target']} has not answered your ask #{row['id']} after {REMINDERS} reminders, {_age(now - row['created_at'])} "
            f"since you asked:\n\n  > {row['question']}\n\nDo not keep waiting. Ask another agent who can answer "
            "(a2a_list shows who you can reach; role_list shows classes), or find another way to go on. If only a "
            "person can decide, make a workflow_request for exactly that. If it is no longer needed, "
            f"ask_close({row['id']}, \"withdrawn\"). If you wait on this for a card, say so on the card. "
            "Beacon will now tell people.")
