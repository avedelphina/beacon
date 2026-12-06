"""Giving an agent another id: `python -m backend.fleet rename OLD NEW [--apply]`.

An id is how everything refers to an agent: its record, the policy, cards, requests, mail,
conversations, health. All of it moves in one transaction, or nothing does. Not moved: text
people and agents wrote (a card's history says what happened, under the name it had then),
and the host: its sync token is derived from the id, so it needs `mesh rekey` afterwards.
"""

import json
import re

from . import opstore, policy, store
from .gitea_intake import AGENT_MAP_ENV
from .schemas import Agent, RESERVED_AGENT_IDS

# Columns whose value is an agent id (some also hold people's emails, which never equal an id).
# tests/test_rename.py fails when the schema has a text column in neither list.
COLUMNS = {
    "mailbox": ("sender", "recipient"),
    "cards": ("assignee", "created_by", "waiting_on", "help_by"),
    "card_events": ("author",),
    "projects": ("owner", "goal_by", "paused_by", "created_by"),
    "project_events": ("author",),
    "project_milestones": ("set_by", "closed_by"),
    "card_dependencies": ("created_by",),
    "workflow_requests": ("requester", "eligible_responder", "escalated_by", "answered_by", "on_behalf_of"),
    "workflow_events": ("actor",),
    "card_references": ("created_by",),
    "card_participants": ("agent",),
    "client_tokens": ("agent_id",),
    "chat_exposure": ("agent",),
    "host_actions": ("target",),
    "agent_seen": ("agent",),
    "health_events": ("agent",),
    "agent_reports": ("agent",),
    "agent_report_changes": ("agent",),
    "agent_problems": ("agent",),
    "asks": ("asker", "target"),
    "enrollments": ("agent",),
    "chat_threads": ("agent",),
    "chat_seen": ("agent",),
    "chat_help": ("agent",),
    "yolo": ("agent",),
    "hermes_approvals": ("agent",),
    "agent_profiles": ("agent",),
    "vault_grants": ("agent",),
    "vault_transfers": ("sender", "recipient"),
}
# Several ids in one value: "a,b" (who an owner's message is for) and ",a,b," (who still has to take it).
LISTS = {"chat_messages": ("agent", "pending")}
# JSON that names agents, and only under these keys: the rest of it is the requester's own data, where
# a mailbox or an account may well be called what an agent is.
JSON_COLUMNS = {"workflow_requests": {"target_json": ("agent_id", "agent"), "consulted_json": ("agent",)}}


class RenameError(ValueError):
    pass


def _listed(old: str, new: str, value: str) -> str:
    return ",".join(new if part == old else part for part in value.split(","))


def _in_json(old: str, new: str, text: str, keys: tuple[str, ...]) -> str | None:
    """The value with the id replaced where it names an agent (an object, or a list of them), else None."""
    value = json.loads(text)
    named = [(entry, key) for entry in (value if isinstance(value, list) else [value]) if isinstance(entry, dict)
             for key in keys if entry.get(key) == old]
    for entry, key in named:
        entry[key] = new
    return json.dumps(value) if named else None


# The policy's `tags:` list: names of tags, which may be spelled as an agent's id is.
_DECLARED_TAGS = re.compile(r"(?m)^tags:[ \t]*(?:\[[^\]]*\]|(?:\n[ \t]*-[^\n]*)+)")


def _in_policy(old: str, new: str, text: str) -> str:
    """The id as a selector, wherever it stands alone: not inside a longer id, not a tag's name,
    neither after `tag:` nor in the list of declared tags."""
    def renamed(part: str) -> str:
        return re.sub(rf"(?<![\w:*-]){re.escape(old)}(?![\w*-])", new, part)
    parts, end = [], 0
    for declared in _DECLARED_TAGS.finditer(text):
        parts += [renamed(text[end:declared.start()]), declared.group()]
        end = declared.end()
    return "".join(parts) + renamed(text[end:])


