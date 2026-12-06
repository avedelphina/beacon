"""A small secret store, for the keys an agent needs in its environment.

Why it exists: `secret_pipe` reaches an agent's host over SSH, so an agent Beacon only talks to over
A2A (a host without SSH settings) could never be given a key. Every enrolled host already runs the sync,
which pulls `GET /mesh/{agent}` with the agent's own token; the secrets ride that pull and the sync
writes them into the agent's `.env`, so delivery needs nothing from the host except the sync.

A secret is a name and a value, encrypted in the store (AES-256-GCM, key from `BEACON_SECRETS_KEY`, the
name is bound in as associated data so rows cannot be swapped). A grant says which agent gets it, and
under which environment variable. The value is never returned by the API: people paste it, agents get
it only through their own pull, and the list shows names, grants and whether each host has the current
value (a short digest the sync reports back).

Not a vault for the long run: no leases, no per-read audit, one key. The seam for OpenBao is
`for_agent()` and `put()`: the sync and the API do not care where the values live.

The same pull also carries files one agent sends another when a host has no SSH (the last section).
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import time

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from . import audit, mailbox, mesh, opstore, store
from .schemas import SecretError

MAX_CHARS = 4096
MAX_FILE = 64 * 1024  # a file passed between agents (secret_pipe.MAX_BYTES says the same)
TRANSFER_TTL = 24 * 3600
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
ENV_RE = re.compile(r"[A-Z_][A-Z0-9_]{0,63}")
# Beacon's own .env keys, and the ones that change what the agent's processes run.
RESERVED_ENV = re.compile(r"(A2A_|BEACON_|HERMES_|LD_|DYLD_|PYTHON).*|PATH|HOME|SHELL|IFS|ENV|BASH_ENV")


def _box() -> AESGCM:
    secret = os.environ.get("BEACON_SECRETS_KEY", "")
    if not secret:
        raise SecretError("the vault is off: set BEACON_SECRETS_KEY (see .env.example) and restart Beacon")
    return AESGCM(HKDF(hashes.SHA256(), 32, salt=None, info=b"beacon-vault").derive(secret.encode()))


def enabled() -> bool:
    return bool(os.environ.get("BEACON_SECRETS_KEY"))


def digest(value: str) -> str:
    """What a host reports to show it holds this value: not enough of a hash to matter to anyone who
    could not already read the value, enough to tell two values apart."""
    return hashlib.sha256(value.encode()).hexdigest()[:8]


def _check_value(value: str) -> None:
    # One line, no `${...}`: the host writes it into a dotenv file, and Hermes's loader expands those.
    if not value or len(value) > MAX_CHARS or any(c in value for c in "\r\n\0") or "${" in value:
        raise SecretError(f"a vault value is 1 to {MAX_CHARS} characters on one line, without '${{'")


def put(name: str, value: str, actor: str, note: str = "") -> None:
    """Create the secret or replace its value. Grants stay: the hosts pick the new value up on their next pull."""
    if not NAME_RE.fullmatch(name):
        raise SecretError("a secret's name is 1-64 letters, digits, dots, dashes or underscores, "
                          "starting with a letter or digit")
    _check_value(value)
    blob = _seal(value.encode(), name.encode())
    with opstore.connect() as db:
        db.execute("INSERT INTO vault_secrets (name, blob, digest, note, updated_by, updated_at) VALUES (?, ?, ?, ?, ?, ?) "
                   "ON CONFLICT(name) DO UPDATE SET blob = excluded.blob, digest = excluded.digest, "
                   "note = excluded.note, updated_by = excluded.updated_by, updated_at = excluded.updated_at",
                   (name, blob, digest(value), note[:200], actor, time.time()))


def _seal(data: bytes, aad: bytes) -> str:
    nonce = os.urandom(12)
    return base64.b64encode(nonce + _box().encrypt(nonce, data, aad)).decode()


def _unseal(blob: str, aad: bytes) -> bytes:
    raw = base64.b64decode(blob)
    return _box().decrypt(raw[:12], raw[12:], aad)


def _open(name: str, blob: str) -> str:
    return _unseal(blob, name.encode()).decode()


def delete(name: str) -> None:
    with opstore.connect() as db:
        db.execute("DELETE FROM vault_grants WHERE secret = ?", (name,))
        if not db.execute("DELETE FROM vault_secrets WHERE name = ?", (name,)).rowcount:
            raise SecretError(f"no secret {name!r} in the vault")


def grant(name: str, agent_id: str, env: str, actor: str) -> None:
    """`agent_id` gets `name` as the variable `env`. One variable name holds one secret per agent."""
    if not ENV_RE.fullmatch(env) or RESERVED_ENV.fullmatch(env):
        raise SecretError(f"{env!r} is not a variable a secret may be given as: capital letters, digits and "
                          "underscores, and not one Beacon or the system uses")
    try:
        agent = store.get_agent(agent_id)
    except (store.NotFound, store.InvalidId):
        raise SecretError(f"no agent {agent_id!r}")
    if agent.reach is None:
        raise SecretError(f"{agent_id!r} is not in the mesh, so no sync would bring it the secret")
    if agent_id in mesh.open_chats():
        raise SecretError(f"{agent_id!r} has a chat open to anyone: it does not get secrets")
    with opstore.connect() as db:
        if not db.execute("SELECT 1 FROM vault_secrets WHERE name = ?", (name,)).fetchone():
            raise SecretError(f"no secret {name!r} in the vault")
        clash = db.execute("SELECT secret FROM vault_grants WHERE agent = ? AND env = ? AND secret != ?",
                           (agent_id, env, name)).fetchone()
        if clash:
            raise SecretError(f"{agent_id!r} already gets {clash['secret']!r} as {env}")
        db.execute("INSERT INTO vault_grants (secret, agent, env, granted_by, granted_at) VALUES (?, ?, ?, ?, ?) "
                   "ON CONFLICT(secret, agent) DO UPDATE SET env = excluded.env, granted_by = excluded.granted_by, "
                   "granted_at = excluded.granted_at, seen_digest = NULL",
                   (name, agent_id, env, actor, time.time()))


def revoke(name: str, agent_id: str) -> None:
    """The host's next sync removes the variable it wrote."""
    with opstore.connect() as db:
        if not db.execute("DELETE FROM vault_grants WHERE secret = ? AND agent = ?", (name, agent_id)).rowcount:
            raise SecretError(f"{agent_id!r} has no grant of {name!r}")


