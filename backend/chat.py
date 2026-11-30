"""An owner talking with their own agent (docs/chat-plan.md).

Two sides. The agent's plugin connects out (`/mesh/{agent}/chat`, with the agent's pull token), takes
what the owner wrote and posts what the agent says. The owner reads and writes through `/api/chat`.
Beacon only carries: it queues for whoever is away and keeps KEEP_SECONDS of history.

Why only the owner, operators included in the refusal: a conversation is private, and it drives an
agent with all its tools. Why chat is never an approval: nothing said here answers a workflow request
or satisfies a clearance. Why the app needs a Face ID grant: a device token alone counts as a person
only up to CL3, and must not be enough to command an agent that has a terminal.
"""

import asyncio
import base64
import json
import mimetypes
import re
import time
import uuid
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, BackgroundTasks, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field

from . import auth, members, mesh, notify, opstore, profiles, store

KEEP_SECONDS = 30 * 24 * 3600
GRANT_SECONDS = 15 * 60      # from the last use
MAX_BODY = 32 * 1024
MAX_ANSWER = 512 * 1024      # a list of conversations, or the end of one
MAX_FILE = 10 * 1024 * 1024
FILE_SECONDS = 60            # how long the owner waits for the agent to send a file
POLL_SECONDS = 25            # how long a long poll waits; below usual proxy timeouts
POLL_STEP = 1.0
MAX_AGENT_MESSAGES_PER_HOUR = 300
READING_SECONDS = 60         # an owner who polled a thread this recently is reading it
# The only slash commands the owner can send. Hermes has more, some of which switch safety off
# (/yolo) or change what a chat is attached to; /approve takes no argument, so never "always".
COMMANDS = frozenset({"/stop", "/new", "/approve", "/deny"})
HOME = "home"                # the plugin's name for the thread scheduled results go to
OWNER_PEER = "owner"         # the mailbox peer an agent writes to on its own (`a2a_call`)
MAX_OWNER_CALLS_PER_HOUR = 20


class ChatError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


def enabled(agent) -> bool:
    return bool(agent.owner and agent.reach and agent.reach.chat)


def _agent_for(email: str, agent_id: str):
    """The agent, if this person may chat with it. One answer for "no such agent", "not yours" and
    "chat is off for others", so that nobody can probe the fleet through it."""
    try:
        agent = store.get_agent(agent_id)
    except (store.NotFound, store.InvalidId):
        raise ChatError(404, "no such agent")
    if not members.owns(email, agent):
        raise ChatError(404, "no such agent")
    if not enabled(agent):
        raise ChatError(409, "chat is off for this agent")
    return agent


# --- other agents in a conversation ("@name") ------------------------------------
# Only the owner brings one in, only one of their own, and only by a message of theirs: an agent
# writing "@name" does nothing, so there are no chains or loops. What another agent said goes along
# as quoted information, and only where the access policy lets that agent reach this one.

MENTION_RE = re.compile(r"(?<![\w@./-])@([A-Za-z0-9_-]{1,64})")
CONTEXT_MESSAGES = 10
CONTEXT_CHARS = 1500


def _chat_agents(email: str) -> dict:
    return {a.id: a for a in store.list_agents() if members.owns(email, a) and enabled(a)}


def _recipients(db, email: str, thread, text: str) -> list[str]:
    """Who a message of the owner's is for."""
    if text in COMMANDS:
        authors = [r["who"] for r in db.execute(
            "SELECT COALESCE(agent, ?) AS who FROM chat_messages WHERE thread_id = ? AND sender = 'agent'"
            " AND kind != 'activity' ORDER BY id DESC", (thread["agent"], thread["id"]))]
        if text == "/stop":  # everyone who may be working here
            return list(dict.fromkeys([thread["agent"], *authors]))
        return authors[:1] or [thread["agent"]]  # approve or deny whoever spoke last
    mine = _chat_agents(email)
    named = [n for n in dict.fromkeys(MENTION_RE.findall(text)) if n in mine]
    return named or [thread["agent"]]


def _to(thread_agent: str, recipients: list[str]) -> tuple[str | None, str | None]:
    """(agent, pending) columns; both empty for the plain case, the thread's own agent alone."""
    if recipients == [thread_agent]:
        return None, None
    return ",".join(recipients), "," + ",".join(recipients) + ","


def _context(db, agent, thread, before: int) -> list[dict]:
    """What was said since this agent last took part, for it to read. Others' words only where the
    policy lets their author reach it."""
    rows = db.execute("SELECT sender, body, agent, kind, file FROM chat_messages WHERE thread_id = ? AND id < ?"
                      " AND kind != 'activity' AND state NOT IN ('cancelled', 'expired') ORDER BY id DESC LIMIT ?",
                      (thread["id"], before, 4 * CONTEXT_MESSAGES)).fetchall()
    missed = []
    for row in rows:  # newest first, back to the last thing this agent saw
        if row["sender"] == "agent":
            who = row["agent"] or thread["agent"]
            if who == agent.id:
                break
        elif agent.id in (row["agent"] or thread["agent"]).split(","):
            break
        else:
            who = "owner"
        missed.append((who, row["body"]))
    fleet = store.list_agents()
    out, withheld = [], set()
    for who, body in reversed(missed[:CONTEXT_MESSAGES]):
        if who == "owner" or mesh.may_call(who, agent, fleet):
            out.append({"who": who, "text": body[:CONTEXT_CHARS]})
        elif who not in withheld:
            withheld.add(who)
            out.append({"who": who, "text": None})
    return out