def _changes(db, old: str, new: str, apply: bool) -> dict[str, int]:
    done: dict[str, int] = {}

    def note(what: str, count: int) -> None:
        if count:
            done[what] = done.get(what, 0) + count

    for table, columns in COLUMNS.items():
        for column in columns:
            note(f"{table}.{column}", db.execute(f"SELECT count(*) FROM {table} WHERE {column} = ?", (old,)).fetchone()[0])
            if apply:
                db.execute(f"UPDATE {table} SET {column} = ? WHERE {column} = ?", (new, old))
    for table, columns in LISTS.items():
        for column in columns:
            rows = db.execute(f"SELECT rowid AS r, {column} AS v FROM {table} WHERE instr(',' || {column} || ',', ?) > 0",
                              (f",{old},",)).fetchall()
            note(f"{table}.{column}", len(rows))
            if apply:
                for row in rows:
                    db.execute(f"UPDATE {table} SET {column} = ? WHERE rowid = ?", (_listed(old, new, row["v"]), row["r"]))
    for table, columns in JSON_COLUMNS.items():
        for column, keys in columns.items():
            rows = db.execute(f"SELECT rowid AS r, {column} AS v FROM {table} WHERE instr({column}, ?) > 0",
                              (json.dumps(old),)).fetchall()
            changed = [(value, row["r"]) for row in rows if (value := _in_json(old, new, row["v"], keys))]
            note(f"{table}.{column}", len(changed))
            if apply:
                for value, rowid in changed:
                    db.execute(f"UPDATE {table} SET {column} = ? WHERE rowid = ?", (value, rowid))
    return done


def _records(db, old: str, new: str, apply: bool, actor: str) -> dict[str, int]:
    """The fleet's own records: the agent's, those that name it, and the policy text."""
    done: dict[str, int] = {}
    for row in db.execute("SELECT kind, id, body FROM fleet_records").fetchall():
        kind, id_, body = row["kind"], row["id"], row["body"]
        if kind == "agent":
            data = json.loads(body)
            if id_ == old:
                data["id"] = new
            if (data.get("reach") or {}).get("via") == old:
                data["reach"]["via"] = new
            callers = (data.get("reach") or {}).get("callers")
            if callers and old in callers:
                data["reach"]["callers"] = [new if c == old else c for c in callers]
            changed = json.dumps(data)
            if id_ != old and data == json.loads(body):
                continue
        elif kind == "cron":
            data = json.loads(body)
            if old not in data.get("target_agent_ids", []):
                continue
            data["target_agent_ids"] = [new if a == old else a for a in data["target_agent_ids"]]
            changed = json.dumps(data)
        elif kind == policy.KIND:
            changed = _in_policy(old, new, body)
            if changed == body:
                continue
            policy.parse(changed)  # never store a policy that does not load
        else:
            continue
        done[f"record: {kind} {id_}"] = 1
        if not apply:
            continue
        if kind == "agent" and id_ == old:
            store.drop(db, kind, old, action="renamed", actor=actor)
            store.put(db, kind, new, changed, actor=actor)
            # The agent's own history goes with it.
            db.execute("UPDATE fleet_history SET rid = ? WHERE kind = 'agent' AND rid = ?", (new, old))
        else:
            store.put(db, kind, id_, changed, actor=actor)
    return done


def rename(old: str, new: str, apply: bool = False, actor: str = "cli") -> dict[str, int]:
    """What carries the old id, and with `apply` moved to the new one: {what: how many}."""
    store.check_id(new)
    if new in RESERVED_AGENT_IDS:
        raise RenameError(f"{new!r} is reserved")
    agent = store.load("agent", old, Agent)  # NotFound when there is no such agent
    if agent.client is not None:
        raise RenameError("a client agent is not renamed: remove it and make another")
    with opstore.connect() as db:
        # Something else under the new id would be taken over, history and all.
        taken = db.execute("SELECT 1 FROM fleet_records WHERE id = ? AND kind IN ('agent', 'decommissioned')", (new,)).fetchone()
        leftovers = _changes(db, new, new, apply=False)
        if taken or leftovers:
            raise RenameError(f"{new!r} is or was in use: " + ", ".join(sorted(leftovers) or ["a fleet record"]))
        # The Agent model checks the new id the way a new record would be checked.
        Agent.model_validate({**agent.model_dump(mode="json"), "id": new})
        return {**_records(db, old, new, apply, actor), **_changes(db, old, new, apply)}


def warnings(old: str) -> list[str]:
    import os
    if json.dumps(old) in os.environ.get(AGENT_MAP_ENV, ""):
        return [f"{AGENT_MAP_ENV} still names {old!r}: change it in .env and restart Beacon"]
    return []
