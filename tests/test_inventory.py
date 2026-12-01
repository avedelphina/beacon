"""Fleet inventory: what the host sync reads, what Beacon keeps of it, and what it says needs attention."""
import importlib.util
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import inventory, mesh, store
from backend.app import app
from backend.schemas import Agent, Host

SYNC_PATH = Path(__file__).parents[1] / "backend" / "drivers" / "hermes_mesh_sync.py"
GOOD = {"hermes": "0.23.5", "commit": "a428f5344f77", "runtime": "systemd", "active_state": "active",
        "sub_state": "running", "plugins": [{"name": "p", "version": "1.0", "status": "enabled", "source": "git"}],
        "disk_free_mb": 100000, "disk_total_mb": 200000, "mem_free_mb": 1, "mem_total_mb": 2}


@pytest.fixture
def sync():
    spec = importlib.util.spec_from_file_location("hermes_mesh_sync", SYNC_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def client(fleet, monkeypatch):
    monkeypatch.setenv(mesh.SECRET_ENV, "s")
    store.upsert_host(Host.model_validate({"id": "h1", "address": "10.0.0.1", "ssh": {"user": "u", "key": "/k"}}))
    store.upsert_agent(_agent("alpha"))
    store.upsert_agent(_agent("bravo"))
    return TestClient(app)


def _agent(id_, via=None):
    record = {"id": id_, "type": "hermes", "host": "h1"}
    if via:
        record["reach"] = {"network": "n", "endpoint": "http://127.0.0.1:9", "via": via}
    return Agent.model_validate(record)


def _post(client, agent_id, body, token_for=None):
    return client.post(f"/mesh/{agent_id}/inventory", json=body,
                       headers={"Authorization": f"Bearer {mesh.token(token_for or agent_id, mesh.BEACON_PEER)}"})


def _rows(client):
    return {row["id"]: row for row in client.get("/api/inventory").json()}


def test_only_the_agents_own_token_reports_and_the_size_is_limited(client):
    assert _post(client, "alpha", GOOD, token_for="bravo").status_code == 401
    assert client.post("/mesh/alpha/inventory", json=GOOD).status_code == 401
    assert _post(client, "alpha", {"hermes": "x" * inventory.MAX_REPORT_BYTES}).status_code == 413
    assert _post(client, "alpha", {"hermes": "x" * 100}).status_code == 422
    assert _rows(client)["alpha"]["freshness"] == "not reporting"
    assert _post(client, "alpha", GOOD).status_code == 200


def test_the_view_says_what_needs_attention(client):
    _post(client, "alpha", GOOD)
    rows = _rows(client)
    assert (rows["alpha"]["state"], rows["alpha"]["freshness"], rows["alpha"]["attention"]) == ("active", "current", [])
    assert rows["bravo"]["attention"] == ["not reporting"]
    assert rows["bravo"]["state"] == "unknown" and rows["bravo"]["plugins"] is None

    agents = store.list_agents()
    late = {r["id"]: r for r in inventory.view(agents, now=inventory.time.time() + inventory.STALE_SECONDS + 1)}
    assert late["alpha"]["attention"] == ["report is stale"]


def test_an_operators_client_is_not_part_of_the_fleet_view(client):
    store.upsert_agent(Agent.model_validate({"id": "claude-1", "type": "client", "host": "h1",
                                             "client": {"board": True, "acts_for": "a@b.example"}}))
    assert set(_rows(client)) == {"alpha", "bravo"}


def test_history_holds_changes_between_values_that_were_read(client):
    _post(client, "alpha", GOOD)  # where history starts: no change
    _post(client, "alpha", {**GOOD, "hermes": None, "plugins": None, "active_state": None})  # a failed check
    _post(client, "alpha", GOOD)
    assert client.get("/api/agents/alpha/inventory/changes").json() == []

    _post(client, "alpha", {**GOOD, "commit": "bbbbbbb", "active_state": "failed",
                            "plugins": [{"name": "q", "version": "2", "status": "enabled"}]})
    changes = {c["field"]: (c["old"], c["new"]) for c in client.get("/api/agents/alpha/inventory/changes").json()}
    assert changes == {"commit": ("a428f5344f77", "bbbbbbb"), "state": ("active", "failed"),
                       "plugin:p": ("1.0 enabled", None), "plugin:q": (None, "2 enabled")}


def test_a_served_profile_shows_its_doors_gateway_but_not_plugins(client):
    door = _agent("door")
    door.reach = Agent.model_validate({"id": "x", "type": "hermes", "host": "h1",
                                       "reach": {"network": "n", "endpoint": "http://127.0.0.1:8"}}).reach
    store.upsert_agent(door)
    store.upsert_agent(_agent("served", via="door"))
    _post(client, "door", GOOD)
    row = _rows(client)["served"]
    assert (row["via"], row["hermes"], row["state"], row["plugins"]) == ("door", "0.23.5", "active", None)


def test_sync_reads_the_version_line(sync, monkeypatch):
    line = "Hermes Agent v0.23.5 (2026.9.24) · stable · local a428f5344f77\nInstall directory: /x\n"
    monkeypatch.setattr(sync, "output_of", lambda *a, **k: line)
    assert sync.version_facts({"hermes": ["hermes"]}) == {"hermes": "0.23.5", "commit": "a428f5344f77"}
    monkeypatch.setattr(sync, "output_of", lambda *a, **k: "Hermes Agent v0.21.0 (2026.1.1)\n")
    assert sync.version_facts({"hermes": ["hermes"]}) == {"hermes": "0.21.0", "commit": None}
    monkeypatch.setattr(sync, "output_of", lambda *a, **k: None)
    assert sync.version_facts({"hermes": ["hermes"]}) == {"hermes": None, "commit": None}


def test_sync_asks_the_service_manager_that_runs_the_agent(sync, monkeypatch):
    asked = []

    def answer(command, env=None, timeout=60):
        asked.append(command)
        if command[1:2] == ["inspect"]:
            return "running\n"
        return "LoadState=loaded\nActiveState=activating\nSubState=auto-restart\n"

    monkeypatch.setattr(sync, "output_of", answer)
    monkeypatch.setattr(sync.sys, "platform", "linux")
    assert sync.service_facts({}, {"service": "hermes-gateway"}) == {
        "runtime": "systemd", "active_state": "activating", "sub_state": "auto-restart"}
    docker = {"restart": ["docker", "restart", "-t", "120", "box"]}
    assert sync.service_facts(docker, {})["active_state"] == "running"
    assert asked[-1][-1] == "box"
    # A name that is not a unit name never reaches a command.
    asked.clear()
    assert sync.service_facts({}, {"service": "--help"})["runtime"] is None
    assert not asked


def test_sync_report_round_trips_into_beacons_model(sync, tmp_path, monkeypatch):
    (tmp_path / "meminfo").write_text("MemTotal:  2048 kB\nMemAvailable: 1024 kB\n")
    assert sync.host_facts(tmp_path, tmp_path / "meminfo")["mem_free_mb"] == 1
    sent = {}

    class Response:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, n): return b""

    monkeypatch.setattr(sync.urllib.request, "urlopen",
                        lambda request, timeout: sent.update(url=request.full_url, body=request.data) or Response())
    monkeypatch.setattr(sync, "output_of", lambda command, *a, **k:
                        "No plugins installed" if "plugins" in command else None)
    cfg = {"beacon": "https://b.example", "env_file": str(tmp_path / ".env"), "hermes": ["hermes"]}
    sync.report_inventory(cfg, tmp_path, "t", {"url": "https://elsewhere.example/x"})
    assert not sent  # the token goes only to Beacon's own address
    sync.report_inventory(cfg, tmp_path, "t", {"url": "https://b.example/mesh/alpha/inventory", "service": "s"})
    report = inventory.Report.model_validate(json.loads(sent["body"]))
    assert report.plugins == [] and report.hermes is None and report.disk_total_mb
    assert not (tmp_path / "inventory.json").exists()  # a failed version check is asked again