# --- files ----------------------------------------------------------------------
# The owner's files wait on disk until the agent has taken them, and no longer. An agent's files stay
# on its host: Beacon keeps their name and size, and passes the bytes through when the owner asks.

def _files_dir():
    return opstore.STATE_DIR / "chat-files"


def clean_name(name: str) -> str:
    """A file's name as text and as a name: no path, no control characters, not too long."""
    name = "".join(c for c in (name or "").replace("\\", "/").rsplit("/", 1)[-1] if c.isprintable()).strip(" .")
    if len(name) > 120:
        stem, dot, ext = name.rpartition(".")
        name = (stem[:120 - len(ext) - 1] + dot + ext) if dot and len(ext) < 20 else name[:120]
    return name or "file"


def file_info(name: str, size: int) -> dict:
    name = clean_name(name)
    return {"name": name, "size": int(size), "mime": mimetypes.guess_type(name)[0] or "application/octet-stream"}


def sweep_files() -> None:
    """Delete every kept file whose message no longer waits for the agent: taken, taken back, expired
    or gone."""
    folder = _files_dir()
    if not folder.is_dir():
        return
    with opstore.connect() as db:
        keep = {str(r["id"]) for r in db.execute(
            "SELECT id FROM chat_messages WHERE sender = 'owner' AND state = 'queued' AND file IS NOT NULL")}
    for path in folder.iterdir():
        if path.name not in keep:
            path.unlink(missing_ok=True)


def send_file(email: str, agent_id: str, thread_id: int | None, name: str, text: str, data: bytes) -> dict:
    agent = _agent_for(email, agent_id)
    text = text.strip()
    if text:
        text = check_text(text)
        if text.startswith("/"):
            raise ChatError(400, "a command takes no file")
    if not data:
        raise ChatError(400, "the file is empty")
    info = file_info(name, len(data))
    with opstore.connect() as db:
        if thread_id is None:
            thread_id = _thread(db, agent.id, email, " ".join((text or info["name"]).split())[:60], "app")
        elif _own_thread(db, email, thread_id)["agent"] != agent.id:
            raise ChatError(400, "that conversation is with another agent")
        thread = db.execute("SELECT * FROM chat_threads WHERE id = ?", (thread_id,)).fetchone()
        who, pending = _to(thread["agent"], _recipients(db, email, thread, text))
        message_id = _message(db, thread_id, "owner", text, "queued", expires_at=time.time() + _wait_seconds(agent),
                              kind="file", file=info, who=who, pending=pending)
        folder = _files_dir()
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = folder / str(message_id)
        path.touch(mode=0o600)
        path.write_bytes(data)
        return _thread_view(db, db.execute("SELECT * FROM chat_threads WHERE id = ?", (thread_id,)).fetchone())


def waiting_file(agent, message_id: int) -> bytes:
    """The owner's file for the agent that has to take it."""
    if not any(m["id"] == message_id and m.get("file") for m in waiting(agent)):
        raise ChatError(404, "no such file waiting")
    try:
        return (_files_dir() / str(message_id)).read_bytes()
    except OSError:
        raise ChatError(404, "no such file waiting")


async def fetch_file(email: str, message_id: int) -> tuple[bytes, dict]:
    """An agent's file, asked of the agent now."""
    def find():
        with opstore.connect() as db:
            row = db.execute("SELECT thread_id, file FROM chat_messages WHERE id = ? AND sender = 'agent' AND kind = 'file'",
                             (message_id,)).fetchone()
            if row is None:
                raise ChatError(404, "no such file")
            thread = _own_thread(db, email, row["thread_id"])
            return _agent_for(email, thread["agent"]), json.loads(row["file"])

    agent, info = await asyncio.to_thread(find)
    if info["size"] > MAX_FILE:
        raise ChatError(413, f"the file is larger than {MAX_FILE // 1024 // 1024} MB")
    answer = await ask(agent, "file", info["offer"], timeout=FILE_SECONDS)
    if not isinstance(answer.get("bytes"), bytes):
        raise ChatError(502, "the agent did not send the file")
    return answer["bytes"], info


def purge(now: float | None = None) -> None:
    """Expire what waited too long and forget what is old. Beacon has no timer: every chat request
    and every agent's pull runs this."""
    now = now or time.time()
    with opstore.connect() as db:
        db.execute("UPDATE chat_messages SET state = 'expired', rev = ? WHERE state = 'queued' AND expires_at < ?",
                   (_rev(db), now))
        db.execute("DELETE FROM chat_messages WHERE created_at < ?", (now - KEEP_SECONDS,))
        db.execute("DELETE FROM chat_threads WHERE updated_at < ? AND NOT EXISTS"
                   " (SELECT 1 FROM chat_messages m WHERE m.thread_id = chat_threads.id)", (now - KEEP_SECONDS,))
        db.execute("DELETE FROM chat_grants WHERE expires_at < ?", (now,))
        db.execute("DELETE FROM hermes_approvals WHERE created_at < ?", (now - KEEP_SECONDS,))
    sweep_files()


