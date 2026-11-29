"""Hermes's own command approvals, answered by the agent's owner in the app.

Hermes asks before a dangerous command and waits (a few minutes, then refuses). Where the agent has
`reach.chat_approvals`, its chat plugin passes each such question here, from whatever conversation it
arose in, and the owner answers "once" or "deny". Beacon asks nothing of its own: it relays what
Hermes already asks. This is not a workflow request and answers none.

- Owner only, like chat (backend/chat.py): not operators, not AI clients. Approving from the app takes
  Face ID for that very request; denying does not, since it only takes something away.
- "once" or "deny" only: nothing here can make Hermes remember a yes.
- A command too long to show whole can only be denied.
- The notification names the agent, never the command.
- Opt-in per agent, because a command may come from someone else's conversation with it.
"""

import time
import unicodedata

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from . import audit, chat, notify, opstore, store
from .clearances import clearance_for

MAX_COMMAND = 8000
MAX_PER_HOUR = 30          # per agent: more than this is a loop, not questions
MAX_SECONDS = 24 * 3600    # whatever the agent says its timeout is
SHOW_ENDED = 10 * 60       # how long an ended one stays in the list, so the answer's effect is seen
OUTCOMES = frozenset({"approved", "denied", "expired", "elsewhere"})


def enabled(agent) -> bool:
    return chat.enabled(agent) and agent.reach.chat_approvals


def visible(text: str) -> str:
    """The command with nothing hidden: control and direction characters, which can make it read as
    something else, are written out."""
    return "".join(c if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cf", "Zl", "Zp")
                   else f"\\u{ord(c):04x}" for c in text)


def raised(agent, request_id: str, command: str, reason: str, platform: str, asked_by: str,
           seconds: float) -> tuple[int, str] | None:
    """Store what the agent's Hermes asks; (id, owner) when it is new."""
    if not enabled(agent):
        raise chat.ChatError(409, "command approvals are off for this agent")
    if not request_id or not command.strip():
        raise chat.ChatError(400, "an approval needs its request id and the command")
    now = time.time()
    shown = visible(command)
    with opstore.connect() as db:
        if db.execute("SELECT 1 FROM hermes_approvals WHERE agent = ? AND request_id = ?",
                      (agent.id, request_id)).fetchone():
            return None  # sent again after a lost answer
        count = db.execute("SELECT COUNT(*) FROM hermes_approvals WHERE agent = ? AND created_at > ?",
                           (agent.id, now - 3600)).fetchone()[0]
        if count >= MAX_PER_HOUR:
            raise chat.ChatError(429, "too many approvals in an hour")
        owner = agent.owner.casefold()
        row_id = db.execute(
            "INSERT INTO hermes_approvals (agent, owner, request_id, command, cut, reason, platform, asked_by,"
            " created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (agent.id, owner, request_id, shown[:MAX_COMMAND], int(len(shown) > MAX_COMMAND), visible(reason)[:500],
             visible(platform)[:40], visible(asked_by)[:100], now, now + min(max(seconds, 0), MAX_SECONDS))).lastrowid
    return row_id, owner


def settled(agent, request_id: str, outcome: str) -> None:
    """How the agent says it ended."""
    with opstore.connect() as db:
        db.execute("UPDATE hermes_approvals SET outcome = ? WHERE agent = ? AND request_id = ? AND outcome IS NULL",
                   (outcome if outcome in OUTCOMES else "elsewhere", agent.id, request_id))


def answers(agent) -> list[dict]:
    """The owner's answers the plugin has not had yet; each is handed out once."""
    if not enabled(agent):
        return []
    with opstore.connect() as db:
        rows = db.execute("SELECT id, request_id, choice FROM hermes_approvals WHERE agent = ? AND owner = ?"
                          " AND choice IS NOT NULL AND sent = 0 AND outcome IS NULL AND expires_at > ?",
                          (agent.id, agent.owner.casefold(), time.time())).fetchall()
        db.executemany("UPDATE hermes_approvals SET sent = 1 WHERE id = ?", [(r["id"],) for r in rows])
    return [{"request_id": r["request_id"], "choice": r["choice"]} for r in rows]


