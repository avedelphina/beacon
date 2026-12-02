"""Jobs: long work on an agent's host (snapshot, restore), run by its own sync, which says how it ended."""
import importlib.util
import json
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import inventory, jobs, mesh, scheduler, store
from backend.app import app
from backend.schemas import Agent, Host

SYNC_PATH = Path(__file__).parents[1] / "backend" / "drivers" / "hermes_mesh_sync.py"
HASH = "a" * 64


def _agent(id_, host="h1", via=None, desired=None):
    record = {"id": id_, "type": "hermes", "host": host, "desired": desired or {},
              "reach": {"network": "n", "endpoint": f"http://{id_}.test:9900", **({"via": via} if via else {})}}
    return Agent.model_validate(record)


@pytest.fixture
def world(fleet, monkeypatch):
    monkeypatch.setenv(mesh.SECRET_ENV, "s")
    for host in ("h1", "h2"):
        store.upsert_host(Host.model_validate({"id": host, "address": "10.0.0.1", "ssh": {"user": "u", "key": "/k"}}))
    for agent in (_agent("alpha"), _agent("bravo"), _agent("other", host="h2"), _agent("boxed", desired={"container": "c"}),
                  _agent("served", via="alpha"), _agent("user2", desired={"os_user": "second"})):
        store.upsert_agent(agent)
    return TestClient(app)


def _report(client, agent, job, body, token_for=None):
    return client.post(f"/mesh/{agent}/jobs/{job}", json=body,
                       headers={"Authorization": f"Bearer {mesh.token(token_for or agent, mesh.BEACON_PEER)}"})


def _snapshot(agent="alpha", file_hash=HASH):
    job = jobs.request(agent, "snapshot", "tom@example.com")
    jobs.report(agent, job["id"], "done", {"file": f"beacon-snapshot-{job['id']}.zip", "size": 10, "files": 3, "sha256": file_hash}, None)
    return job["id"]


def test_a_job_is_offered_to_its_host_and_the_host_says_how_it_went(world):
    job = jobs.request("alpha", "snapshot", "tom@example.com")
    assert job["state"] == "queued" and job["args"] == {"keep": jobs.KEEP_SNAPSHOTS}
    offered = mesh.config("alpha")["jobs"]
    assert offered == [{"id": job["id"], "kind": "snapshot", "args": {"keep": jobs.KEEP_SNAPSHOTS}}]
    assert mesh.config("bravo")["jobs"] == []                                   # another agent's job is not its host's

    assert _report(world, "alpha", job["id"], {"state": "running"}).json()["state"] == "running"
    done = {"state": "done", "result": {"file": f"beacon-snapshot-{job['id']}.zip", "size": 2048, "files": 9, "sha256": HASH,
                                        "pruned": []}}
    assert _report(world, "alpha", job["id"], done).json()["state"] == "done"
    assert mesh.config("alpha")["jobs"] == []                                   # over: no longer offered
    assert _report(world, "alpha", job["id"], {"state": "failed", "error": "late"}).json()["state"] == "done"  # as it ended
    kept = jobs.get(job["id"])
    assert kept["result"] == {"file": f"beacon-snapshot-{job['id']}.zip", "size": 2048, "files": 9, "sha256": HASH, "removed": False}
    assert [s["id"] for s in jobs.snapshots("alpha")] == [job["id"]]


def test_only_the_agents_own_token_reports_and_the_report_is_checked(world):
    job = jobs.request("alpha", "snapshot", "tom@example.com")["id"]
    assert _report(world, "alpha", job, {"state": "running"}, token_for="bravo").status_code == 401
    assert world.post(f"/mesh/alpha/jobs/{job}", json={"state": "running"}).status_code == 401
    assert _report(world, "bravo", job, {"state": "running"}).status_code == 404            # not bravo's job
    assert _report(world, "alpha", job, {"state": "weird"}).status_code == 422
    assert _report(world, "alpha", job, {"state": "done", "result": {"file": "../../etc/passwd", "sha256": HASH}}).status_code == 422
    assert _report(world, "alpha", job, {"state": "done", "result": {"file": f"beacon-snapshot-{job + 1}.zip", "sha256": HASH}}).status_code == 422
    assert jobs.get(job)["state"] == "queued"


