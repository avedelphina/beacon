"""Jobs: long work on an agent's host that outlives the page that asked for it.

A request over SSH ends when its connection does: a closed page or a Beacon restart leaves nobody
who knows how it went. A job is a record in Beacon's database that the host's own sync picks up on
its next pull (so it needs no SSH, and works behind NAT), runs detached, and reports on, until it
ends. Beacon learns how it ended from that report.

Only fixed kinds exist, each implemented in the host sync (drivers/hermes_mesh_sync.py), which takes
nothing from a job but ids and a file name it made itself. Beacon cannot make a host run a command
of its own choosing this way.

- snapshot: Hermes's own `hermes backup`, kept on the agent's host. A snapshot holds secrets (`.env`,
  tokens, conversations), so it never passes through Beacon: the report holds a name, a size, a hash
  and a file count. Off-host copies are for the operator's backup system (Borg, restic).
- restore: Hermes's own `hermes import`, from a snapshot taken here, after the host checked its hash.
  Hermes restores the whole install, every profile of it, and does not delete files made after the
  snapshot: it puts back what was in it.

A job whose host stays silent is `lost`, never guessed to have worked or failed.
"""

import json
import re
import time

from . import opstore, store
from .drivers import get_driver

KINDS = ("snapshot", "restore")
ACTIVE = ("queued", "running")
SILENT_SECONDS = 30 * 60  # a running job the host has not mentioned since: its sync reports every few minutes
UNTAKEN_SECONDS = 24 * 3600  # a queued job its host never picked up
KEEP_SNAPSHOTS = 3  # on the host, newest first; older ones are removed by the host after a new one succeeds
FILE_RE = re.compile(r"beacon-snapshot-\d{1,12}\.zip")


class JobError(ValueError):
    pass


def install_key(agent):
    return getattr(get_driver(agent.type), "install_key", lambda _: None)(agent)


def affected(agent_id: str) -> list[str]:
    """Every agent in this one's Hermes install: a snapshot holds them all, and a restore replaces them all."""
    agent = store.get_agent(agent_id, resolved=True)
    key = install_key(agent)
    if key is None:
        return [agent_id]
    return sorted(a.id for a in (store.get_agent(b.id, resolved=True) for b in store.list_agents())
                  if a.type == agent.type and install_key(a) == key)


def _decode(row) -> dict:
    return {**dict(row), "args": json.loads(row["args"]), "result": json.loads(row["result"]) if row["result"] else None}