def listing(agent_id: str | None = None) -> list[dict]:
    """Names, notes and grants: never a value. `delivered`: the agent's host reported the current value."""
    with opstore.connect() as db:
        secrets = {r["name"]: {"name": r["name"], "note": r["note"], "updated_by": r["updated_by"],
                               "updated_at": r["updated_at"], "grants": [], "_digest": r["digest"]}
                   for r in db.execute("SELECT * FROM vault_secrets ORDER BY name")}
        for g in db.execute("SELECT * FROM vault_grants ORDER BY agent"):
            secrets[g["secret"]]["grants"].append(
                {"agent": g["agent"], "env": g["env"], "granted_by": g["granted_by"], "seen_at": g["seen_at"],
                 "delivered": g["seen_digest"] == secrets[g["secret"]]["_digest"]})
    shown = [{k: v for k, v in s.items() if k != "_digest"} for s in secrets.values()]
    if agent_id is not None:
        shown = [{**s, "grants": [g for g in s["grants"] if g["agent"] == agent_id]} for s in shown
                 if any(g["agent"] == agent_id for g in s["grants"])]
    return shown


def for_agent(agent_id: str) -> dict[str, str]:
    """variable -> value, for this agent's pull. Empty while the vault is off or the agent's chat is open to
    anyone (an agent that strangers can talk to could be made to print what it holds)."""
    if not enabled() or agent_id in mesh.open_chats():
        return {}
    with opstore.connect() as db:
        rows = db.execute("SELECT g.env, s.name, s.blob FROM vault_grants g JOIN vault_secrets s ON s.name = g.secret "
                          "WHERE g.agent = ?", (agent_id,)).fetchall()
    return {r["env"]: _open(r["name"], r["blob"]) for r in rows}


def record_seen(agent_id: str, header: str | None) -> None:
    """The sync lists `VARIABLE:digest` for each secret it holds; remember it, so the list can say delivered."""
    seen = dict(item.split(":", 1) for item in (header or "").split(",") if ":" in item)
    with opstore.connect() as db:
        for g in db.execute("SELECT secret, env FROM vault_grants WHERE agent = ?", (agent_id,)).fetchall():
            db.execute("UPDATE vault_grants SET seen_digest = ?, seen_at = ? WHERE secret = ? AND agent = ?",
                       (seen.get(g["env"]), time.time(), g["secret"], agent_id))


# --- agent to agent, when one of them has no SSH --------------------------------------------------------
# secret_pipe moves a file between two hosts over SSH. With an agent on a host Beacon cannot SSH into, the
# file travels on the syncs' pulls instead: the sender's sync is told to upload outbox/<name>, Beacon holds
# it encrypted, the recipient's sync writes it into inbox/ and reports it, and Beacon forgets it. Held for
# a day at most; nothing else keeps it.


def _transfer_aad(sender: str, recipient: str, name: str) -> bytes:
    return f"transfer:{sender}>{recipient}:{name}".encode()