def _rev(db) -> int:
    """A number that only grows, for "what changed since": timestamps can tie."""
    rev = db.execute("INSERT INTO chat_rev DEFAULT VALUES").lastrowid
    db.execute("DELETE FROM chat_rev WHERE id < ?", (rev,))  # AUTOINCREMENT never hands a number out twice
    return rev


def _thread(db, agent: str, owner: str, title: str, origin: str) -> int:
    now = time.time()
    return db.execute("INSERT INTO chat_threads (agent, owner, title, origin, created_at, updated_at, read_at)"
                      " VALUES (?, ?, ?, ?, ?, ?, ?)", (agent, owner.casefold(), title, origin, now, now, now)).lastrowid


def _message(db, thread_id: int, sender: str, body: str, state: str, remote_id: str | None = None,
             reply_to: int | None = None, expires_at: float | None = None, final: bool = True, kind: str = "text",
             file: dict | None = None, who: str | None = None, pending: str | None = None) -> int:
    now = time.time()
    db.execute("UPDATE chat_threads SET updated_at = ? WHERE id = ?", (now, thread_id))
    return db.execute(
        "INSERT INTO chat_messages (thread_id, sender, body, state, remote_id, reply_to, created_at, expires_at,"
        " final, kind, file, agent, pending, rev) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (thread_id, sender, body, state, remote_id, reply_to, now, expires_at, int(final), kind,
         json.dumps(file) if file else None, who, pending, _rev(db))).lastrowid


def _file_view(row) -> dict | None:
    if not row["file"]:
        return None
    return {k: v for k, v in json.loads(row["file"]).items() if k != "offer"}


def _view(row) -> dict:
    return {"id": row["id"], "sender": row["sender"], "text": row["body"], "state": row["state"],
            "reply_to": row["reply_to"], "created_at": row["created_at"], "final": bool(row["final"]), "rev": row["rev"],
            "kind": row["kind"], "file": _file_view(row), "agent": row["agent"]}


def _preview(last) -> str:
    if last is None:
        return ""
    if last["kind"] == "file" and last["file"]:
        return f"File: {json.loads(last['file'])['name']}"[:200]
    return last["body"][:200]


def _thread_view(db, row) -> dict:
    # What the agent did on the way is not something said: neither unread nor the preview.
    unread = db.execute("SELECT COUNT(*) FROM chat_messages WHERE thread_id = ? AND sender = 'agent'"
                        " AND kind != 'activity' AND created_at > ?", (row["id"], row["read_at"])).fetchone()[0]
    last = db.execute("SELECT body, kind, file FROM chat_messages WHERE thread_id = ? AND kind != 'activity'"
                      " ORDER BY id DESC LIMIT 1", (row["id"],)).fetchone()
    return {"id": row["id"], "agent": row["agent"], "title": row["title"], "origin": row["origin"],
            "updated_at": row["updated_at"], "unread": unread, "last": _preview(last)}


def _own_thread(db, email: str, thread_id: int):
    """A thread is the person's who it was made for: a new owner of the agent does not see it."""
    row = db.execute("SELECT * FROM chat_threads WHERE id = ? AND owner = ?", (thread_id, email.casefold())).fetchone()
    if row is None:
        raise ChatError(404, "no such conversation")
    _agent_for(email, row["agent"])
    return row


# --- the owner's side ----------------------------------------------------------

def check_text(text: str) -> str:
    text = text.strip()
    if not text:
        raise ChatError(400, "nothing to send")
    if len(text.encode()) > MAX_BODY:
        raise ChatError(413, "the message is too long")
    if text.startswith("/") and text not in COMMANDS:
        raise ChatError(400, f"only these commands work here: {', '.join(sorted(COMMANDS))}")
    return text


def _queue(db, agent, thread_id: int, text: str, reply_to: int | None, email: str) -> int:
    if reply_to is not None and db.execute("SELECT 1 FROM chat_messages WHERE id = ? AND thread_id = ?",
                                           (reply_to, thread_id)).fetchone() is None:
        raise ChatError(400, "the message replied to is not in this conversation")
    thread = db.execute("SELECT * FROM chat_threads WHERE id = ?", (thread_id,)).fetchone()
    who, pending = _to(thread["agent"], _recipients(db, email, thread, text))
    return _message(db, thread_id, "owner", text, "queued", reply_to=reply_to,
                    expires_at=time.time() + _wait_seconds(agent), who=who, pending=pending)


def _wait_seconds(agent) -> float:
    """A message waits for its agent as long as agent mail does (policy `mailbox_ttl`)."""
    from . import mailbox
    return mailbox._ttl(agent.id)


def start(email: str, agent_id: str, text: str) -> dict:
    agent, text = _agent_for(email, agent_id), check_text(text)
    with opstore.connect() as db:
        thread_id = _thread(db, agent.id, email, " ".join(text.split())[:60], "app")
        _queue(db, agent, thread_id, text, None, email)
        return _thread_view(db, db.execute("SELECT * FROM chat_threads WHERE id = ?", (thread_id,)).fetchone())