def test_one_job_at_a_time_on_an_install_and_what_shares_one(world):
    assert jobs.affected("alpha") == ["alpha", "bravo", "served"]        # same host, same user: one Hermes install
    assert jobs.affected("user2") == ["user2"] and jobs.affected("other") == ["other"]
    first = jobs.request("alpha", "snapshot", "tom@example.com")
    with pytest.raises(jobs.JobError, match=f"job {first['id']}"):
        jobs.request("bravo", "snapshot", "tom@example.com")             # bravo shares alpha's install
    jobs.request("user2", "snapshot", "tom@example.com")                 # another user's install is another matter
    jobs.request("other", "snapshot", "tom@example.com")


def test_what_beacon_does_not_know_how_to_snapshot_is_refused_before_anything_is_queued(world):
    with pytest.raises(jobs.JobError, match="container"):
        jobs.request("boxed", "snapshot", "tom@example.com")
    with pytest.raises(jobs.JobError, match="served by alpha"):
        jobs.request("served", "snapshot", "tom@example.com")
    with pytest.raises(jobs.JobError, match="kind"):
        jobs.request("alpha", "format-disk", "tom@example.com")
    assert jobs.list_for("boxed") == [] and jobs.list_for("served") == []


def test_a_restore_names_a_snapshot_the_agent_holds_and_carries_its_hash(world):
    with pytest.raises(jobs.JobError, match="no snapshot 7"):
        jobs.request("alpha", "restore", "tom@example.com", {"snapshot": 7})
    snap = _snapshot("alpha")
    with pytest.raises(jobs.JobError, match="no snapshot"):
        jobs.request("bravo", "restore", "tom@example.com", {"snapshot": snap})     # a snapshot is its agent's own
    restore = jobs.request("alpha", "restore", "tom@example.com", {"snapshot": snap, "file": "../x", "sha256": "evil"})
    assert restore["args"] == {"snapshot": snap, "file": f"beacon-snapshot-{snap}.zip", "sha256": HASH, "size": 10}


def test_a_host_that_goes_quiet_is_lost_not_guessed(world):
    running, untaken = jobs.request("alpha", "snapshot", "t")["id"], jobs.request("other", "snapshot", "t")["id"]
    jobs.report("alpha", running, "running", None, None)
    assert jobs.expire(time.time() + 60) == 0
    assert jobs.expire(time.time() + jobs.SILENT_SECONDS + 60) == 1 and jobs.get(running)["state"] == "lost"
    assert jobs.get(untaken)["state"] == "queued"
    assert jobs.expire(time.time() + jobs.UNTAKEN_SECONDS + 60) == 1
    assert "never picked it up" in jobs.get(untaken)["error"]
    jobs.request("alpha", "snapshot", "t")                                  # a lost job no longer blocks the install


def test_the_scheduler_tick_expires_jobs(world, monkeypatch):
    calls = []
    monkeypatch.setattr(jobs, "expire", lambda: calls.append(1))
    scheduler.housekeeping()
    assert calls == [1]


def test_the_routes_gate_a_snapshot_and_a_restore_names_who_is_reached(world):
    would = world.post("/api/agents/alpha/snapshot").json()
    assert would["would_run"] and "alpha, bravo, served" in would["detail"] and would["clearance"] == "CL2"
    assert jobs.list_for("alpha") == []
    queued = world.post("/api/agents/alpha/snapshot?confirm=true").json()
    assert queued["state"] == "queued" and queued["kind"] == "snapshot"
    assert world.post("/api/agents/alpha/snapshot?confirm=true").status_code == 409     # one at a time
    assert world.post("/api/agents/boxed/snapshot?confirm=true").status_code == 409

    jobs.report("alpha", queued["id"], "done", {"file": f"beacon-snapshot-{queued['id']}.zip", "size": 1, "files": 1, "sha256": HASH}, None)
    gate = world.post("/api/agents/alpha/restore", json={"snapshot": queued["id"]}).json()
    assert gate["would_run"] and gate["clearance"] == "CL4"
    assert "alpha, bravo, served" in gate["detail"] and "what they did since is lost" in gate["detail"]
    assert world.post("/api/agents/alpha/restore", json={"snapshot": 99, "confirm": True}).status_code == 409
    restore = world.post("/api/agents/alpha/restore", json={"snapshot": queued["id"], "confirm": True}).json()
    assert restore["kind"] == "restore" and restore["args"]["file"] == f"beacon-snapshot-{queued['id']}.zip"
    listed = world.get("/api/agents/alpha/jobs").json()
    assert [j["kind"] for j in listed["jobs"]] == ["restore", "snapshot"] and listed["shares"] == ["alpha", "bravo", "served"]