def _declare(agent_id, **desired):
    agent = store.get_agent(agent_id)
    agent.desired = desired
    store.upsert_agent(agent)


def test_drift_compares_the_record_with_what_the_host_found(client):
    _declare("alpha", hermes="a428f53", config={"model": {"default": "m"}, "skip": None}, env_keys=["KEY"])
    wanted = mesh.settings_wanted(store.get_agent("alpha"))
    _post(client, "alpha", GOOD)  # a sync that does not compare yet
    row = _rows(client)["alpha"]
    assert row["drift"]["hermes"]["status"] == "match"
    assert row["drift"]["settings"] == {"model.default": "unknown", "env:KEY": "unknown"} and row["attention"] == []

    _post(client, "alpha", {**GOOD, "commit": "bbbbbbb", "compared": wanted["digest"],
                            "settings": {"model.default": "differs", "env:KEY": "missing", "extra": "differs"}})
    row = _rows(client)["alpha"]
    assert row["drift"]["settings"] == {"model.default": "differs", "env:KEY": "missing"}
    assert row["attention"] == ["Hermes differs from record", "2 settings differ"]

    _declare("alpha", config={"model": {"default": "other"}})  # compared with the old list: unknown
    assert _rows(client)["alpha"]["drift"]["settings"] == {"model.default": "unknown"}