def say(email: str, thread_id: int, text: str, reply_to: int | None = None) -> dict:
    text = check_text(text)
    with opstore.connect() as db:
        row = _own_thread(db, email, thread_id)
        message_id = _queue(db, _agent_for(email, row["agent"]), thread_id, text, reply_to, email)
        return _view(db.execute("SELECT * FROM chat_messages WHERE id = ?", (message_id,)).fetchone())


def threads(email: str, agent_id: str | None = None) -> list[dict]:
    mine = {a.id for a in store.list_agents() if members.owns(email, a) and enabled(a)}
    with opstore.connect() as db:
        rows = db.execute("SELECT * FROM chat_threads WHERE owner = ? ORDER BY updated_at DESC", (email.casefold(),))
        return [_thread_view(db, r) for r in rows.fetchall()
                if r["agent"] in mine and (agent_id is None or r["agent"] == agent_id)]


def agents(email: str) -> list[dict]:
    """The agents this person can talk with, and when each one's plugin was last there."""
    with opstore.connect() as db:
        seen = {r["agent"]: r for r in db.execute("SELECT * FROM chat_seen")}
    out = []
    for agent in store.list_agents():
        if members.owns(email, agent) and enabled(agent):
            row = seen.get(agent.id)
            out.append({"id": agent.id, "connected_at": row["at"] if row else None,
                        "plugin": row["plugin"] if row else None, "hermes": row["hermes"] if row else None})
    return out


def read(email: str, thread_id: int, since: int = 0, mark: bool = True) -> dict:
    """The thread's messages that changed after revision `since`; `mark`: reading marks them read."""
    with opstore.connect() as db:
        row = _own_thread(db, email, thread_id)
        messages = db.execute("SELECT * FROM chat_messages WHERE thread_id = ? AND rev > ? ORDER BY id",
                              (thread_id, since)).fetchall()
        if mark:
            db.execute("UPDATE chat_threads SET read_at = ?, notified = 0 WHERE id = ?", (time.time(), thread_id))
        return {"thread": _thread_view(db, db.execute("SELECT * FROM chat_threads WHERE id = ?", (thread_id,)).fetchone()),
                "messages": [_view(m) for m in messages], "rev": max([since, *(m["rev"] for m in messages)])}


def cancel(email: str, message_id: int) -> None:
    with opstore.connect() as db:
        row = db.execute("SELECT thread_id FROM chat_messages WHERE id = ? AND sender = 'owner'", (message_id,)).fetchone()
        if row is None:
            raise ChatError(404, "no such message")
        _own_thread(db, email, row["thread_id"])
        changed = db.execute("UPDATE chat_messages SET state = 'cancelled', rev = ? WHERE id = ? AND state = 'queued'",
                             (_rev(db), message_id)).rowcount
    if not changed:
        raise ChatError(409, "the agent already has this message")
    sweep_files()


def delete_thread(email: str, thread_id: int) -> None:
    with opstore.connect() as db:
        _own_thread(db, email, thread_id)
        db.execute("DELETE FROM chat_messages WHERE thread_id = ?", (thread_id,))
        db.execute("DELETE FROM chat_threads WHERE id = ?", (thread_id,))
    sweep_files()


# --- the agent's side -----------------------------------------------------------

def _remote(row) -> str:
    """The plugin's chat id for a thread: one conversation, one Hermes session."""
    return HOME if row["origin"] == HOME else f"t{row['id']}"


def waiting(agent) -> list[dict]:
    """What the owner wrote and the agent does not have yet. Only the current owner's: after a change
    of owner, nothing the earlier one queued reaches the agent."""
    if not enabled(agent):
        return []
    with opstore.connect() as db:
        rows = db.execute(
            "SELECT m.id, m.body, m.file, m.created_at, m.reply_to, t.id AS thread_id, t.origin, r.body AS quoted"
            " FROM chat_messages m JOIN chat_threads t ON t.id = m.thread_id"
            " LEFT JOIN chat_messages r ON r.id = m.reply_to"
            " WHERE t.owner = ? AND m.sender = 'owner' AND m.state = 'queued'"
            " AND ((m.pending IS NULL AND t.agent = ?) OR instr(m.pending, ?) > 0) ORDER BY m.id",
            (agent.owner.casefold(), agent.id, f",{agent.id},")).fetchall()
        out = []
        for r in rows:
            thread = db.execute("SELECT * FROM chat_threads WHERE id = ?", (r["thread_id"],)).fetchone()
            command = r["body"] in COMMANDS
            out.append({
                # A guest has its own session for the thread, under the thread's number.
                "id": r["id"], "chat": HOME if r["origin"] == HOME and thread["agent"] == agent.id else f"t{r['thread_id']}",
                "text": r["body"], "written_at": r["created_at"],
                "quoted": r["quoted"][:1000] if r["quoted"] else None,
                "file": json.loads(r["file"]) if r["file"] else None,
                "context": [] if command else _context(db, agent, thread, r["id"])})
    return out


def seen(agent_id: str, plugin: str | None, hermes: str | None) -> None:
    with opstore.connect() as db:
        db.execute("INSERT INTO chat_seen (agent, at, plugin, hermes) VALUES (?, ?, ?, ?) ON CONFLICT (agent)"
                   " DO UPDATE SET at = excluded.at, plugin = excluded.plugin, hermes = excluded.hermes",
                   (agent_id, time.time(), plugin, hermes))


