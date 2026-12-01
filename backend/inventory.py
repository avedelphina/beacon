"""What each agent's host runs, as its host sync reports it.

Reports come with the pull, not over SSH, so the view covers hosts Beacon cannot
reach. Unknown is an answer: a fact the host could not read stays None, an old
report reads stale, and an agent with no reporter reads as not reporting. A
report comes from the agent's own host and is shown as reported, nothing more.

Drift is what the record declares against what the report says: the Hermes commit,
and the verdict per setting that the host worked out itself, so no live value
arrives here. It is shown, never reverted.

History holds changes between values that were actually read: a check that fails
once is not a change, and the first report is where history starts.

A problem (drift, low disk, an old backup, reports that stopped) is told once, when
it is first seen, and again only after it was seen fixed. What cannot be read neither
raises nor clears one. Backups are known only by evidence: the backup job touches a
stamp file beside the host sync, and without it the age is unknown.
"""

import json
import time
from typing import Literal

from pydantic import BaseModel, Field

from . import availability, mesh, opstore, templates
from .drivers import DRIVERS, get_driver
from .schemas import Agent
from .store import NotFound

MAX_REPORT_BYTES = 64 * 1024
STALE_SECONDS = 15 * 60  # three missed syncs
HISTORY_PER_AGENT = 200
# Low below the first, fine again only above the second, so a disk near the line is told once.
LOW_DISK_MB, ENOUGH_DISK_MB = 2048, 3072
BACKUP_DAYS = {"local": 3, "offhost": 7}  # older than this is old
# A host that just woke pulls before it reports: reports count as stopped only if they stay so.
STOPPED_AFTER_SECONDS = 10 * 60
TRACKED = ("hermes", "commit", "runtime", "state")


class Plugin(BaseModel):
    name: str = Field(max_length=100)
    version: str = Field("", max_length=100)
    status: str = Field("", max_length=100)
    source: str = Field("", max_length=200)


class Report(BaseModel):
    hermes: str | None = Field(None, max_length=64)
    commit: str | None = Field(None, max_length=40)
    runtime: Literal["systemd", "launchd", "docker"] | None = None
    active_state: str | None = Field(None, max_length=32)
    sub_state: str | None = Field(None, max_length=32)
    plugins: list[Plugin] | None = Field(None, max_length=200)
    disk_free_mb: int | None = Field(None, ge=0, le=10**12)
    disk_total_mb: int | None = Field(None, ge=0, le=10**12)
    mem_free_mb: int | None = Field(None, ge=0, le=10**12)
    mem_total_mb: int | None = Field(None, ge=0, le=10**12)
    # The host's verdict per setting the record declares, and the digest of the list
    # it was given (backend/mesh.settings_wanted).
    settings: dict[str, Literal["match", "differs", "missing", "unknown"]] | None = Field(None, max_length=500)
    compared: str | None = Field(None, max_length=64)
    # When the backup job last touched its stamp (backend/drivers/hermes_mesh_sync.backup_facts).
    backup_local_at: float | None = Field(None, ge=0, le=10**11)
    backup_offhost_at: float | None = Field(None, ge=0, le=10**11)


def _tracked(agent: Agent, report: Report) -> dict:
    """The fields history is kept for; only those that were read."""
    values = {"hermes": report.hermes, "commit": report.commit, "runtime": report.runtime}
    state = get_driver(agent.type).service_state(report.runtime, report.active_state, report.sub_state)
    values["state"] = None if state == "unknown" else state
    found = {key: value for key, value in values.items() if value}
    if report.plugins is not None:
        found["plugins"] = {p.name: f"{p.version} {p.status}".strip() for p in report.plugins}
    return found


def _changes(known: dict, found: dict) -> list[tuple[str, str | None, str | None]]:
    changes = [(key, known[key], found[key]) for key in TRACKED
               if key in known and key in found and known[key] != found[key]]
    if "plugins" in known and "plugins" in found:
        old, new = known["plugins"], found["plugins"]
        changes += [(f"plugin:{name}", old.get(name), new.get(name))
                    for name in sorted(old.keys() | new.keys()) if old.get(name) != new.get(name)]
    return changes


def record(agent: Agent, report: Report, now: float | None = None) -> None:
    now = time.time() if now is None else now
    found = _tracked(agent, report)
    with opstore.connect() as conn:
        row = conn.execute("SELECT known FROM agent_reports WHERE agent = ?", (agent.id,)).fetchone()
        known = json.loads(row["known"]) if row else {}
        conn.executemany("INSERT INTO agent_report_changes (agent, field, old, new, at) VALUES (?, ?, ?, ?, ?)",
                         [(agent.id, *change, now) for change in _changes(known, found)])
        _trim(conn, agent.id)
        conn.execute("INSERT INTO agent_reports (agent, at, report, known) VALUES (?, ?, ?, ?) "
                     "ON CONFLICT (agent) DO UPDATE SET at = excluded.at, report = excluded.report, "
                     "known = excluded.known",
                     (agent.id, now, report.model_dump_json(), json.dumps({**known, **found})))