def test_an_mcp_caller_cannot_restore(world, monkeypatch):
    from backend import auth
    snap = _snapshot("alpha")
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(auth, "MCP_TOKEN", "mcp-secret")
    response = world.post("/api/agents/alpha/restore", json={"snapshot": snap, "confirm": True},
                          headers={"Authorization": "Bearer mcp-secret"})
    assert response.status_code == 403 and jobs.list_for("alpha")[0]["kind"] == "snapshot"


# --- purge needs a recent off-host backup -------------------------------------------------------------

def _decommission(client, **body):
    return client.post("/api/agents/alpha/decommission", json={"confirm": True, **body})


def test_a_purge_needs_a_recent_offhost_backup_or_a_persons_reason(world):
    refused = _decommission(world, purge=True)
    assert refused.status_code == 409 and "no evidence" in refused.json()["detail"] and "override_backup" in refused.json()["detail"]
    assert _decommission(world, purge=True, override_backup=True).status_code == 422                    # a reason is needed
    assert _decommission(world, purge=True, override_backup=True, override_reason="ok").status_code == 422
    assert store.get_agent("alpha")                                                                       # nothing was archived


def test_a_recent_backup_stamp_lets_the_purge_reach_the_gate(world, monkeypatch):
    inventory.record(store.get_agent("alpha"), inventory.Report(backup_offhost_at=time.time() - 3600))
    gate = world.post("/api/agents/alpha/decommission", json={"purge": True}).json()
    assert gate["would_run"] and gate["clearance"] == "CL5"
    old = time.time() - 8 * 86400
    inventory.record(store.get_agent("alpha"), inventory.Report(backup_offhost_at=old))
    refused = world.post("/api/agents/alpha/decommission", json={"purge": True})
    assert refused.status_code == 409 and "8 days ago" in refused.json()["detail"]
    overridden = world.post("/api/agents/alpha/decommission", json={"purge": True, "override_backup": True,
                                                                    "override_reason": "a test agent, nothing in it"}).json()
    assert overridden["would_run"] and "a test agent, nothing in it" in overridden["detail"]


def test_decommission_without_purge_needs_no_backup(world):
    assert world.post("/api/agents/alpha/decommission", json={}).json()["would_run"]


# --- the host side ------------------------------------------------------------------------------------

FAKE_HERMES = """\
import sys, zipfile
args = sys.argv[1:]
if args[0] == "backup":
    with zipfile.ZipFile(args[args.index("-o") + 1], "w") as z:
        z.writestr("config.yaml", "x"); z.writestr("state.db", "y")
    print("Backup complete")
elif args[0] == "import":
    print("Done. Your Hermes configuration has been restored.")
else:
    sys.exit(2)
"""