def get(job_id: int) -> dict:
    with opstore.connect() as db:
        row = db.execute("SELECT * FROM host_jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        raise store.NotFound(f"job {job_id} not found")
    return _decode(row)


def list_for(agent_id: str, limit: int = 20) -> list[dict]:
    with opstore.connect() as db:
        return [_decode(r) for r in db.execute("SELECT * FROM host_jobs WHERE agent = ? ORDER BY id DESC LIMIT ?",
                                               (agent_id, limit))]


def snapshots(agent_id: str) -> list[dict]:
    """The agent's snapshots the host still holds, newest first: finished jobs whose file the host has not removed."""
    return [j for j in list_for(agent_id, 200) if j["kind"] == "snapshot" and j["state"] == "done"
            and j["result"] and not j["result"].get("removed")]


def check_supported(agent) -> None:
    """Refuse before anything is queued: no host sync to run it, or a place Beacon does not know how to snapshot."""
    if agent.reach is None or agent.type not in ("hermes",):
        raise JobError(f"{agent.id} is not an agent whose host sync can run jobs")
    if agent.reach.via:
        raise JobError(f"{agent.id} is served by {agent.reach.via}'s gateway and has no host sync of its own: "
                       f"{agent.reach.via} holds its files, so take the snapshot there")
    if install_key(agent) is None:
        raise JobError(f"{agent.id} runs in a container: Beacon does not snapshot those yet, so use the container's own backup")


def request(agent_id: str, kind: str, actor: str, args: dict | None = None) -> dict:
    """Queue a job for the agent's host. One at a time per install: two backups or a restore beside a backup
    would be reading and writing the same files."""
    if kind not in KINDS:
        raise JobError(f"kind must be one of {', '.join(KINDS)}")
    agent = store.get_agent(agent_id, resolved=True)
    check_supported(agent)
    args = dict(args or {})
    sharing = affected(agent_id)
    if kind == "snapshot":
        args["keep"] = KEEP_SNAPSHOTS
    else:
        snap = next((s for s in snapshots(agent_id) if s["id"] == args.get("snapshot")), None)
        if snap is None:
            raise JobError(f"{agent_id} has no snapshot {args.get('snapshot')} on its host")
        args = {"snapshot": snap["id"], "file": snap["result"]["file"], "sha256": snap["result"]["sha256"],
                "size": snap["result"]["size"]}
    with opstore.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        busy = db.execute(f"SELECT id, agent, kind FROM host_jobs WHERE state IN ('queued', 'running') AND agent IN"
                          f" ({','.join('?' * len(sharing))})", sharing).fetchone()
        if busy:
            raise JobError(f"job {busy['id']} ({busy['kind']}, {busy['agent']}) is still running on this install: wait for it")
        now = time.time()
        job_id = db.execute("INSERT INTO host_jobs (agent, kind, state, args, requested_by, created_at, updated_at)"
                            " VALUES (?, ?, 'queued', ?, ?, ?, ?)", (agent_id, kind, json.dumps(args), actor, now, now)).lastrowid
    return get(job_id)


def offer(agent_id: str) -> list[dict]:
    """For the agent's mesh config: what its host should be running or start. Only ids, a kind and the
    arguments Beacon built; the host decides how."""
    with opstore.connect() as db:
        rows = db.execute("SELECT id, kind, args FROM host_jobs WHERE agent = ? AND state IN ('queued', 'running')"
                          " ORDER BY id", (agent_id,)).fetchall()
    return [{"id": r["id"], "kind": r["kind"], "args": json.loads(r["args"])} for r in rows]


def _text(value, limit: int) -> str | None:
    return value[:limit] if isinstance(value, str) and value else None


def report(agent_id: str, job_id: int, state: str, result: dict | None, error: str | None) -> dict:
    """What the host says about a job. A job that already ended stays as it ended, so a late or repeated report
    changes nothing."""
    if state not in ("running", "done", "failed"):
        raise JobError("state must be running, done or failed")
    now = time.time()
    with opstore.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM host_jobs WHERE id = ? AND agent = ?", (job_id, agent_id)).fetchone()
        if row is None:
            raise store.NotFound(f"job {job_id} not found")
        if row["state"] not in ACTIVE:
            return _decode(row)
        kept = None
        if state == "done" and row["kind"] == "snapshot":
            name = (result or {}).get("file")
            if not isinstance(name, str) or not FILE_RE.fullmatch(name) or name != f"beacon-snapshot-{job_id}.zip":
                raise JobError("a snapshot's report names its file beacon-snapshot-<job id>.zip")
            kept = {"file": name, "size": int((result or {}).get("size") or 0), "files": int((result or {}).get("files") or 0),
                    "sha256": _text((result or {}).get("sha256"), 64), "removed": False}
            if not kept["sha256"]:
                raise JobError("a snapshot's report holds its sha256")
        elif state == "done":
            kept = {k: _text((result or {}).get(k), 200) for k in ("note",)}
        db.execute("UPDATE host_jobs SET state = ?, updated_at = ?, started_at = COALESCE(started_at, ?), finished_at = ?,"
                   " result = ?, error = ? WHERE id = ?",
                   (state, now, now, None if state == "running" else now, json.dumps(kept) if kept else None,
                    _text(error, 400) if state == "failed" else None, job_id))
        if state == "done" and row["kind"] == "snapshot":
            # The host removes the oldest ones it holds (args.keep) when a new one succeeds, and says which.
            for gone in (result or {}).get("pruned") or []:
                if isinstance(gone, str) and FILE_RE.fullmatch(gone):
                    _mark_removed(db, agent_id, gone)
    return get(job_id)


def _mark_removed(db, agent_id: str, file: str) -> None:
    for row in db.execute("SELECT id, result FROM host_jobs WHERE agent = ? AND kind = 'snapshot' AND state = 'done'", (agent_id,)):
        result = json.loads(row["result"] or "{}")
        if result.get("file") == file:
            db.execute("UPDATE host_jobs SET result = ? WHERE id = ?", (json.dumps({**result, "removed": True}), row["id"]))


def expire(now: float | None = None) -> int:
    """For the scheduler: a job the host stopped mentioning, or never took, is lost. Beacon does not
    guess which way it went; the next snapshot or a look at the host settles it."""
    now = time.time() if now is None else now
    with opstore.connect() as db:
        cursor = db.execute(
            "UPDATE host_jobs SET state = 'lost', finished_at = ?, error = CASE state WHEN 'queued' THEN"
            " 'its host never picked it up' ELSE 'its host stopped reporting on it' END"
            " WHERE (state = 'running' AND updated_at < ?) OR (state = 'queued' AND created_at < ?)",
            (now, now - SILENT_SECONDS, now - UNTAKEN_SECONDS))
        return cursor.rowcount
