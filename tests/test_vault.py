"""The vault (backend/vault.py): a person stores a secret and grants it to an agent; the agent's host
sync pulls it with its own token and writes it into .env. It reaches an agent Beacon has no SSH to.

What matters: the value is ciphertext in the store, never in a listing, an audit row or an answer to
anyone but that agent's own pull; only a person's session may change anything; the host reports back
what it holds; and a revoked or withheld secret leaves the .env."""

import importlib.util
import json
from pathlib import Path

import pytest
from conftest import make_host
from fastapi.testclient import TestClient

from backend import audit, mesh, opstore, store, vault
from backend.app import app
from backend.schemas import Agent, SecretError

SYNC_PATH = Path(__file__).parents[1] / "backend" / "drivers" / "hermes_mesh_sync.py"
VALUE = "sk-live 'quoted' #hash \\ back"
ORIGIN = {"origin": "http://testserver"}


@pytest.fixture
def agents(fleet, monkeypatch):
    """Two agents in the mesh, one on a host Beacon has no SSH to."""
    monkeypatch.setenv("BEACON_SECRETS_KEY", "test-vault-key")
    monkeypatch.setenv(mesh.SECRET_ENV, "test-mesh-secret")
    monkeypatch.setenv(mesh.PUBLIC_URL_ENV, "http://beacon.test:8642")
    store.upsert_host(make_host(id="h1"))
    store.upsert_host(make_host(id="no-ssh").model_copy(update={"ssh": None}))
    for id_, host in (("alpha", "h1"), ("bravo", "no-ssh")):
        store.upsert_agent(Agent.model_validate({"id": id_, "type": "hermes", "host": host,
                                                 "reach": {"endpoint": f"http://{id_}.test:9900", "network": "tailnet"}}))