def test_a_served_profiles_settings_are_not_taken_from_its_doors_report(client):
    door = _agent("door")
    door.reach = Agent.model_validate({"id": "x", "type": "hermes", "host": "h1",
                                       "reach": {"network": "n", "endpoint": "http://127.0.0.1:8"}}).reach
    store.upsert_agent(door)
    store.upsert_agent(_agent("served", via="door"))
    for agent_id in ("door", "served"):
        _declare(agent_id, hermes="a428f53", env_keys=["KEY"])
    _post(client, "door", {**GOOD, "settings": {"env:KEY": "match"},
                           "compared": mesh.settings_wanted(store.get_agent("door"))["digest"]})
    drift = _rows(client)["served"]["drift"]
    assert drift["settings"] == {"env:KEY": "unknown"} and drift["hermes"]["status"] == "match"


def test_a_missing_template_reads_unreadable_and_a_commit_must_be_one(client):
    agent = store.get_agent("alpha")
    agent.templates = ["gone"]
    store.upsert_agent(agent)
    assert mesh.settings_wanted(agent) is None
    assert "record unreadable" in _rows(client)["alpha"]["attention"]
    for bad in ("v1.0", 1234567):
        with pytest.raises(ValueError):
            Agent.model_validate({"id": "a", "type": "hermes", "host": "h1", "desired": {"hermes": bad}})


def test_sync_sends_verdicts_and_never_live_values(sync, tmp_path, monkeypatch):
    live = {"model": {"default": "m", "api_key": "live-secret"}, "agent": {"max_turns": 5}}
    asked = []

    def run(command, **kwargs):
        key = command[-1]
        asked.append(key)
        if key in live:
            return sync.subprocess.CompletedProcess(command, 0, json.dumps(live[key]), "")
        return sync.subprocess.CompletedProcess(command, 1, "", f"Config key not set: {key}")

    monkeypatch.setattr(sync.subprocess, "run", run)
    (tmp_path / ".env").write_text("export PRESENT=live-secret\n")
    wanted = {"digest": "d", "env_keys": ["PRESENT", "ABSENT"], "config": {
        "model": {"default": "m", "api_key": "wanted", "base_url": "${URL}"},
        "agent": {"max_turns": 9}, "gone": {"x": 1}, "--help": {"x": 1}}}
    facts = sync.setting_facts({"hermes": ["hermes"]}, tmp_path, tmp_path, wanted)
    assert facts == {"compared": "d", "settings": {
        "model.default": "match", "model.api_key": "differs", "model.base_url": "missing",
        "agent.max_turns": "differs", "gone.x": "missing", "--help.x": "unknown",
        "env:PRESENT": "match", "env:ABSENT": "missing"}}
    assert "--help" not in asked and "live-secret" not in json.dumps(facts)
    assert not (tmp_path / "settings.json").exists()  # something was unknown: asked again
    live["model"]["base_url"] = "https://expanded.example"
    assert sync.setting_facts({"hermes": ["hermes"]}, tmp_path, tmp_path, wanted)["settings"]["model.base_url"] == "unknown"


def _news(now):
    return dict(inventory.new_problems(store.list_agents(), now=now))