def receipt(agent, ids: list[int]) -> None:
    mine = f",{agent.id},"
    with opstore.connect() as db:
        for message_id in ids:
            row = db.execute("SELECT m.pending, t.agent FROM chat_messages m JOIN chat_threads t ON t.id = m.thread_id"
                             " WHERE m.id = ? AND m.state = 'queued' AND m.sender = 'owner'", (message_id,)).fetchone()
            if row is None or (mine not in row["pending"] if row["pending"] else row["agent"] != agent.id):
                continue
            left = row["pending"].replace(mine, ",") if row["pending"] else ""
            db.execute("UPDATE chat_messages SET pending = ?, state = ?, rev = ? WHERE id = ?",
                       (left if left.strip(",") else None, "queued" if left.strip(",") else "delivered", _rev(db), message_id))
    sweep_files()


def _agent_thread(db, agent, chat: str):
    """The owner's thread the plugin means; anything it does not know goes to the home thread."""
    owner = agent.owner.casefold()
    if chat.startswith("t") and chat[1:].isdigit():
        # Its own conversation, or one its owner brought it into.
        row = db.execute(
            "SELECT * FROM chat_threads WHERE id = ? AND owner = ? AND (agent = ? OR EXISTS (SELECT 1 FROM chat_messages m"
            " WHERE m.thread_id = chat_threads.id AND m.sender = 'owner' AND instr(',' || m.agent || ',', ?) > 0))",
            (int(chat[1:]), owner, agent.id, f",{agent.id},")).fetchone()
        if row is not None:
            return row
    row = db.execute("SELECT * FROM chat_threads WHERE agent = ? AND owner = ? AND origin = ?",
                     (agent.id, owner, HOME)).fetchone()
    if row is None:
        row_id = _thread(db, agent.id, owner, "Scheduled and other messages", HOME)
        db.execute("UPDATE chat_threads SET read_at = 0 WHERE id = ?", (row_id,))
        row = db.execute("SELECT * FROM chat_threads WHERE id = ?", (row_id,)).fetchone()
    return row


def latest_said(thread_id: int) -> dict | None:
    """The last thing an agent said in a thread, for a notification preview; `read`: the owner has
    looked since. What it did on the way is not something said."""
    with opstore.connect() as db:
        row = db.execute("SELECT m.body, m.kind, m.file, m.final, m.rev, m.created_at, t.read_at FROM chat_messages m"
                         " JOIN chat_threads t ON t.id = m.thread_id WHERE m.thread_id = ? AND m.sender = 'agent'"
                         " AND m.kind != 'activity' ORDER BY m.id DESC LIMIT 1", (thread_id,)).fetchone()
    if row is None:
        return None
    return {"text": _preview(row), "final": bool(row["final"]), "rev": row["rev"], "read": row["read_at"] > row["created_at"]}


def agent_says(agent, chat: str, text: str, remote_id: str, final: bool, kind: str = "text",
               file: dict | None = None) -> tuple[int, str, str] | None:
    """Store a new message from the agent; (thread, owner) when the owner should be told."""
    text = text[:MAX_BODY]
    with opstore.connect() as db:
        count = db.execute("SELECT COUNT(*) FROM chat_messages m JOIN chat_threads t ON t.id = m.thread_id"
                           " WHERE COALESCE(m.agent, t.agent) = ? AND m.sender = 'agent' AND m.created_at > ?",
                           (agent.id, time.time() - 3600)).fetchone()[0]
        if count >= MAX_AGENT_MESSAGES_PER_HOUR:
            raise ChatError(429, "too many messages in an hour")
        thread = _agent_thread(db, agent, chat)
        if db.execute("SELECT 1 FROM chat_messages WHERE thread_id = ? AND remote_id = ?",
                      (thread["id"], remote_id)).fetchone():
            return None  # sent again after a lost answer
        _message(db, thread["id"], "agent", text, "delivered", remote_id=remote_id, final=final, kind=kind, file=file,
                 who=agent.id if agent.id != thread["agent"] else None)
        # Once per thread until the owner reads it, and not while they are looking at it; never for activity.
        if kind == "activity" or thread["notified"] or time.time() - thread["read_at"] < READING_SECONDS:
            return None
        db.execute("UPDATE chat_threads SET notified = 1 WHERE id = ?", (thread["id"],))
        return thread["id"], agent.owner.casefold(), thread["agent"]


def agent_edits(agent, remote_id: str, text: str, final: bool) -> None:
    """A streamed answer: the same message, longer."""
    with opstore.connect() as db:
        db.execute("UPDATE chat_messages SET body = ?, final = ?, rev = ? WHERE sender = 'agent' AND remote_id = ?"
                   " AND thread_id IN (SELECT id FROM chat_threads t WHERE t.owner = ?"
                   " AND COALESCE(chat_messages.agent, t.agent) = ?)",
                   (text[:MAX_BODY], int(final), _rev(db), remote_id, agent.owner.casefold(), agent.id))


# --- the agent writes first -----------------------------------------------------

def may_call_owner(agent) -> bool:
    """The one rule for the `owner` peer, beside mesh.may_call: an agent reaches only its own owner,
    and only while chat is on. There is no way to name anyone else."""
    return enabled(agent)


