"""Renaming an agent moves everything that refers to it, or nothing."""

import json
import re

import pytest

from backend import board, chat, fleet, mesh, opstore, policy, rename, store
from backend.schemas import Agent
from tests.conftest import make_host

# Text columns that hold no agent id: words people wrote, hashes, names of other things, people's emails.
NOT_AGENTS = {
    "mailbox": {"kind", "body", "context_id", "state", "last_error"},
    "cards": {"title", "body", "project", "state", "next_action", "done_when", "links", "blocked_reason", "help_roles"},
    "card_events": {"kind", "body", "context_id"},
    "projects": {"name", "goal", "done_when", "state", "kind", "status", "links", "evidence"},
    "project_events": {"kind", "body"},
    "project_milestones": {"title", "done_when", "due", "state", "evidence"},
    "card_dependencies": set(),
    "workflow_requests": {"state", "kind", "capability", "title", "summary", "options_json", "response_json", "plan_revision",
                          "plan_hash", "consult_skipped", "consult_flag", "escalated_reason", "urgent_reason", "report_json"},
    "workflow_events": {"kind", "from_state", "to_state", "payload_json"},
    "client_tokens": {"token_hash", "label", "created_by", "revoked_by"},
    "intake_deliveries": {"source", "delivery_id", "claim_token"},
    "card_references": {"provider", "kind", "external_id", "url", "label", "last_seen_state"},
    "card_reference_claims": {"provider", "kind", "external_id"},
    "card_participants": {"gitea_login"},
    "chat_exposure": {"open_json"},
    "fleet_records": {"kind", "id", "body"},          # handled as records (rename._records)
    "host_actions": {"actor", "via", "capability", "clearance", "detail", "outcome"},
    "fleet_history": {"kind", "rid", "action", "body", "actor"},  # likewise
    "fleet_meta": {"key", "value"},
    "settings": {"key", "value", "updated_by"},
    "agent_seen": {"health", "health_detail", "sync_hash"},
    "health_events": {"state", "detail"},
    "agent_reports": {"report", "known"},
    "agent_problems": {"name"},
    "asks": {"question", "state", "closed_note"},
    "agent_report_changes": {"field", "old", "new"},
    "heartbeats": {"name"},          # Beacon's own processes
    "enrollments": {"code_hash", "docker", "docker_user", "created_by"},
    "push_subscriptions": {"endpoint", "email", "p256dh", "auth"},
    "chat_threads": {"owner", "title", "origin", "guest"},
    "chat_help": {"owner"},
    "yolo": {"owner"},
    "chat_messages": {"sender", "body", "state", "remote_id", "kind", "file"},
    "chat_rev": set(),
    "chat_grants": {"device_id"},
    "chat_seen": {"plugin", "hermes"},
    "hermes_approvals": {"owner", "request_id", "command", "reason", "platform", "asked_by", "choice", "outcome", "kind",
                         "choices", "answer"},
    "agent_profiles": {"name", "avatar_type", "agent_name", "agent_avatar_type"},
    "vault_secrets": {"name", "blob", "digest", "note", "updated_by"},
    "vault_grants": {"secret", "env", "granted_by", "seen_digest"},
    "vault_transfers": {"name", "blob"},
    "app_devices": {"id", "email", "name", "token_hash", "public_key", "presence_key", "apns_token", "apns_env", "sounds", "preview_key"},
}


def test_every_text_column_is_placed(fleet):
    """A new column that holds agent ids must be added to the rename, or listed here as one that does not."""
    with opstore.connect() as db:
        tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
        unplaced = []
        for table in tables:
            for column in db.execute(f"PRAGMA table_info({table})"):
                name, declared = column[1], column[2].upper()
                if declared != "TEXT":
                    continue
                known = (NOT_AGENTS.get(table, set()) | set(rename.COLUMNS.get(table, ()))
                         | set(rename.LISTS.get(table, ())) | set(rename.JSON_COLUMNS.get(table, ())))
                if name not in known:
                    unplaced.append(f"{table}.{name}")
    assert unplaced == []


@pytest.fixture
def renamed_fleet(fleet, monkeypatch):
    monkeypatch.setenv(mesh.SECRET_ENV, "test-mesh-secret")
    monkeypatch.setenv(mesh.PUBLIC_URL_ENV, "http://beacon.test")
    monkeypatch.setattr(board.mailbox, "deliver_pending", lambda agent: None)
    store.upsert_host(make_host("h1"))
    reach = {"endpoint": "http://100.64.0.9:9900", "network": "n", "board": True}
    for id_, extra in (("old-one", {}), ("old-one-b", {}), ("other", {"callers": ["old-one", "old-one-b"]})):
        store.upsert_agent(Agent.model_validate({"id": id_, "type": "hermes", "host": "h1", "owner": "ann@example.com",
                                                 "tags": ["old-one"] if id_ == "other" else [],
                                                 "reach": {**reach, **extra}}))
    policy.save('rules:\n  # old-one runs the house\n  - {from: [old-one], to: ["tag:old-one", old-one-b]}\n  - {from: [other], to: [old-one]}\n',
                "ann@example.com")
    card = board.create_card("old-one", "Fix the old-one thing")["id"]
    with opstore.connect() as db:  # assigned without the notice, which is not what is tested here
        db.execute("UPDATE cards SET assignee = ? WHERE id = ?", ("old-one", card))
    board.comment("old-one", card, "done by old-one")
    with opstore.connect() as db:
        db.execute("INSERT INTO chat_threads (agent, owner, title, origin, created_at, updated_at, read_at)"
                   " VALUES ('old-one', 'ann@example.com', 't', 'app', 1, 1, 1)")
        db.execute("INSERT INTO chat_messages (thread_id, sender, body, state, created_at, agent, pending, rev)"
                   " VALUES (1, 'owner', 'hi', 'queued', 1, 'old-one-b,old-one', ',old-one,old-one-b,', 1)")
    return card