def test_a_problem_is_told_once_and_again_only_after_it_was_seen_fixed(client):
    now = inventory.time.time()
    low = {**GOOD, "disk_free_mb": 100, "disk_total_mb": 100000, "backup_local_at": now - 10 * 86400}
    _post(client, "alpha", low)
    assert _news(now) == {"alpha": ["disk: low", "backup:local: old"]}
    assert _news(now) == {}
    row = _rows(client)["alpha"]
    assert row["attention"] == ["low disk space", "local backup old"] and row["backup_offhost_age"] is None

    # unreadable, and in between the two lines, neither clear nor raise
    _post(client, "alpha", {**low, "disk_free_mb": None, "backup_local_at": None})
    _post(client, "alpha", {**low, "disk_free_mb": 2500, "backup_local_at": None})
    assert _news(inventory.time.time()) == {}
    _post(client, "alpha", low)
    assert _news(inventory.time.time()) == {}

    _post(client, "alpha", {**low, "disk_free_mb": 50000})
    assert _news(inventory.time.time()) == {}
    _post(client, "alpha", low)
    assert _news(inventory.time.time()) == {"alpha": ["disk: low"]}
    changes = [(c["field"], c["old"], c["new"]) for c in inventory.history("alpha") if c["field"] == "disk"]
    assert changes == [("disk", "ok", "low"), ("disk", "low", "ok"), ("disk", "ok", "low")]


def test_drift_is_told_by_setting_and_forgotten_when_no_longer_declared(client):
    _declare("alpha", env_keys=["A", "B"])
    wanted = mesh.settings_wanted(store.get_agent("alpha"))
    report = {**GOOD, "disk_free_mb": None, "compared": wanted["digest"], "settings": {"env:A": "missing", "env:B": "match"}}
    _post(client, "alpha", report)
    assert _news(inventory.time.time()) == {"alpha": ["env:A: missing"]}
    _post(client, "alpha", {**report, "settings": {"env:A": "missing", "env:B": "missing"}})
    assert _news(inventory.time.time()) == {"alpha": ["env:B: missing"]}
    _declare("alpha")
    assert _news(inventory.time.time()) == {}
    assert [c["new"] for c in inventory.history("alpha")][:2] == ["not declared", "not declared"]


def test_reports_that_stop_are_told_only_while_the_sync_still_pulls_and_stays_so(client, monkeypatch):
    monkeypatch.setattr(inventory.availability, "heard_long_enough", lambda now: True)
    _post(client, "alpha", {**GOOD, "disk_free_mb": None})
    late = inventory.time.time() + inventory.STALE_SECONDS + 60
    assert _news(late) == {}  # no pull at all: that is a quiet agent's notice
    monkeypatch.setattr(inventory.availability, "last_pulls", lambda: {"alpha": late})
    assert _news(late) == {}  # first seen: a host that just woke reports next
    monkeypatch.setattr(inventory.availability, "last_pulls",
                        lambda: {"alpha": late + inventory.STOPPED_AFTER_SECONDS})
    assert _news(late + inventory.STOPPED_AFTER_SECONDS) == {"alpha": ["report: stopped"]}


def test_notices_go_to_operators_and_name_no_values(client, monkeypatch):
    from backend import auth, notify
    told = []
    monkeypatch.setattr(auth, "ALLOWED_EMAILS", {"op@example.com"})
    monkeypatch.setattr(notify, "_tell", lambda to, subject, body, **kw: told.append((to, subject, body, kw)))
    _post(client, "alpha", {**GOOD, "disk_free_mb": 1, "disk_total_mb": 2})
    notify.inventory_news()
    notify.inventory_news()
    [(to, subject, body, kw)] = told
    assert to == {"op@example.com"} and "alpha" in subject and "disk: low" in body and kw["bucket"] == "fleet"


def test_sync_reports_backup_stamps_and_nothing_without_one(sync, tmp_path):
    assert sync.backup_facts(tmp_path) == {"backup_local_at": None, "backup_offhost_at": None}
    (tmp_path / "backup.offhost").touch()
    facts = sync.backup_facts(tmp_path)
    assert facts["backup_local_at"] is None and facts["backup_offhost_at"] > 0
    assert inventory.Report.model_validate(facts)
