"""What an agent's Hermes waits on, answered by its owner in the app: command approvals, and the
questions of its `clarify` tool.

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

Questions work the same way, with two differences. One asked in a Beacon conversation is the owner's
own and needs no opt-in (it only adds buttons there). And an answer takes the chat's Face ID grant,
as writing in the chat does: it can well be the go-ahead for something. Options are answered by
number, so the host maps them back to Hermes's own words.
"""

import json
import re
import time
import unicodedata

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from . import audit, chat, notify, opstore, store, yolo
from .clearances import clearance_for

MAX_COMMAND = 8000
MAX_PER_HOUR = 30          # per agent: more than this is a loop, not questions
MAX_PER_HOUR_YOLO = 600    # nobody is asked while yolo mode is on, so a long job may raise many
MAX_SECONDS = 24 * 3600    # whatever the agent says its timeout is
SHOW_ENDED = 10 * 60       # how long an ended one stays in the list, so the answer's effect is seen
OUTCOMES = frozenset({"approved", "denied", "answered", "expired", "elsewhere"})
MAX_CHOICES = 12


def enabled(agent) -> bool:
    return chat.enabled(agent) and agent.reach.chat_approvals


def visible(text: str) -> str:
    """The command with nothing hidden: control and direction characters, which can make it read as
    something else, are written out."""
    return "".join(c if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cf", "Zl", "Zp")
                   else f"\\u{ord(c):04x}" for c in text)


def _allowed(agent, kind: str, platform: str) -> bool:
    """Whether the owner gets this one: a question in a Beacon conversation is theirs already."""
    return enabled(agent) or (kind == "question" and platform == "beacon" and chat.enabled(agent))


def raised(agent, request_id: str, command: str, reason: str, platform: str, asked_by: str,
           seconds: float, kind: str = "command", choices: list | None = None, multi: bool = False,
           chat_id: str = "") -> tuple[int, str] | None:
    """Store what the agent's Hermes asks; (id, owner) when it is new."""
    if not _allowed(agent, kind, platform):
        raise chat.ChatError(409, f"{kind}s are not passed to this agent's owner")
    if not request_id or not command.strip():
        raise chat.ChatError(400, "it needs its request id and the text")
    if choices is not None and (len(choices) > MAX_CHOICES or not all(isinstance(c, str) for c in choices)):
        raise chat.ChatError(400, "too many options, or not text")
    now = time.time()
    shown = visible(command)
    options = json.dumps([visible(c)[:MAX_COMMAND] for c in choices]) if choices else None
    with opstore.connect() as db:
        if db.execute("SELECT 1 FROM hermes_approvals WHERE agent = ? AND request_id = ?",
                      (agent.id, request_id)).fetchone():
            return None  # sent again after a lost answer
        count = db.execute("SELECT COUNT(*) FROM hermes_approvals WHERE agent = ? AND created_at > ?",
                           (agent.id, now - 3600)).fetchone()[0]
        yolo_on = bool(agent.owner) and enabled(agent) and yolo.until(db, agent) is not None
        if count >= (MAX_PER_HOUR_YOLO if yolo_on else MAX_PER_HOUR):
            raise chat.ChatError(429, "too many approvals in an hour")
        owner = agent.owner.casefold()
        # Yolo mode says "once" for the owner. Not to a command too long to be shown whole, and not to
        # one that may come from a guest: while the operator may help, a Beacon conversation may be theirs.
        auto = (yolo_on and kind == "command" and len(shown) <= MAX_COMMAND and not re.fullmatch(r"g\d{1,12}", chat_id)
                and not (platform == "beacon" and chat.help_until(db, agent)))
        row_id = db.execute(
            "INSERT INTO hermes_approvals (agent, owner, request_id, command, cut, reason, platform, asked_by,"
            " created_at, expires_at, kind, choices, multi, thread_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (agent.id, owner, request_id, shown[:MAX_COMMAND], int(len(shown) > MAX_COMMAND), visible(reason)[:500],
             visible(platform)[:40], visible(asked_by)[:100], now, now + min(max(seconds, 0), MAX_SECONDS), kind,
             options, int(multi and bool(options)), _thread_of(db, agent, owner, chat_id) if platform == "beacon" else None)
        ).lastrowid
        if auto:
            db.execute("UPDATE hermes_approvals SET choice = 'once' WHERE id = ?", (row_id,))
    if auto:
        # As for a person's answer: that it was answered, not the command.
        yolo.record(agent, "answer_hermes_approval", "approved once by yolo mode a command Hermes asked about")
        return None  # nobody to notify
    return row_id, owner


def _thread_of(db, agent, owner: str, chat_id: str) -> int | None:
    """The Beacon conversation behind the plugin's chat id ("t12", or the home channel)."""
    if re.fullmatch(r"g\d{1,12}", chat_id):
        return None  # a guest's conversation: what waits there waits for the owner, outside it
    found = re.fullmatch(r"t(\d{1,12})", chat_id)
    if found:
        row = db.execute("SELECT id FROM chat_threads WHERE id = ? AND owner = ?", (int(found[1]), owner)).fetchone()
    else:
        row = db.execute("SELECT id FROM chat_threads WHERE agent = ? AND owner = ? AND origin = 'home'",
                         (agent.id, owner)).fetchone()
    return row["id"] if row else None


def settled(agent, request_id: str, outcome: str) -> None:
    """How the agent says it ended."""
    with opstore.connect() as db:
        db.execute("UPDATE hermes_approvals SET outcome = ? WHERE agent = ? AND request_id = ? AND outcome IS NULL",
                   (outcome if outcome in OUTCOMES else "elsewhere", agent.id, request_id))