def from_peer_call(agent, text: str, message_id: str) -> tuple[int, str, str] | None:
    """What the agent sent to `owner`: it joins the thread of what the agent says on its own.
    (thread, owner) when the owner should be told."""
    remote_id = f"a2a-{message_id}"[:100]
    with opstore.connect() as db:
        count = db.execute("SELECT COUNT(*) FROM chat_messages m JOIN chat_threads t ON t.id = m.thread_id"
                           " WHERE t.agent = ? AND m.remote_id LIKE 'a2a-%' AND m.created_at > ?",
                           (agent.id, time.time() - 3600)).fetchone()[0]
    if count >= MAX_OWNER_CALLS_PER_HOUR:
        raise ChatError(429, "too many messages to your owner in an hour: send less, or collect them into one")
    return agent_says(agent, HOME, text, remote_id, True)


# --- other conversations -------------------------------------------------------

# What the owner asks the agent about its other conversations, and the answers, for as long as it
# takes: in memory only, so that Beacon stores none of them. One process, one table.
_requests: dict[str, dict] = {}
REQUEST_SECONDS = 30
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,120}$")


def pending_requests(agent) -> list[dict]:
    """Not yet handed to the agent; each is handed out once, and the owner retries if it is lost."""
    now = time.time()
    for key in [k for k, r in _requests.items() if r["at"] < now - 2 * FILE_SECONDS]:
        del _requests[key]
    out = []
    for key, request in _requests.items():
        if request["agent"] == agent.id and request["owner"] == agent.owner.casefold() and not request["sent"]:
            request["sent"] = True
            out.append({"id": key, "kind": request["kind"], "session": request["session"], "chat": request["chat"]})
    return out


def answered(agent, request_id: str, data: dict | None, error: str) -> None:
    request = _requests.get(request_id)
    if request is not None and request["agent"] == agent.id:
        request["answer"] = {"data": data, "error": error}


async def ask(agent, kind: str, session: str = "", chat: str = "", timeout: float | None = None) -> dict:
    if session and not SESSION_ID_RE.fullmatch(session):
        raise ChatError(400, "not a conversation id")
    key = uuid.uuid4().hex
    _requests[key] = {"agent": agent.id, "owner": agent.owner.casefold(), "kind": kind, "session": session,
                      "chat": chat, "at": time.time(), "sent": False, "answer": None}
    try:
        deadline = time.monotonic() + (timeout or REQUEST_SECONDS)
        while time.monotonic() < deadline:
            answer = _requests[key]["answer"]
            if answer is not None:
                if answer["error"]:
                    raise ChatError(502, answer["error"][:300])
                return answer["data"] or {}
            await asyncio.sleep(0.2)
        raise ChatError(504, f"{agent.id} did not answer: other conversations are visible only while it is connected")
    finally:
        _requests.pop(key, None)


async def continue_session(email: str, agent, session: str, title: str) -> dict:
    """A new thread whose Hermes session is a copy of that conversation."""
    def make():
        with opstore.connect() as db:
            return _thread(db, agent.id, email, " ".join(title.split())[:60] or "Continued conversation", "continued")

    def view(thread_id):
        with opstore.connect() as db:
            return _thread_view(db, _own_thread(db, email, thread_id))

    thread_id = await asyncio.to_thread(make)
    try:
        await ask(agent, "copy", session, f"t{thread_id}")
    except ChatError:
        await asyncio.to_thread(delete_thread, email, thread_id)
        raise
    return await asyncio.to_thread(view, thread_id)


# --- routes -------------------------------------------------------------------

router = APIRouter()


class NewThread(BaseModel):
    agent: str = Field(max_length=100)
    text: str


class NewMessage(BaseModel):
    text: str
    reply_to: int | None = None


def _person(request: Request, unlock: bool = False) -> str:
    """The owner's email. Never the MCP bearer or an agent token; an app device needs a live grant."""
    if getattr(request.state, "auth_via_mcp", False):
        raise ChatError(403, "chat is for a person: no AI client may read or write it")
    user = auth.current_user(request)
    email = (user or {}).get("email")
    if not email:
        raise ChatError(403, "chat needs login (OIDC): it belongs to a person")
    device = getattr(request.state, "app_device", None)
    if device and not unlock:
        with opstore.connect() as db:
            held = db.execute("UPDATE chat_grants SET expires_at = ? WHERE device_id = ? AND expires_at > ?",
                              (time.time() + GRANT_SECONDS, device["id"], time.time())).rowcount
        if not held:
            raise ChatError(423, "chat is locked: confirm with Face ID or Touch ID")
    purge()
    return email.casefold()


def _answer(work):
    try:
        return work()
    except ChatError as exc:
        raise HTTPException(exc.status, exc.detail)


@router.post("/api/chat/unlock")
def unlock(request: Request) -> dict:
    """The app opens chat with a request signed after Face ID; a browser session needs none."""
    def work():
        _person(request, unlock=True)
        device = getattr(request.state, "app_device", None)
        if device is None:
            return {"ok": True}
        if not getattr(request.state, "app_verified", False):
            raise ChatError(403, "confirm with Face ID or Touch ID in the app")
        with opstore.connect() as db:
            db.execute("INSERT INTO chat_grants (device_id, expires_at) VALUES (?, ?) ON CONFLICT (device_id)"
                       " DO UPDATE SET expires_at = excluded.expires_at", (device["id"], time.time() + GRANT_SECONDS))
        return {"ok": True, "seconds": GRANT_SECONDS}
    return _answer(work)