def _trim(conn, agent_id: str) -> None:
    conn.execute("DELETE FROM agent_report_changes WHERE agent = ? AND id NOT IN (SELECT id FROM "
                 "agent_report_changes WHERE agent = ? ORDER BY id DESC LIMIT ?)",
                 (agent_id, agent_id, HISTORY_PER_AGENT))


def history(agent_id: str, limit: int = 50) -> list[dict]:
    with opstore.connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT field, old, new, at FROM agent_report_changes WHERE agent = ? ORDER BY id DESC LIMIT ?",
            (agent_id, limit))]


def _wanted_names(wanted: dict) -> list[str]:
    """The names the host sync gives its verdicts (it walks the tree the same way)."""
    def walk(prefix, value):
        if isinstance(value, dict) and value:
            for key, child in value.items():
                yield from walk(f"{prefix}.{key}" if prefix else str(key), child)
        elif value is not None:  # None: no opinion, as in a config push
            yield prefix

    return [*(name for key, value in wanted["config"].items() for name in walk(str(key), value)),
            *(f"env:{key}" for key in wanted["env_keys"])]


def drift(agent: Agent, report: Report, own: bool) -> dict:
    """`own`: the report is this agent's, not that of the gateway serving it. The
    install is shared then, so the commit holds; its settings were not compared."""
    try:
        commit = templates.resolve(agent).get("hermes")
    except (NotFound, ValueError):
        return {"error": "a template of this agent cannot be read", "hermes": None, "settings": None}
    version = None
    if commit:
        found = report.commit
        status = ("unknown" if not found else
                  "match" if found.startswith(commit) or commit.startswith(found) else "differs")
        version = {"wanted": commit, "status": status}
    wanted = mesh.settings_wanted(agent)
    settings = None
    if wanted:
        verdicts = (report.settings or {}) if own and report.compared == wanted["digest"] else {}
        settings = {name: verdicts.get(name, "unknown") for name in _wanted_names(wanted)}
    return {"error": None, "hermes": version, "settings": settings}


def _backup_age(at: float | None, now: float) -> int | None:
    """None without evidence, and for a stamp more than a day ahead: no clock is that far off."""
    return None if at is None or at - now > 86400 else max(0, int(now - at))


def _backup_old(row: dict, kind: str) -> bool | None:
    age = row[f"backup_{kind}_age"]
    return None if age is None else age > BACKUP_DAYS[kind] * 86400


def _attention(row: dict, seen: dict) -> list[str]:
    """Why a person should look at this agent; empty when nothing says so."""
    if row["freshness"] == "not reporting":
        reasons = ["not reporting"]
    else:
        reasons = ["report is stale"] if row["freshness"] == "stale" else []
        if row["state"] != "active":
            reasons.append(f"gateway {row['state']}")
    if seen.get("health") in ("failing", "healing", "gave-up", "network"):
        reasons.append(f"health: {seen['health']}")
    if seen.get("restart_pending"):
        reasons.append("restart pending")
    if row["sync"] == "outdated":
        reasons.append("host sync outdated")
    if row["disk_free_mb"] is not None and row["disk_free_mb"] < LOW_DISK_MB:
        reasons.append("low disk space")
    reasons += [f"{label} backup old" for kind, label in (("local", "local"), ("offhost", "off-host"))
                if _backup_old(row, kind)]
    found = row["drift"]
    if found["error"]:
        reasons.append("record unreadable")
    if found["hermes"] and found["hermes"]["status"] == "differs":
        reasons.append("Hermes differs from record")
    off = sum(status in ("differs", "missing") for status in (found["settings"] or {}).values())
    if off:
        reasons.append(f"{off} setting{'s' if off > 1 else ''} differ{'' if off > 1 else 's'}")
    return reasons


