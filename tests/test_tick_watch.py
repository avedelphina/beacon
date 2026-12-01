"""The scheduler tick watches for quiet agents, can be watched itself, and is in the audit log."""

import time

from fastapi.testclient import TestClient

from backend import app as app_module
from backend import audit, auth, availability, cron_store, notify, opstore, scheduler, store
from backend.schemas import CronJob
from backend.ssh import SSHResult
from tests.conftest import make_agent, make_host


def _listening(since_seconds_ago: float, last_beat_seconds_ago: float = 0) -> None:
    now = time.time()
    with opstore.connect() as db:
        db.execute("INSERT OR REPLACE INTO heartbeats VALUES ('app', ?, ?)",
                   (now - since_seconds_ago, now - last_beat_seconds_ago))


def _silent_agent(monkeypatch) -> list:
    """One agent that last synced two hours ago; returns who was reported."""
    store.upsert_host(make_host())
    store.upsert_agent(make_agent(reach={"endpoint": "http://100.64.0.9:9900", "network": "n"}))
    availability.record_pull("a1")
    with opstore.connect() as db:
        db.execute("UPDATE agent_seen SET last_pull = ?", (time.time() - 7200,))
    told = []
    monkeypatch.setattr(notify, "agent_quiet", lambda agent, seconds: told.append(agent))
    return told


def test_nobody_is_quiet_while_beacon_was_not_there_to_hear(fleet, monkeypatch):
    told = _silent_agent(monkeypatch)
    notify.quiet_agents()                       # the app never ran
    _listening(3600, last_beat_seconds_ago=900)
    notify.quiet_agents()                       # the app is down now
    _listening(60)
    notify.quiet_agents()                       # just back: agents have not had time to sync
    assert told == []
    _listening(availability.SYNC_FRESH_SECONDS + 1)
    notify.quiet_agents()
    assert told == ["a1"]


def test_a_gap_in_the_heartbeat_starts_listening_again(fleet):
    availability.beat("app", now=1000)
    availability.beat("app", now=1060)
    assert availability._heartbeat("app") == (1000, 1060)
    availability.beat("app", now=5000)
    assert availability._heartbeat("app") == (5000, 5000)


def test_the_app_writes_its_heartbeat_on_start(fleet):
    with TestClient(app_module.app):
        assert availability._heartbeat("app") is not None


def test_the_tick_alone_reports_a_quiet_agent(fleet, monkeypatch):
    told = _silent_agent(monkeypatch)
    _listening(3600)
    assert scheduler.main(["tick", "--utc"]) == 0
    assert told == ["a1"]
    assert availability.tick_alive()


def test_a_tick_that_could_not_do_its_work_is_not_alive(fleet, monkeypatch):
    def broken():
        raise RuntimeError("db busy")
    monkeypatch.setattr(notify, "quiet_agents", broken)
    scheduler.main(["tick", "--utc"])
    assert not availability.tick_alive()


def test_a_monitor_reads_the_tick_without_a_session(fleet, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    client = TestClient(app_module.app)
    assert client.get("/healthz/tick").status_code == 503
    availability.beat("tick")
    answer = client.get("/healthz/tick")
    assert (answer.status_code, answer.json()) == (200, {"ok": True})
    assert not availability.tick_alive(now=time.time() + availability.TICK_STALE_SECONDS + 1)


def _job(action: str, **extra) -> None:
    store.upsert_host(make_host())
    store.upsert_agent(make_agent())
    cron_store.upsert_cron_job(CronJob(id="j1", schedule="* * * * *", command={"action": action},
                                       target_agent_ids=["a1"], **extra))


def test_a_cron_run_is_in_the_audit_log_with_how_it_ended(fleet, fake_ssh):
    _job("restart")
    scheduler.tick()
    fake_ssh.result = SSHResult(ok=False, stdout="", stderr="no route", returncode=255)
    scheduler.tick()
    newest, first = audit.recent()
    assert (first["via"], first["capability"], first["clearance"], first["target"]) == ("scheduler", "restart", "CL2", "a1")
    assert (first["outcome"], newest["outcome"]) == ("succeeded", "failed")
    assert "j1" in first["detail"]
    assert audit.VIA.get() != "scheduler"       # only for the tick's own runs


def test_a_timed_out_cron_run_did_not_finish(fleet, monkeypatch):
    _job("restart", timeout=1)
    monkeypatch.setattr(scheduler, "_run_action", lambda *_: time.sleep(1.5))
    scheduler.tick()
    assert audit.recent()[0]["outcome"] == "did not finish"


def test_a_cron_status_check_is_a_read_and_not_in_the_audit_log(fleet, fake_ssh):
    _job("status")
    scheduler.tick()
    assert audit.recent() == []