@pytest.fixture
def host(tmp_path):
    spec = importlib.util.spec_from_file_location("hermes_mesh_sync", SYNC_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    home = tmp_path / "home"
    (home / "beacon-mesh").mkdir(parents=True)
    script = tmp_path / "hermes.py"
    script.write_text(FAKE_HERMES)
    cfg = {"beacon": "http://beacon.test", "agent": "alpha", "env_file": str(home / ".env"), "hermes": [sys.executable, str(script)]}
    posted = []
    module.post_job = lambda cfg_, token, job_id, body: posted.append((job_id, body)) or True
    return module, cfg, home, home / "beacon-mesh", posted


def _wait(path, seconds=15):
    end = time.time() + seconds
    while not path.exists() and time.time() < end:
        time.sleep(0.05)
    assert path.exists(), f"{path.name} never appeared"


def test_the_sync_runs_a_snapshot_detached_and_reports_it(host):
    sync, cfg, home, state, posted = host
    job = {"id": 5, "kind": "snapshot", "args": {"keep": 3}}
    sync.run_jobs(cfg, state, "tok", [job])
    assert posted == [(5, {"state": "running"})]
    _wait(state / "jobs" / "5.exit")
    sync.run_jobs(cfg, state, "tok", [job])
    file = home / "backups" / "beacon-snapshots" / "beacon-snapshot-5.zip"
    job_id, body = posted[-1]
    assert body["state"] == "done" and body["result"]["file"] == file.name and body["result"]["files"] == 2
    assert body["result"]["size"] == file.stat().st_size and body["result"]["sha256"] == sync.file_sha256(file)
    assert (state / "backup.local").exists()                                    # the inventory's local backup age
    assert oct(file.parent.stat().st_mode & 0o777) == "0o700"
    assert not list((state / "jobs").iterdir())                                 # reported: nothing left to report again


def test_a_report_beacon_did_not_take_is_made_again_and_old_snapshots_are_removed(host):
    sync, cfg, home, state, posted = host
    snapdir = home / "backups" / "beacon-snapshots"
    snapdir.mkdir(parents=True)
    for n, age in ((1, 400), (2, 300), (3, 200)):
        old = snapdir / f"beacon-snapshot-{n}.zip"
        old.write_text("old")
        import os
        os.utime(old, (time.time() - age, time.time() - age))
    sync.post_job = lambda *a: False                                            # Beacon is down
    job = {"id": 9, "kind": "snapshot", "args": {"keep": 2}}
    sync.run_jobs(cfg, state, "tok", [job])
    _wait(state / "jobs" / "9.exit")
    sync.run_jobs(cfg, state, "tok", [job])
    assert (state / "jobs" / "9.exit").exists()                                  # kept for the next run
    kept = sorted(f.name for f in snapdir.glob("*.zip"))
    assert kept == ["beacon-snapshot-3.zip", "beacon-snapshot-9.zip"]            # two newest, the new one among them
    sync.post_job = lambda cfg_, token, job_id, body: posted.append((job_id, body)) or True
    sync.run_jobs(cfg, state, "tok", [job])
    assert posted[-1][1]["state"] == "done" and not list((state / "jobs").iterdir())


def test_a_restore_checks_the_hash_and_the_name_before_it_runs_anything(host):
    sync, cfg, home, state, posted = host
    sync.run_jobs(cfg, state, "tok", [{"id": 1, "kind": "snapshot", "args": {"keep": 3}}])
    _wait(state / "jobs" / "1.exit")
    sync.run_jobs(cfg, state, "tok", [{"id": 1, "kind": "snapshot", "args": {"keep": 3}}])
    good = posted[-1][1]["result"]
    posted.clear()

    sync.run_jobs(cfg, state, "tok", [{"id": 2, "kind": "restore", "args": {"file": good["file"], "sha256": "0" * 64}}])
    assert posted[-1][1]["state"] == "failed" and "hash differs" in posted[-1][1]["error"]
    sync.run_jobs(cfg, state, "tok", [{"id": 3, "kind": "restore", "args": {"file": "../../etc/passwd", "sha256": good["sha256"]}}])
    assert posted[-1][1]["state"] == "failed" and "no snapshot" in posted[-1][1]["error"]
    assert not (state / "jobs" / "2.pid").exists() and not (state / "jobs" / "3.pid").exists()   # nothing was started

    sync.run_jobs(cfg, state, "tok", [{"id": 4, "kind": "restore", "args": {"file": good["file"], "sha256": good["sha256"]}}])
    _wait(state / "jobs" / "4.exit")
    sync.run_jobs(cfg, state, "tok", [{"id": 4, "kind": "restore", "args": {"file": good["file"], "sha256": good["sha256"]}}])
    assert posted[-1] == (4, {"state": "done", "result": {"note": f"restored from {good['file']}"}})


def test_a_job_that_died_or_a_kind_that_does_not_exist_is_dealt_with(host):
    sync, cfg, home, state, posted = host
    (state / "jobs").mkdir()
    (state / "jobs" / "6.pid").write_text("99999999")                            # no such process, and no exit code
    sync.run_jobs(cfg, state, "tok", [{"id": 6, "kind": "snapshot", "args": {}}, {"id": 7, "kind": "rm -rf", "args": {}},
                                     {"id": "8", "kind": "snapshot"}])
    assert [p[0] for p in posted] == [6] and posted[0][1]["state"] == "failed" and "stopped without saying" in posted[0][1]["error"]


def test_a_failed_backup_leaves_no_snapshot_behind(host):
    sync, cfg, home, state, posted = host
    cfg["hermes"] = ["sh", "-c", "echo disk full; exit 1", "x"]
    job = {"id": 3, "kind": "snapshot", "args": {"keep": 3}}
    sync.run_jobs(cfg, state, "tok", [job])
    _wait(state / "jobs" / "3.exit")
    sync.run_jobs(cfg, state, "tok", [job])
    assert posted[-1][1]["state"] == "failed" and "exited 1" in posted[-1][1]["error"]
    assert not list((home / "backups" / "beacon-snapshots").glob("*.zip")) and not (state / "backup.local").exists()


def test_a_named_profile_snapshots_into_the_roots_backups(host, tmp_path):
    sync, *_ = host
    assert sync.snapshot_dir(tmp_path / "root" / "profiles" / "alpha") == tmp_path / "root" / "backups" / "beacon-snapshots"
    assert sync.hermes_root(tmp_path / "root") == tmp_path / "root"