def transfer_start(sender: str, recipient: str, name: str, action: int, data: bytes | None) -> None:
    """Queue `name` from `sender` for `recipient`. `data` None: the sender's sync is told to upload it."""
    if not enabled():
        raise SecretError("the vault is off, and it holds a secret between two syncs: set BEACON_SECRETS_KEY")
    blob = _seal(data, _transfer_aad(sender, recipient, name)) if data is not None else None
    with opstore.connect() as db:
        if db.execute("SELECT 1 FROM vault_transfers WHERE sender = ? AND recipient = ? AND name = ?",
                      (sender, recipient, name)).fetchone():
            raise SecretError(f"{name!r} is already on its way from {sender} to {recipient}")
        db.execute("INSERT INTO vault_transfers (sender, recipient, name, blob, action, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                   (sender, recipient, name, blob, action, time.time()))


def _failed(row, why: str) -> None:
    """Outside the transaction that dropped the row: the audit and the mailbox write on their own."""
    audit.finish(row["action"], "failed")
    mailbox.enqueue(mesh.BEACON_PEER, row["sender"], "notice",
                    f"Beacon: your secret {row['name']!r} for {row['recipient']} was not delivered: {why} "
                    "Nothing was kept. Send it again.")


def transfer_orders(agent_id: str) -> list[dict]:
    """What `agent_id`'s sync must upload from its outbox."""
    with opstore.connect() as db:
        return [{"id": r["id"], "name": r["name"]} for r in db.execute(
            "SELECT id, name FROM vault_transfers WHERE sender = ? AND blob IS NULL ORDER BY id", (agent_id,))]


def transfer_upload(agent_id: str, transfer_id: int, data: bytes | None) -> None:
    """The sender's sync answers an order with the file, or None when there is none."""
    with opstore.connect() as db:
        row = db.execute("SELECT * FROM vault_transfers WHERE id = ? AND sender = ? AND blob IS NULL",
                         (transfer_id, agent_id)).fetchone()
        if row is None:
            raise SecretError("no such transfer waits for an upload")
        usable = bool(data) and len(data) <= MAX_FILE
        if usable:
            db.execute("UPDATE vault_transfers SET blob = ? WHERE id = ?",
                       (_seal(data, _transfer_aad(row["sender"], row["recipient"], row["name"])), transfer_id))
        else:
            db.execute("DELETE FROM vault_transfers WHERE id = ?", (transfer_id,))
    if not usable:
        _failed(row, f"there is no file {row['name']!r} in your beacon-secrets/outbox, or it is empty or over "
                     f"{MAX_FILE // 1024} KiB.")


def transfer_inbox(agent_id: str) -> list[dict]:
    """Files for `agent_id`'s sync to write into its inbox. Nothing while its chat is open to anyone."""
    if not enabled() or agent_id in mesh.open_chats():
        return []
    with opstore.connect() as db:
        rows = db.execute("SELECT * FROM vault_transfers WHERE recipient = ? AND blob IS NOT NULL ORDER BY id",
                          (agent_id,)).fetchall()
    return [{"id": r["id"], "file": f"from-{r['sender']}.{r['name']}",
             "data": base64.b64encode(_unseal(r["blob"], _transfer_aad(r["sender"], agent_id, r["name"]))).decode()}
            for r in rows]


def transfer_received(agent_id: str, header: str | None) -> None:
    """The recipient's sync lists the ids it wrote. Forget them, and tell the agent where they are."""
    ids = [int(i) for i in (header or "").split(",") if i.strip().isdigit()]
    done = []
    with opstore.connect() as db:
        for tid in ids:
            row = db.execute("SELECT * FROM vault_transfers WHERE id = ? AND recipient = ? AND blob IS NOT NULL",
                             (tid, agent_id)).fetchone()
            if row is not None:
                db.execute("DELETE FROM vault_transfers WHERE id = ?", (tid,))
                done.append(row)
    for row in done:
        audit.finish(row["action"], "succeeded")
        mailbox.enqueue(mesh.BEACON_PEER, agent_id, "notice",
                        f"Beacon: {row['sender']} sent you a secret: beacon-secrets/inbox/from-{row['sender']}.{row['name']}. "
                        "Delete it when you no longer need it.")


def expire_transfers() -> None:
    """Whatever has waited a day goes, and its sender is told. No timer: each pull calls this."""
    with opstore.connect() as db:
        lapsed = db.execute("SELECT * FROM vault_transfers WHERE created_at < ?", (time.time() - TRANSFER_TTL,)).fetchall()
        db.execute("DELETE FROM vault_transfers WHERE created_at < ?", (time.time() - TRANSFER_TTL,))
    for row in lapsed:
        _failed(row, "its host did not take part within a day (the sync must be version 9 or later).")