@router.get("/api/chat/agents")
def chat_agents(request: Request) -> list[dict]:
    return _answer(lambda: agents(_person(request)))


@router.get("/api/chat/threads")
def chat_threads(request: Request, agent: str | None = None) -> list[dict]:
    return _answer(lambda: threads(_person(request), agent))


@router.post("/api/chat/threads")
def new_thread(body: NewThread, request: Request) -> dict:
    return _answer(lambda: start(_person(request), body.agent, body.text))


@router.get("/api/chat/threads/{thread_id}")
async def thread(thread_id: int, request: Request, since: int | None = None) -> dict:
    """With `since`, waits up to POLL_SECONDS for something newer (a long poll)."""
    try:
        email = await asyncio.to_thread(_person, request)
        deadline = time.monotonic() + (POLL_SECONDS if since is not None else 0)
        # Read is marked when a poll arrives, never while it waits: behind the middleware Beacon is not
        # told that the asker has gone, and an abandoned poll would take what comes next for read, so
        # that no notice of it went out. Whoever is still there asks again at once, which marks it.
        arrived = True
        while True:
            answer = await asyncio.to_thread(read, email, thread_id, since or 0, arrived)
            if answer["messages"] or time.monotonic() >= deadline:
                return answer
            arrived = False
            await asyncio.sleep(POLL_STEP)
    except ChatError as exc:
        raise HTTPException(exc.status, exc.detail)


@router.post("/api/chat/threads/{thread_id}/messages")
def new_message(thread_id: int, body: NewMessage, request: Request) -> dict:
    return _answer(lambda: say(_person(request), thread_id, body.text, body.reply_to))


@router.delete("/api/chat/messages/{message_id}")
def cancel_message(message_id: int, request: Request) -> dict:
    _answer(lambda: cancel(_person(request), message_id))
    return {"ok": True}


@router.delete("/api/chat/threads/{thread_id}")
def remove_thread(thread_id: int, request: Request) -> dict:
    _answer(lambda: delete_thread(_person(request), thread_id))
    return {"ok": True}


class AgentEvent(BaseModel):
    type: str  # message | edit | receipt | answer | profile | approval | question | approval_settled
    chat: str = Field(HOME, max_length=40)
    text: str = Field("", max_length=4 * MAX_BODY)
    remote_id: str = Field("", max_length=100)
    final: bool = True
    kind: Literal["text", "activity", "file"] = "text"
    offer: str = Field("", max_length=64)   # a file: the plugin's id for it
    size: int = Field(0, ge=0)
    ids: list[int] = Field(default_factory=list, max_length=200)
    request: str = Field("", max_length=40)
    data: dict | None = None
    error: str = Field("", max_length=1000)


def _plugin_agent(agent_id: str, authorization: str | None):
    # The token is checked before the agent is looked up, as for /mesh/{agent}.
    if not mesh.may_pull(agent_id, authorization):
        raise HTTPException(401, "not authorized for this agent's chat")
    agent = store.get_agent(agent_id)
    if not enabled(agent):
        raise HTTPException(409, "chat is off for this agent")
    return agent


@router.get("/mesh/{agent_id}/chat")
async def agent_poll(agent_id: str, authorization: str | None = Header(None),
                     x_beacon_chat_plugin: str | None = Header(None, max_length=40),
                     x_hermes_version: str | None = Header(None, max_length=40)) -> dict:
    """The plugin's long poll: what its owner wrote, and answers to Hermes's approvals. Async, so that
    a waiting agent holds no thread."""
    from . import hermes_approvals  # it imports this module
    agent = await asyncio.to_thread(_plugin_agent, agent_id, authorization)
    await asyncio.to_thread(seen, agent.id, x_beacon_chat_plugin, x_hermes_version)
    await asyncio.to_thread(purge)
    deadline = time.monotonic() + POLL_SECONDS
    while True:
        messages = await asyncio.to_thread(waiting, agent)
        requests = pending_requests(agent)
        approvals, questions = await asyncio.to_thread(hermes_approvals.answers, agent)
        if messages or requests or approvals or questions or time.monotonic() >= deadline:
            return {"messages": messages, "requests": requests, "approvals": approvals, "questions": questions,
                    "relay_approvals": hermes_approvals.enabled(agent)}
        await asyncio.sleep(POLL_STEP)