def test_rename_moves_what_refers_to_the_agent_and_nothing_else(renamed_fleet):
    card = renamed_fleet
    planned = rename.rename("old-one", "fresh")
    assert planned and [a.id for a in store.list_agents()] == ["old-one", "old-one-b", "other"]  # a dry run

    assert rename.rename("old-one", "fresh", apply=True, actor="ann@example.com") == planned
    assert [a.id for a in store.list_agents()] == ["fresh", "old-one-b", "other"]
    assert store.get_agent("other").reach.callers == ["fresh", "old-one-b"] and store.get_agent("other").tags == ["old-one"]
    text = policy.read_text()
    # The id as a selector, and in the comment; not inside a longer id, not a tag of the same name.
    assert "from: [fresh], to: [\"tag:old-one\", old-one-b]" in text and "# fresh runs the house" in text
    assert "to: [fresh]" in text
    got = board.get_card(card)
    assert got["assignee"] == "fresh" and got["created_by"] == "fresh" and got["title"] == "Fix the old-one thing"
    assert {e["author"] for e in got["events"] if e["body"] == "done by old-one"} == {"fresh"}  # who moved, words kept
    with opstore.connect() as db:
        assert db.execute("SELECT agent FROM chat_threads").fetchone()[0] == "fresh"
        assert tuple(db.execute("SELECT agent, pending FROM chat_messages").fetchone()) == ("old-one-b,fresh", ",fresh,old-one-b,")
    assert [h["action"] for h in store.history("agent", "fresh")][0] == "set" and store.history("agent", "old-one") == []
    assert rename.rename("fresh", "old-one")  # the old name is free again


def test_only_the_keys_that_name_agents_count_in_a_requests_json(renamed_fleet):
    with opstore.connect() as db:
        db.execute("INSERT INTO workflow_requests (card_id, kind, state, requester, eligible_responder, capability, clearance,"
                   " title, summary, target_json, consulted_json, plan_revision, plan_hash, expires_at, created_at, updated_at)"
                   " VALUES (?, 'approval', 'expired', 'other', 'human', 'x', 4, 't', 's', ?, ?, 'r', 'h', 1, 1, 1)",
                   (renamed_fleet, json.dumps({"agent_id": "old-one", "mailboxes": ["fresh", "old-one"], "account_login": "fresh"}),
                    json.dumps([{"agent": "old-one", "said": "fresh"}])))
    # A mailbox or account of the new name does not make it taken.
    rename.rename("old-one", "fresh", apply=True)
    with opstore.connect() as db:
        target, consulted = db.execute("SELECT target_json, consulted_json FROM workflow_requests").fetchone()
    assert json.loads(target) == {"agent_id": "fresh", "mailboxes": ["fresh", "old-one"], "account_login": "fresh"}
    assert json.loads(consulted) == [{"agent": "fresh", "said": "fresh"}]


@pytest.mark.parametrize("declared", ["tags: [old-one, x]\n", "tags:\n  - old-one\n  - x\n", "tags: [x,\n  old-one]\n"])
def test_a_tag_spelled_as_the_id_keeps_its_name(declared):
    text = declared + "rules:\n  - {from: [old-one], to: [\"tag:old-one\"]}\n"
    assert rename._in_policy("old-one", "fresh", text) == declared + "rules:\n  - {from: [fresh], to: [\"tag:old-one\"]}\n"


def test_rename_refuses_an_id_in_use_or_a_bad_one(renamed_fleet):
    for new in ("old-one-b", "other", "owner"):
        with pytest.raises(rename.RenameError):
            rename.rename("old-one", new, apply=True)
    with pytest.raises(store.InvalidId):
        rename.rename("old-one", "Not Valid", apply=True)
    with pytest.raises(store.NotFound):
        rename.rename("nobody", "fresh", apply=True)
    assert [a.id for a in store.list_agents()] == ["old-one", "old-one-b", "other"]


def test_command_line_and_the_hosts_new_token(renamed_fleet, capsys):
    from backend import fleet as cli
    assert cli.main(["rename", "old-one", "fresh"]) == 0 and "nothing changed" in capsys.readouterr().out
    assert cli.main(["rename", "old-one", "fresh", "--apply"]) == 0
    capsys.readouterr()
    assert mesh.main(["rekey", "fresh"]) == 0
    script = capsys.readouterr().out
    assert mesh.token("fresh", mesh.BEACON_PEER) in script and "cfg['agent'] = 'fresh'" in script
    assert 'dir="$HOME/.hermes/beacon-mesh"' in script