def _state(row, now: float) -> str:
    if row["outcome"]:
        return row["outcome"]
    if now >= row["expires_at"]:
        return "expired"
    return "answering" if row["choice"] else "pending"


def _view(row, now: float) -> dict:
    return {"id": row["id"], "agent": row["agent"], "command": row["command"], "cut": bool(row["cut"]),
            "reason": row["reason"], "platform": row["platform"], "asked_by": row["asked_by"],
            "created_at": row["created_at"], "expires_at": row["expires_at"], "state": _state(row, now)}


def _mine(email: str) -> set[str]:
    return {a.id for a in store.list_agents() if a.owner and a.owner.casefold() == email and enabled(a)}


def listing(email: str) -> list[dict]:
    """This person's, waiting first, then what ended in the last few minutes."""
    now, mine = time.time(), _mine(email)
    with opstore.connect() as db:
        rows = db.execute("SELECT * FROM hermes_approvals WHERE owner = ? AND created_at > ? ORDER BY id DESC",
                          (email, now - MAX_SECONDS)).fetchall()
    out = [_view(r, now) for r in rows if r["agent"] in mine]
    return sorted([v for v in out if v["state"] in ("pending", "answering") or v["created_at"] > now - SHOW_ENDED],
                  key=lambda v: v["state"] != "pending")


def pending_count(email: str) -> int:
    return sum(v["state"] == "pending" for v in listing(email.casefold()))


def answer(email: str, approval_id: int, choice: str) -> dict:
    now = time.time()
    with opstore.connect() as db:
        row = db.execute("SELECT * FROM hermes_approvals WHERE id = ? AND owner = ?", (approval_id, email)).fetchone()
    if row is None or row["agent"] not in _mine(email):
        raise chat.ChatError(404, "no such approval")
    if choice == "once" and row["cut"]:
        raise chat.ChatError(409, "this command is too long to show whole: deny it, or answer where it was asked")
    with opstore.connect() as db:
        taken = db.execute("UPDATE hermes_approvals SET choice = ? WHERE id = ? AND choice IS NULL AND outcome IS NULL"
                           " AND expires_at > ?", (choice, approval_id, now)).rowcount
        row = db.execute("SELECT * FROM hermes_approvals WHERE id = ?", (approval_id,)).fetchone()
    if not taken:
        raise chat.ChatError(409, f"already {_state(row, now)}")
    return _view(row, now)


# --- routes -------------------------------------------------------------------

router = APIRouter()


class Answer(BaseModel):
    choice: str = Field(pattern="^(once|deny)$")


@router.get("/api/hermes-approvals")
def list_approvals(request: Request) -> list[dict]:
    # Without chat's grant: seeing what waits, like a request, is not commanding anything.
    return chat._answer(lambda: listing(chat._person(request, unlock=True)))


@router.post("/api/hermes-approvals/{approval_id}")
def answer_approval(approval_id: int, body: Answer, request: Request) -> dict:
    def work():
        email = chat._person(request, unlock=True)
        if body.choice == "once" and getattr(request.state, "app_device", None) and not getattr(
                request.state, "app_verified", False):
            raise chat.ChatError(403, "confirm with Face ID or Touch ID in the app")
        done = answer(email, approval_id, body.choice)
        clearance, _ = clearance_for("answer_hermes_approval")
        # That it was answered, not the command: that may be from a private conversation.
        audit.record(store.ACTOR.get(), audit.VIA.get(), "answer_hermes_approval", clearance.name, done["agent"],
                     f"{'approved once' if body.choice == 'once' else 'denied'} a command Hermes asked about")
        return done
    return chat._answer(work)