def _pull(c, agent="bravo", version="8", seen=None, received=None):
    headers = {"Authorization": f"Bearer {mesh.token(agent, mesh.BEACON_PEER)}", "X-Beacon-Sync-Version": version}
    if seen:
        headers["X-Beacon-Secrets"] = seen
    if received:
        headers["X-Beacon-Secret-Received"] = received
    response = c.get(f"/mesh/{agent}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def test_the_value_is_ciphertext_and_only_its_agent_gets_it(agents):
    vault.put("llm-key", VALUE, "tom@example.com", "main provider key")
    vault.grant("llm-key", "bravo", "LLM_API_KEY", "tom@example.com")

    with opstore.connect() as db:
        dump = "\n".join(db.iterdump())
    assert VALUE not in dump and "sk-live" not in dump
    assert vault.for_agent("bravo") == {"LLM_API_KEY": VALUE}
    assert vault.for_agent("alpha") == {}
    shown = json.dumps(vault.listing())
    assert "sk-live" not in shown and "LLM_API_KEY" in shown


def test_a_row_moved_to_another_name_does_not_open(agents):
    vault.put("one", "value-one", "tom")
    vault.put("two", "value-two", "tom")
    with opstore.connect() as db:
        blob = db.execute("SELECT blob FROM vault_secrets WHERE name = 'one'").fetchone()["blob"]
        db.execute("UPDATE vault_secrets SET blob = ? WHERE name = 'two'", (blob,))
    vault.grant("two", "bravo", "TWO", "tom")
    with pytest.raises(Exception):
        vault.for_agent("bravo")


def test_the_vault_is_off_without_a_key(agents, monkeypatch):
    monkeypatch.delenv("BEACON_SECRETS_KEY")
    with pytest.raises(SecretError, match="BEACON_SECRETS_KEY"):
        vault.put("k", "v", "tom")
    assert vault.for_agent("bravo") == {}


@pytest.mark.parametrize("value", ["", "two\nlines", "has ${HOME} in it", "x" * 5000])
def test_values_that_would_break_a_dotenv_file_are_refused(agents, value):
    with pytest.raises(SecretError):
        vault.put("k", value, "tom")


@pytest.mark.parametrize("env", ["lower", "A2A_PORT", "BEACON_BOARD_TOKEN", "PATH", "LD_PRELOAD", "1X", "HERMES_HOME"])
def test_a_grant_cannot_take_a_variable_beacon_or_the_system_uses(agents, env):
    vault.put("k", "v", "tom")
    with pytest.raises(SecretError):
        vault.grant("k", "bravo", env, "tom")


def test_grants_follow_the_agent_and_the_secret(agents, monkeypatch):
    vault.put("k", "v", "tom")
    with pytest.raises(SecretError, match="no agent"):
        vault.grant("k", "nobody", "K", "tom")
    with pytest.raises(SecretError, match="no secret"):
        vault.grant("nope", "bravo", "K", "tom")
    store.upsert_agent(Agent(id="plain", type="hermes", host="h1"))
    with pytest.raises(SecretError, match="not in the mesh"):
        vault.grant("k", "plain", "K", "tom")
    vault.put("other", "w", "tom")
    vault.grant("k", "bravo", "K", "tom")
    with pytest.raises(SecretError, match="already gets"):
        vault.grant("other", "bravo", "K", "tom")
    monkeypatch.setattr(mesh, "open_chats", lambda: {"alpha": ["GATEWAY_ALLOW_ALL_USERS"], "bravo": ["X"]})
    with pytest.raises(SecretError, match="open to anyone"):
        vault.grant("k", "alpha", "K", "tom")
    assert vault.for_agent("bravo") == {}  # and one that opens its chat later stops getting it


def test_deleting_a_secret_takes_its_grants_with_it(agents):
    vault.put("k", "v", "tom")
    vault.grant("k", "bravo", "K", "tom")
    vault.delete("k")
    assert vault.for_agent("bravo") == {} and vault.listing() == []
    with pytest.raises(SecretError):
        vault.delete("k")


# --- the API ------------------------------------------------------------------


def test_only_a_person_changes_the_vault_and_the_audit_has_names_only(agents, human_client, mcp_client):
    url = "/api/vault/llm-key"
    asked = human_client.put(url, json={"value": VALUE}, headers=ORIGIN).json()
    assert asked["would_run"] and asked["clearance"] == "CL4" and vault.listing() == []

    assert human_client.put(url, json={"value": VALUE, "confirm": True}, headers=ORIGIN).json() == {"ok": True}
    grant = human_client.put(f"{url}/grants/bravo", json={"env": "LLM_API_KEY", "confirm": True}, headers=ORIGIN)
    assert grant.json() == {"ok": True}

    listed = human_client.get("/api/vault").json()
    assert listed["enabled"] and listed["secrets"][0]["grants"][0] == {
        "agent": "bravo", "env": "LLM_API_KEY", "granted_by": "tom@example.com", "seen_at": None, "delivered": False}
    assert "sk-live" not in json.dumps(listed) + json.dumps(audit.recent())
    assert {r["capability"] for r in audit.recent()} == {"vault_write"}

    assert mcp_client.get("/api/vault").status_code == 403
    assert mcp_client.put(url, json={"value": "x", "confirm": True}).status_code == 403
    assert mcp_client.delete(f"{url}/grants/bravo?confirm=true").status_code == 403

    assert human_client.delete(f"{url}/grants/bravo?confirm=true", headers=ORIGIN).json() == {"ok": True}
    assert human_client.delete(f"{url}?confirm=true", headers=ORIGIN).json() == {"ok": True}
    assert human_client.get("/api/vault").json()["secrets"] == []
    assert all(r["outcome"] in ("succeeded", None) for r in audit.recent())


def test_a_refused_change_is_a_conflict_and_recorded_as_failed(agents, human_client):
    answer = human_client.put("/api/vault/k/grants/bravo", json={"env": "K", "confirm": True}, headers=ORIGIN)
    assert answer.status_code == 409 and "no secret" in answer.text
    assert audit.recent()[0]["outcome"] == "failed"


# --- the pull -----------------------------------------------------------------


def test_the_pull_carries_the_secret_to_a_sync_that_knows_it_and_learns_it_arrived(agents):
    vault.put("llm-key", VALUE, "tom")
    vault.grant("llm-key", "bravo", "LLM_API_KEY", "tom")
    with TestClient(app) as c:
        assert "secrets" not in _pull(c, version="7")  # an older sync is sent nothing
        assert not vault.listing()[0]["grants"][0]["delivered"]

        assert _pull(c)["secrets"] == {"LLM_API_KEY": VALUE}
        assert not vault.listing()[0]["grants"][0]["delivered"]  # sent is not held

        _pull(c, seen=f"LLM_API_KEY:{vault.digest(VALUE)}")
        assert vault.listing()[0]["grants"][0]["delivered"]

        vault.put("llm-key", "rotated", "tom")  # a new value is not delivered until the host says so
        assert not vault.listing()[0]["grants"][0]["delivered"]
        assert _pull(c, seen=f"LLM_API_KEY:{vault.digest(VALUE)}")["secrets"] == {"LLM_API_KEY": "rotated"}
        assert not vault.listing()[0]["grants"][0]["delivered"]
        _pull(c, seen=f"LLM_API_KEY:{vault.digest('rotated')}")
        assert vault.listing()[0]["grants"][0]["delivered"]


def test_a_pull_without_a_vault_says_so(agents, monkeypatch):
    monkeypatch.delenv("BEACON_SECRETS_KEY")
    with TestClient(app) as c:
        assert _pull(c)["secrets"] is None


# --- the host sync ------------------------------------------------------------


@pytest.fixture
def host(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("hermes_mesh_sync", SYNC_PATH)
    sync = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sync)
    restarts = []
    monkeypatch.setattr(sync, "restart", lambda cfg, state: restarts.append(1))
    fake = tmp_path / "hermes"
    fake.write_text("#!/bin/sh\nexit 0\n")
    fake.chmod(0o755)
    (tmp_path / "beacon" / "mesh").mkdir(parents=True)
    state = tmp_path / "state"
    state.mkdir()
    (state / "token").write_text("tok")
    env = tmp_path / ".env"
    (state / "sync.json").write_text(json.dumps({"beacon": f"file://{tmp_path / 'beacon'}", "agent": "alpha",
                                                 "hermes": [str(fake)], "env_file": str(env)}))

    class Host:
        pass

    h = Host()
    h.sync, h.state, h.env, h.restarts = sync, state, env, restarts

    def serve(secrets, inbox=None):
        mesh_config = {"agent": "alpha", "beacon": None, "listen": {"port": 9900, "host": None},
                       "inbound": {"beacon": "tk"}, "outbound": [], "board": None, "skills": [], "secrets": secrets,
                       "secret_inbox": inbox or [], "secret_outbox": []}
        (tmp_path / "beacon" / "mesh" / "alpha").write_text(json.dumps({**mesh_config, "beacon": f"file://{tmp_path / 'beacon'}"}))

    h.serve = serve
    h.lines = lambda: env.read_text().splitlines()
    return h


def test_the_sync_writes_quoted_values_restarts_on_change_and_removes_what_is_revoked(host):
    host.env.write_text("MINE=keep\n")
    host.serve({"LLM_API_KEY": VALUE})
    host.sync.sync(host.state)

    quoted = "LLM_API_KEY='sk-live \\'quoted\\' #hash \\\\ back'"
    assert quoted in host.lines() and "MINE=keep" in host.lines() and len(host.restarts) == 1
    assert host.sync.secrets_header(host.state) == {"X-Beacon-Secrets": f"LLM_API_KEY:{host.sync.secret_digest(VALUE)}"}

    host.sync.sync(host.state)  # nothing changed: no rewrite churn, no restart
    assert len(host.restarts) == 1

    host.serve({"LLM_API_KEY": "rotated"})
    host.sync.sync(host.state)
    assert "LLM_API_KEY='rotated'" in host.lines() and len(host.restarts) == 2

    host.serve({})  # revoked
    host.sync.sync(host.state)
    assert not any(line.startswith("LLM_API_KEY") for line in host.lines()) and "MINE=keep" in host.lines()
    assert len(host.restarts) == 3 and host.sync.secrets_header(host.state) == {}


def test_a_beacon_with_the_vault_off_takes_nothing_away(host):
    host.serve({"LLM_API_KEY": "kept"})
    host.sync.sync(host.state)
    host.serve(None)
    host.sync.sync(host.state)
    assert "LLM_API_KEY='kept'" in host.lines()


def test_the_sync_refuses_names_it_must_not_write_even_from_beacon(host):
    host.serve({"A2A_PORT": "1", "PATH": "/x", "ok_lower": "v", "GOOD": "fine", "MULTI": "a\nb"})
    host.sync.sync(host.state)
    keys = {line.split("=", 1)[0] for line in host.lines()}
    assert "GOOD" in keys and not keys & {"PATH", "ok_lower", "MULTI"}
    assert "A2A_PORT=9900" in host.lines()  # Beacon's own setting is not overwritten by a secret


# --- agents sending each other files when one has no SSH -----------------------------------------------


def _notices(agent):
    with opstore.connect() as db:
        return [r["body"] for r in db.execute("SELECT body FROM mailbox WHERE recipient = ? AND kind = 'notice'", (agent,))]


@pytest.fixture
def three(agents):
    """alpha has SSH; bravo and charlie have none."""
    store.upsert_agent(Agent.model_validate({"id": "charlie", "type": "hermes", "host": "no-ssh",
                                             "reach": {"endpoint": "http://charlie.test:9900", "network": "tailnet"}}))


def _upload(c, agent, transfer, data, token_for=None):
    return c.post(f"/mesh/{agent}/secrets/{transfer}", json={"data": data},
                  headers={"Authorization": f"Bearer {mesh.token(token_for or agent, mesh.BEACON_PEER)}"})


def _b64(raw: bytes) -> str:
    import base64
    return base64.b64encode(raw).decode()


def test_a_file_travels_from_one_sync_to_the_other_and_is_forgotten(three):
    from backend import secret_pipe
    assert not secret_pipe.direct("bravo", "charlie")
    path = secret_pipe.send("bravo", "charlie", "token")
    assert path == "beacon-secrets/inbox/from-bravo.token"
    assert audit.recent()[0]["outcome"] == "requested"
    with TestClient(app) as c:
        assert _pull(c, "charlie", version="9")["secret_inbox"] == []  # nothing yet: bravo has not uploaded
        assert _pull(c, "bravo", version="9")["secret_outbox"] == [{"id": 1, "name": "token"}]
        assert "secret_outbox" not in _pull(c, "bravo", version="8")  # an older sync is asked for nothing

        assert _upload(c, "bravo", 1, _b64(b"s3cret\x00bytes")).status_code == 200
        assert _pull(c, "bravo", version="9")["secret_outbox"] == []
        with opstore.connect() as db:
            assert b"s3cret" not in "\n".join(db.iterdump()).encode()

        inbox = _pull(c, "charlie", version="9")["secret_inbox"]
        assert inbox == [{"id": 1, "file": "from-bravo.token", "data": _b64(b"s3cret\x00bytes")}]
        assert _pull(c, "charlie", version="9")["secret_inbox"] == inbox  # offered until the host says it has it

        after = _pull(c, "charlie", version="9", received="1")
        assert after["secret_inbox"] == []
    assert audit.recent()[0]["outcome"] == "succeeded"
    assert any("from-bravo.token" in n for n in _notices("charlie")) and not any("s3cret" in n for n in _notices("charlie"))


def test_a_missing_file_tells_the_sender_and_keeps_nothing(three):
    from backend import secret_pipe
    secret_pipe.send("bravo", "charlie", "nothing-here")
    with TestClient(app) as c:
        assert _upload(c, "bravo", 1, None).status_code == 200
    assert audit.recent()[0]["outcome"] == "failed"
    assert any("not delivered" in n and "nothing-here" in n for n in _notices("bravo"))
    assert vault.transfer_orders("bravo") == []


def test_only_the_sender_may_upload_and_only_once(three):
    from backend import secret_pipe
    secret_pipe.send("bravo", "charlie", "token")
    with TestClient(app) as c:
        assert _upload(c, "charlie", 1, _b64(b"x")).status_code == 409  # not charlie's order
        assert c.post("/mesh/bravo/secrets/1", json={"data": "eA=="}, headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert _upload(c, "bravo", 1, "not base64!").status_code == 422
        assert _upload(c, "bravo", 1, _b64(b"x")).status_code == 200
        assert _upload(c, "bravo", 1, _b64(b"y")).status_code == 409


def test_a_sender_with_ssh_is_read_at_once_and_the_rules_still_hold(three, monkeypatch):
    from backend import secret_pipe
    files = {"token": b"from-the-host"}
    monkeypatch.setattr(secret_pipe, "read", lambda agent, name: files[name])
    monkeypatch.setattr(secret_pipe, "remove", lambda agent, name: files.pop(name))
    secret_pipe.send("alpha", "bravo", "token")
    assert files == {} and vault.transfer_orders("alpha") == []
    assert vault.transfer_inbox("bravo")[0]["file"] == "from-alpha.token"

    files["token"] = b"again"
    with pytest.raises(SecretError, match="already on its way"):
        secret_pipe.send("alpha", "bravo", "token")
    assert files == {"token": b"again"}  # the failed send keeps the sender's file

    monkeypatch.setattr(mesh, "may_call", lambda caller, target: False)
    with pytest.raises(SecretError, match="may not send"):
        secret_pipe.send("bravo", "charlie", "other")


def test_without_the_vault_key_a_relayed_send_is_refused_and_recorded(three, monkeypatch):
    from backend import secret_pipe
    monkeypatch.delenv("BEACON_SECRETS_KEY")
    with pytest.raises(SecretError, match="BEACON_SECRETS_KEY"):
        secret_pipe.send("bravo", "charlie", "token")
    assert audit.recent()[0]["outcome"] == "failed"


def test_a_recipient_with_an_open_chat_gets_nothing_and_a_day_later_the_sender_is_told(three, monkeypatch):
    from backend import secret_pipe
    secret_pipe.send("bravo", "charlie", "token")
    with TestClient(app) as c:
        _upload(c, "bravo", 1, _b64(b"x"))
    with monkeypatch.context() as m:
        m.setattr(mesh, "open_chats", lambda: {"charlie": ["GATEWAY_ALLOW_ALL_USERS"]})
        assert vault.transfer_inbox("charlie") == []
    assert vault.transfer_inbox("charlie")

    with opstore.connect() as db:
        db.execute("UPDATE vault_transfers SET created_at = created_at - ?", (vault.TRANSFER_TTL + 1,))
    vault.expire_transfers()
    assert audit.recent()[0]["outcome"] == "failed" and any("within a day" in n for n in _notices("bravo"))
    with opstore.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM vault_transfers").fetchone()[0] == 0


def test_the_sync_uploads_what_it_was_told_to_and_writes_what_it_was_sent(host, monkeypatch):
    sent = []

    class Done:
        def close(self):
            pass

    monkeypatch.setattr(host.sync.urllib.request, "urlopen", lambda request, timeout=0: sent.append(request) or Done())
    box = host.env.parent / "beacon-secrets"
    (box / "outbox").mkdir(parents=True)
    (box / "outbox" / "token").write_bytes(b"payload")
    (box / "outbox" / "link").symlink_to(box / "outbox" / "token")
    cfg = json.loads((host.state / "sync.json").read_text())

    host.sync.upload_outbox(cfg, "tok", {"secret_outbox": [{"id": 4, "name": "token"}, {"id": 5, "name": "gone"},
                                                          {"id": 6, "name": "link"}, {"id": 7, "name": "../x"}]})
    assert [json.loads(r.data)["data"] for r in sent] == [_b64(b"payload"), None, None, None]
    assert not (box / "outbox" / "token").exists() and (box / "outbox" / "link").is_symlink()

    host.sync.write_inbox(cfg, host.state, {"secret_inbox": [
        {"id": 8, "file": "from-bravo.token", "data": _b64(b"hello")},
        {"id": 9, "file": "../escape", "data": _b64(b"no")},
        {"id": 10, "file": "bad-data", "data": "***"}]})
    target = box / "inbox" / "from-bravo.token"
    assert target.read_bytes() == b"hello" and target.stat().st_mode & 0o777 == 0o600
    assert (box / "inbox").stat().st_mode & 0o777 == 0o700 and not (host.env.parent / "escape").exists()
    assert host.sync.secrets_header(host.state) == {"X-Beacon-Secret-Received": "8"}
    assert not list((box / "inbox").glob(".tmp.*"))


def test_a_pull_clears_what_it_reported_and_a_failed_one_does_not(host):
    (host.state / "secrets.received").write_text("3,4")
    (host.env.parent / "beacon" / "mesh" / "alpha").unlink(missing_ok=True)
    host.sync.sync(host.state)  # Beacon unreachable: the report stands for the next pull
    assert (host.state / "secrets.received").read_text() == "3,4"
    host.serve(None)
    host.sync.sync(host.state)
    assert not (host.state / "secrets.received").exists()
    host.serve(None, inbox=[{"id": 11, "file": "from-bravo.k", "data": _b64(b"v")}])
    host.sync.sync(host.state)
    assert (host.state / "secrets.received").read_text() == "11"