@router.post("/mesh/{agent_id}/chat")
def agent_event(agent_id: str, event: AgentEvent, background: BackgroundTasks,
                authorization: str | None = Header(None)) -> dict:
    agent = _plugin_agent(agent_id, authorization)
    if event.type == "receipt":
        receipt(agent, event.ids)
    elif event.type == "profile":
        about = event.data or {}
        if len(json.dumps(about)) > MAX_ANSWER:
            raise HTTPException(413, "the profile is too large")
        try:
            picture = base64.b64decode(about.get("avatar") or "", validate=True)
        except ValueError:
            picture = b""
        profiles.from_agent(agent.id, str(about.get("name") or ""), picture or None)
    elif event.type in ("approval", "question"):
        from . import hermes_approvals
        about = event.data if isinstance(event.data, dict) else {}
        try:
            seconds = float(about.get("seconds") or 300)
        except (TypeError, ValueError):
            seconds = 300.0
        platform = str(about.get("platform") or "")
        kind = "question" if event.type == "question" else "command"
        choices = about.get("choices") if isinstance(about.get("choices"), list) else None
        new = _answer(lambda: hermes_approvals.raised(
            agent, event.remote_id, event.text, str(about.get("reason") or ""), platform,
            str(about.get("asked_by") or ""), seconds, kind, choices, about.get("multi") is True,
            str(about.get("chat") or "")))
        # In a Beacon conversation the agent's question is a message there, which notifies already.
        if new and platform != "beacon":
            background.add_task(notify.hermes_question if kind == "question" else notify.hermes_approval,
                                agent.id, new[1], new[0])
    elif event.type == "approval_settled":
        from . import hermes_approvals
        hermes_approvals.settled(agent, event.remote_id, event.text)
    elif event.type == "answer":
        if len(json.dumps(event.data)) > MAX_ANSWER:
            raise HTTPException(413, "the answer is too long")
        answered(agent, event.request, event.data, event.error)
    elif event.type in ("message", "edit"):
        if not event.remote_id:
            raise HTTPException(400, "remote_id is required")
        if event.type == "edit":
            agent_edits(agent, event.remote_id, event.text, event.final)
        else:
            file = None
            if event.kind == "file":
                if not SESSION_ID_RE.fullmatch(event.offer):
                    raise HTTPException(400, "a file needs its offer id")
                file = file_info(event.text, event.size) | {"offer": event.offer}
            tell = _answer(lambda: agent_says(agent, event.chat, file["name"] if file else event.text, event.remote_id,
                                              event.final, event.kind, file))
            if tell:
                background.add_task(notify.chat_message, agent.id, tell[1], tell[0], tell[2])
    else:
        raise HTTPException(400, f"unknown event {event.type!r}")
    return {"ok": True}


class Continue(BaseModel):
    title: str = Field("", max_length=300)


async def _about_sessions(request: Request, agent_id: str, work) -> dict:
    try:
        email = await asyncio.to_thread(_person, request)
        agent = await asyncio.to_thread(_agent_for, email, agent_id)
        return await work(email, agent)
    except ChatError as exc:
        raise HTTPException(exc.status, exc.detail)


@router.get("/api/chat/agents/{agent_id}/sessions")
async def other_conversations(agent_id: str, request: Request) -> dict:
    return await _about_sessions(request, agent_id, lambda email, agent: ask(agent, "list"))


@router.get("/api/chat/agents/{agent_id}/sessions/{session_id}")
async def other_conversation(agent_id: str, session_id: str, request: Request) -> dict:
    return await _about_sessions(request, agent_id, lambda email, agent: ask(agent, "history", session_id))


@router.post("/api/chat/agents/{agent_id}/sessions/{session_id}/continue")
async def continue_conversation(agent_id: str, session_id: str, body: Continue, request: Request) -> dict:
    return await _about_sessions(request, agent_id,
                                 lambda email, agent: continue_session(email, agent, session_id, body.title))


async def _body_up_to(request: Request, limit: int) -> bytes:
    """The raw request body, refused as soon as it passes `limit`."""
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > limit:
            raise HTTPException(413, f"larger than {limit // 1024 // 1024} MB")
    return bytes(data)


@router.post("/api/chat/files")
async def upload_file(request: Request, agent: str, name: str, thread: int | None = None, text: str = "") -> dict:
    """The owner sends a file: the body is the file. Without `thread` it starts a conversation."""
    try:
        email = await asyncio.to_thread(_person, request)
        data = await _body_up_to(request, MAX_FILE)
        return await asyncio.to_thread(send_file, email, agent, thread, name, text, data)
    except ChatError as exc:
        raise HTTPException(exc.status, exc.detail)


@router.get("/api/chat/messages/{message_id}/file")
async def download_file(message_id: int, request: Request) -> Response:
    try:
        email = await asyncio.to_thread(_person, request)
        data, info = await fetch_file(email, message_id)
    except ChatError as exc:
        raise HTTPException(exc.status, exc.detail)
    # Never rendered by a browser as a page of Beacon's: what an agent made is only ever saved.
    return Response(data, media_type="application/octet-stream", headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(info['name'])}",
        "X-Content-Type-Options": "nosniff"})


@router.get("/mesh/{agent_id}/chat/file/{message_id}")
def agent_takes_file(agent_id: str, message_id: int, authorization: str | None = Header(None)) -> Response:
    agent = _plugin_agent(agent_id, authorization)
    return Response(_answer(lambda: waiting_file(agent, message_id)), media_type="application/octet-stream")


@router.post("/mesh/{agent_id}/chat/file/{request_id}")
async def agent_sends_file(agent_id: str, request_id: str, request: Request,
                           authorization: str | None = Header(None)) -> dict:
    agent = await asyncio.to_thread(_plugin_agent, agent_id, authorization)
    asked = _requests.get(request_id)
    if asked is None or asked["agent"] != agent.id or asked["kind"] != "file":
        raise HTTPException(404, "nobody asked for a file")
    answered(agent, request_id, {"bytes": await _body_up_to(request, MAX_FILE)}, "")
    return {"ok": True}