def answers(agent) -> tuple[list[dict], list[dict]]:
    """(approvals, questions): the owner's answers the plugin has not had yet; each handed out once."""
    if not chat.enabled(agent):
        return [], []
    with opstore.connect() as db:
        rows = [r for r in db.execute(
            "SELECT * FROM hermes_approvals WHERE agent = ? AND owner = ? AND choice IS NOT NULL AND sent = 0"
            " AND outcome IS NULL AND expires_at > ?", (agent.id, agent.owner.casefold(), time.time()))
            if _allowed(agent, r["kind"], r["platform"])]
        db.executemany("UPDATE hermes_approvals SET sent = 1 WHERE id = ?", [(r["id"],) for r in rows])
    return ([{"request_id": r["request_id"], "choice": r["choice"]} for r in rows if r["kind"] == "command"],
            [{"request_id": r["request_id"], **json.loads(r["answer"])} for r in rows if r["kind"] == "question"])


def _state(row, now: float) -> str:
    if row["outcome"]:
        return row["outcome"]
    if now >= row["expires_at"]:
        return "expired"
    return "answering" if row["choice"] else "pending"


def _view(row, now: float) -> dict:
    common = {"id": row["id"], "agent": row["agent"], "platform": row["platform"], "asked_by": row["asked_by"],
              "created_at": row["created_at"], "expires_at": row["expires_at"], "state": _state(row, now)}
    if row["kind"] == "question":
        return common | {"question": row["command"], "choices": json.loads(row["choices"] or "[]"),
                         "multi": bool(row["multi"]), "thread_id": row["thread_id"]}
    return common | {"command": row["command"], "cut": bool(row["cut"]), "reason": row["reason"]}


def _mine(email: str) -> dict:
    return {a.id: a for a in store.list_agents() if a.owner and a.owner.casefold() == email and chat.enabled(a)}


def listing(email: str, kind: str = "command") -> list[dict]:
    """This person's, waiting first, then what ended in the last few minutes."""
    now, mine = time.time(), _mine(email)
    with opstore.connect() as db:
        rows = db.execute("SELECT * FROM hermes_approvals WHERE owner = ? AND kind = ? AND created_at > ? ORDER BY id DESC",
                          (email, kind, now - MAX_SECONDS)).fetchall()
    out = [_view(r, now) for r in rows if r["agent"] in mine and _allowed(mine[r["agent"]], kind, r["platform"])]
    return sorted([v for v in out if v["state"] in ("pending", "answering") or v["created_at"] > now - SHOW_ENDED],
                  key=lambda v: v["state"] != "pending")


def pending_count(email: str) -> int:
    """For the badge. A question in a Beacon conversation is counted already, as an unread message."""
    email = email.casefold()
    return (sum(v["state"] == "pending" for v in listing(email))
            + sum(v["state"] == "pending" and v["platform"] != "beacon" for v in listing(email, "question")))


def _waiting(email: str, row_id: int, kind: str):
    """The row, if it is this person's to answer."""
    mine = _mine(email)
    with opstore.connect() as db:
        row = db.execute("SELECT * FROM hermes_approvals WHERE id = ? AND owner = ? AND kind = ?",
                         (row_id, email, kind)).fetchone()
    if row is None or row["agent"] not in mine or not _allowed(mine[row["agent"]], kind, row["platform"]):
        raise chat.ChatError(404, "no such approval" if kind == "command" else "no such question")
    return row


def _take(row_id: int, choice: str, given: str | None) -> dict:
    """The first answer, or a refusal saying how it stands."""
    now = time.time()
    with opstore.connect() as db:
        taken = db.execute("UPDATE hermes_approvals SET choice = ?, answer = ? WHERE id = ? AND choice IS NULL"
                           " AND outcome IS NULL AND expires_at > ?", (choice, given, row_id, now)).rowcount
        row = db.execute("SELECT * FROM hermes_approvals WHERE id = ?", (row_id,)).fetchone()
    if not taken:
        raise chat.ChatError(409, f"already {_state(row, now)}")
    return _view(row, now)


def answer(email: str, approval_id: int, choice: str) -> dict:
    row = _waiting(email, approval_id, "command")
    if choice == "once" and row["cut"]:
        raise chat.ChatError(409, "this command is too long to show whole: deny it, or answer where it was asked")
    return _take(approval_id, choice, None)


def reply(email: str, question_id: int, picked: list[int], text: str, skip: bool) -> dict:
    """A question's answer: options by number, words of one's own, or skip. Exactly one of them."""
    row = _waiting(email, question_id, "question")
    options = json.loads(row["choices"] or "[]")
    text = text.strip()
    if sum((bool(picked), bool(text), skip)) != 1:
        raise chat.ChatError(400, "pick, write, or skip: one of them")
    if picked:
        if len(set(picked)) != len(picked) or not all(0 <= i < len(options) for i in picked):
            raise chat.ChatError(400, "no such option")
        if len(picked) > 1 and not row["multi"]:
            raise chat.ChatError(400, "this question takes one option")
    given = {"picked": picked} if picked else {"text": text} if text else {"skip": True}
    return _take(question_id, "answer", json.dumps(given))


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


class Reply(BaseModel):
    picked: list[int] = Field(default_factory=list, max_length=MAX_CHOICES)
    text: str = Field("", max_length=4000)
    skip: bool = False


@router.get("/api/hermes-questions")
def list_questions(request: Request) -> list[dict]:
    return chat._answer(lambda: listing(chat._person(request, unlock=True), "question"))


@router.post("/api/hermes-questions/{question_id}")
def answer_question(question_id: int, body: Reply, request: Request) -> dict:
    # chat._person without `unlock`: from the app this takes the chat's Face ID grant (423 without).
    return chat._answer(lambda: reply(chat._person(request), question_id, body.picked, body.text, body.skip))