def view(agents: list[Agent], now: float | None = None) -> list[dict]:
    """One row per agent. A profile another agent's gateway serves has no
    reporter of its own: it shows what that agent's sync reports about the
    gateway, and says so. Its plugins are not covered, so they stay unknown."""
    now = time.time() if now is None else now
    with opstore.connect() as conn:
        reports = {r["agent"]: r for r in conn.execute("SELECT agent, at, report FROM agent_reports")}
        seen = {r["agent"]: dict(r) for r in conn.execute(
            "SELECT agent, health, restart_pending, sync_hash FROM agent_seen")}
    rows = []
    for agent in agents:
        if agent.type not in DRIVERS:
            continue  # an operator's AI client has no host to report on
        door = agent.reach.via if agent.reach else None
        source = agent.id if agent.id in reports or not door else door
        found = reports.get(source)
        report = Report.model_validate_json(found["report"]) if found else Report()
        age = int(now - found["at"]) if found else None
        row = {
            "id": agent.id, "host": agent.host, "via": source if source != agent.id else None,
            **report.model_dump(),
            "age": age,
            "freshness": "not reporting" if age is None else "stale" if age > STALE_SECONDS else "current",
            "state": get_driver(agent.type).service_state(report.runtime, report.active_state, report.sub_state),
            "sync": availability.sync_status(agent, seen.get(source, {}).get("sync_hash")),
        }
        if source != agent.id:
            row["plugins"] = None
        del row["settings"], row["compared"]  # shown as drift, against what is declared now
        for kind in BACKUP_DAYS:
            row[f"backup_{kind}_age"] = _backup_age(row.pop(f"backup_{kind}_at"), now)
        row["drift"] = drift(agent, report, own=source == agent.id)
        row["attention"] = _attention(row, seen.get(source, {}))
        rows.append(row)
    return rows


def _problems(row: dict, pulled: float | None, now: float) -> dict[str, tuple[bool | None, str]]:
    """name -> (is it a problem now; None when that cannot be read, and what it is called)."""
    current = row["freshness"] == "current"
    drift = row["drift"]
    verdict = {"differs": True, "missing": True, "match": False, "unknown": None}
    found = {}
    if drift["hermes"]:
        found["hermes"] = (verdict[drift["hermes"]["status"]] if current else None, "differs")
    for name, status in (drift["settings"] or {}).items():
        found[f"setting:{name}"] = (verdict[status] if current else None, status if verdict[status] else "differs")
    if row["via"] is None:  # the rest is the host's: told once, for the agent that reports it
        free = row["disk_free_mb"] if current else None
        low = None if free is None or LOW_DISK_MB <= free < ENOUGH_DISK_MB else free < LOW_DISK_MB
        found["disk"] = (low, "low")
        for kind in BACKUP_DAYS:
            found[f"backup:{kind}"] = (_backup_old(row, kind) if current else None, "old")
        # The sync still pulls but its report stays old. A sync that stopped altogether is
        # the quiet-agent notice's to tell, under the policy's `quiet_after`.
        stopped = (row["freshness"] == "stale" and pulled is not None and now - pulled <= STALE_SECONDS
                   and availability.heard_long_enough(now))
        found["report"] = (True if stopped else False if current else None, "stopped")
    return found


def new_problems(agents: list[Agent], now: float | None = None) -> list[tuple[str, list[str]]]:
    """Problems nobody was told about yet, each claimed once, and kept in the history
    as they come and go. Called on every pull and every scheduler tick."""
    now = time.time() if now is None else now
    pulls = availability.last_pulls()
    news = []
    for row in view(agents, now):
        if row["drift"]["error"]:
            continue  # what the record declares cannot be read: nothing new, nothing cleared
        agent_id = row["id"]
        found = _problems(row, pulls.get(agent_id), now)
        fresh = []
        with opstore.connect() as conn:
            def note(name: str, old: str, new: str) -> None:
                conn.execute("INSERT INTO agent_report_changes (agent, field, old, new, at) VALUES (?, ?, ?, ?, ?)",
                             (agent_id, name, old, new, now))

            for name, (bad, word) in found.items():
                if bad:
                    conn.execute("INSERT OR IGNORE INTO agent_problems (agent, name, since, told) VALUES (?, ?, ?, 0)",
                                 (agent_id, name, now))
                    wait = STOPPED_AFTER_SECONDS if name == "report" else 0
                    if conn.execute("UPDATE agent_problems SET told = 1 WHERE agent = ? AND name = ? AND told = 0 "
                                    "AND since <= ?", (agent_id, name, now - wait)).rowcount:
                        note(name, "ok", word)
                        fresh.append(f"{name.removeprefix('setting:')}: {word}")
            for kept in conn.execute("SELECT name, told FROM agent_problems WHERE agent = ?", (agent_id,)).fetchall():
                name = kept["name"]
                if name in found and found[name][0] is not False:
                    continue  # still there, or cannot be read
                conn.execute("DELETE FROM agent_problems WHERE agent = ? AND name = ?", (agent_id, name))
                if kept["told"]:  # fixed, or no longer declared
                    note(name, found.get(name, (None, "differs"))[1], "ok" if name in found else "not declared")
            _trim(conn, agent_id)
        if fresh:
            news.append((agent_id, fresh))
    return news
