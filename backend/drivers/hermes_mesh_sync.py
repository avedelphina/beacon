"""Beacon A2A mesh sync for one Hermes profile.

Installed on the agent's host by `python -m backend.mesh install` and run
from cron. Pulls this agent's mesh config from Beacon (GET {beacon}/mesh/
{agent}, authenticated with the agent's own pull token) and applies it:
A2A_* settings into the profile's .env, the peer list into config.yaml's
`a2a_agents` via `hermes config set` — token *references* only, so
config.yaml never holds a secret.

Beacon only touches what it created. A record of its own names, kept in
managed.json beside this script, says which peers, callers and token
variables are Beacon's; anything else in the agent's A2A configuration (a peer
or caller the agent's owner added, a token for an outside service) is left
exactly as it is. With no managed.json nothing is Beacon's yet, so a fresh
install adopts nothing and removes nothing. `sync.py <state> --adopt` records
what Beacon would write right now as managed, without changing anything: use it
once on an install made before managed.json existed.

Tailscale-style resilience: if Beacon is unreachable nothing changes, and
the mesh keeps running on the last applied config. Messages the Beacon
mailbox held for this agent come along with the config (pull delivery): the
sync hands each one to the agent on this host and reports the result, so
Beacon never needs to reach the agent — it works behind NAT, too. Outbound changes go
live on the agent's next turn (Hermes re-reads .env and config.yaml).
Inbound ones — who may call in — are read once when the gateway starts, so
only those trigger a graceful `hermes gateway restart`, which waits for
running turns. Stdlib only: it runs on whatever python3 the host has.

Self-update. When Beacon's policy says `update_sync` for this agent, the pull
carries a checksum and an address for a newer copy of this script. The sync
fetches it from the same Beacon it pulls from (the pull token goes nowhere
else), checks it against the announced checksum, makes sure the new copy at
least starts (`--check`, under this same python), keeps the old one as
sync.py.prev, and swaps it in for the next run. Any failure leaves the running
script alone and is not retried for an hour.

Usage: python3 sync.py <state-dir>   (holds sync.json, token, logs)
"""

from __future__ import annotations

import datetime
import fcntl
import hashlib
import json
import os
import re
import errno
import shlex
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from pathlib import Path

# Read once, when Hermes's A2A adapter starts; a change needs a restart.
# Read when the gateway starts, so a change to any of them restarts it.
INBOUND_KEYS = ("A2A_PORT", "A2A_HOST", "A2A_AGENT_NAME", "A2A_PEER_TOKENS", "A2A_TRUSTED_PEERS",
                "A2A_REPLY_TIMEOUT")
BOARD_TOKEN_KEY = "BEACON_BOARD_TOKEN"
BOARD_SERVER = "beacon-board"
CHAT_PLUGIN = "beacon-chat"
CHAT_KEYS = ("BEACON_CHAT_URL", "BEACON_CHAT_TOKEN", "BEACON_CHAT_ALLOWED_USERS", "BEACON_CHAT_HOME_CHANNEL",
             "BEACON_CHAT_OWNER_IDS", "BEACON_CHAT_LOCAL")
MAX_LOG_BYTES = 1_000_000
MAX_SYNC_BYTES = 1_000_000
UPDATE_RETRY_SECONDS = 3600
# Announces that this sync delivers held messages itself (pull delivery).
SYNC_VERSION = "8"
# How long to wait for the agent's answer before leaving it to the agent's
# push to Beacon (backend/mailbox.py), so one long task never holds the sync.
LOCAL_REPLY_TIMEOUT = 60
# A restart still marked as running after this long is assumed dead
# (longer than Hermes 0.21's 30-minute graceful drain cap).
RESTART_STALE_SECONDS = 40 * 60
# Self-healing (fleet policy `health`, `heal: true`). Two failed probes count
# as "in a row" only this close together: a laptop that slept between two runs
# has not failed twice. Restarts are capped so a broken setup can't loop.
PROBE_TIMEOUT = 8
HEAL_WINDOW_SECONDS = 15 * 60
HEALS_PER_HOUR, HEALS_PER_DAY = 1, 3


def log(message: str) -> None:
    print(f"{datetime.datetime.now().isoformat(timespec='seconds')} {message}", flush=True)


def token_env(peer: str) -> str:
    return "A2A_TOKEN_" + peer.upper().replace("-", "_")


def entries(value: str) -> list:
    return [e for e in value.split(",") if e]


def entry_name(entry: str) -> str:
    return entry.split(":", 1)[0]


def new_token_envs(mesh: dict) -> list:
    return [token_env(peer["name"]) for peer in mesh["outbound"]]


def owned_keys(mesh: dict, managed: dict) -> set:
    """The .env keys Beacon writes or removes: the fixed A2A settings, the
    token variables it created before or creates now, the board token, and the
    chat settings while Beacon's chat plugin is, or is being, installed."""
    chat = set(CHAT_KEYS) if mesh.get("chat") or managed.get("chat") else set()
    return set(INBOUND_KEYS) | set(managed["token_envs"]) | set(new_token_envs(mesh)) | {BOARD_TOKEN_KEY} | chat


def env_settings(mesh: dict, pull_token: str, managed: dict, current: dict) -> dict:
    """The value of every key Beacon owns. The two caller lists are merged:
    entries Beacon never wrote (not in `managed`, not in this response) are
    kept as they are, then Beacon's current ones are added."""
    inbound = mesh["inbound"]
    mine = set(managed["inbound"]) | set(inbound)
    settings = {
        "A2A_PORT": str(mesh["listen"]["port"]),
        # How long the agent may work on one task before Hermes drops the answer.
        **({"A2A_REPLY_TIMEOUT": str(mesh["listen"]["reply_timeout"])} if mesh["listen"].get("reply_timeout") else {}),
        "A2A_AGENT_NAME": mesh["agent"],
        "A2A_PEER_TOKENS": ",".join(
            [e for e in entries(current.get("A2A_PEER_TOKENS", "")) if entry_name(e) not in mine]
            + [f"{name}:{tok}" for name, tok in inbound.items()]),
        "A2A_TRUSTED_PEERS": ",".join(
            [e for e in entries(current.get("A2A_TRUSTED_PEERS", "")) if e not in mine] + list(inbound)),
    }
    if mesh["listen"].get("host"):
        settings["A2A_HOST"] = mesh["listen"]["host"]
    for peer in mesh["outbound"]:
        settings[token_env(peer["name"])] = peer["token"]
    if mesh.get("board") and pull_token:
        settings[BOARD_TOKEN_KEY] = pull_token
    if mesh.get("chat") and pull_token:
        settings.update({"BEACON_CHAT_URL": mesh["chat"]["url"], "BEACON_CHAT_TOKEN": pull_token,
                         "BEACON_CHAT_ALLOWED_USERS": "owner", "BEACON_CHAT_HOME_CHANNEL": "owner"})
        ids = [i for i in mesh["chat"].get("owner_ids") or [] if re.fullmatch(r"[a-z0-9_-]+:[^,\s]+", i)]
        if ids:
            settings["BEACON_CHAT_OWNER_IDS"] = ",".join(ids)
        if mesh["chat"].get("local"):
            settings["BEACON_CHAT_LOCAL"] = "true"
    return settings


# Marks a peer whose entry was switched to its direct address because Beacon is unreachable.
DIRECT_NOW = "direct"


def peer_list(mesh: dict) -> dict:
    return {
        peer["name"]: {
            "url": peer["url"],
            "auth": {"type": "bearer", "token": "${env:%s}" % token_env(peer["name"])},
            "capabilities": peer.get("capabilities", []),
        }
        for peer in mesh["outbound"]
    }


def fall_back_to_direct(cfg: dict, state: Path) -> None:
    """Beacon is unreachable, so the mailbox route is down with it. A peer that
    has a direct address (`<peer>-direct` in the last pull) goes direct until a
    pull works again; the next successful pull sets the mailbox route back, because
    the recorded state no longer matches its entry (backend/mesh.py)."""
    managed = load_managed(state)
    for name, direct in managed.get("direct", {}).items():
        if managed["peers"].get(name) == DIRECT_NOW:
            continue
        entry = peer_list({"outbound": [{"name": name, **direct}]})[name]
        run_hermes(cfg, ["config", "set", "--force", f"a2a_agents.{name}", json.dumps(entry)])
        managed["peers"][name] = DIRECT_NOW
        save_managed(state, managed)
        log(f"Beacon unreachable: {name} goes direct")


def digest(entry: dict) -> str:
    return hashlib.sha256(json.dumps(entry, sort_keys=True).encode()).hexdigest()


def load_managed(state: Path) -> dict:
    path = state / "managed.json"
    base = {"peers": {}, "inbound": [], "token_envs": []}
    return {**base, **json.loads(path.read_text())} if path.exists() else base


def save_managed(state: Path, managed: dict) -> None:
    (state / "managed.json").write_text(json.dumps(managed, indent=2, sort_keys=True))


class HermesFailed(subprocess.CalledProcessError):
    """A refused `hermes` command that says why: the log shows Hermes's own last
    line, not only the exit status (an agent stayed away for hours behind
    "returned non-zero exit status 1")."""

    def __str__(self) -> str:
        lines = [line.strip() for line in f"{self.stdout or ''}\n{self.stderr or ''}".splitlines()
                 if line.strip() and not line.startswith("Config ref")]
        return f"`hermes {' '.join(self.cmd[:3])}` failed (exit {self.returncode}): {lines[-1][:300] if lines else 'no output'}"


def run_hermes(cfg: dict, args: list, tolerate: str = "") -> None:
    """Run `hermes <args>`. `tolerate` is text in the output that means the
    thing is already as wanted (removing a key that is already gone)."""
    result = subprocess.run(cfg["hermes"] + args, capture_output=True, text=True)
    if result.returncode != 0 and not (tolerate and tolerate in (result.stdout + result.stderr)):
        raise HermesFailed(result.returncode, args, result.stdout, result.stderr)


def apply_peers(cfg: dict, state: Path, mesh: dict, managed: dict) -> None:
    """Make Beacon's peers in `a2a_agents` match the response, one entry at a
    time, so entries Beacon never wrote stay. The record is saved after each
    step: a run that stops halfway picks up where it left off."""
    peers = peer_list(mesh)
    for name, entry in peers.items():
        if managed["peers"].get(name) != digest(entry):
            run_hermes(cfg, ["config", "set", "--force", f"a2a_agents.{name}", json.dumps(entry)])
            managed["peers"][name] = digest(entry)
            save_managed(state, managed)
    for name in [n for n in managed["peers"] if n not in peers]:
        run_hermes(cfg, ["config", "unset", f"a2a_agents.{name}"], tolerate="not set")
        del managed["peers"][name]
        save_managed(state, managed)


def board_server(mesh: dict) -> dict | None:
    """The `mcp_servers` entry for the fleet board, or None when this agent
    has no board access. The token stays in .env; config.yaml holds a ref."""
    board = mesh.get("board")
    if not board:
        return None
    return {"url": board["url"], "headers": {"Authorization": "Bearer ${env:%s}" % BOARD_TOKEN_KEY}}


ENV_LINE_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")
CONFIG_OPEN_RE = re.compile(r"^\s*allow_all_users:\s*[\"']?(true|yes|1)[\"']?\s*(#.*)?$", re.I | re.M)


def open_chats(cfg: dict) -> list:
    """The settings that let anyone at all message this agent, by name: any
    `*_ALLOW_ALL_USERS` flag (Hermes's per-platform and gateway-wide
    switches, e.g. GATEWAY_ALLOW_ALL_USERS) in the profile's .env or in a
    Docker agent's container environment, where a compose file often sets
    it, and `allow_all_users` in config.yaml. Names only, never values.
    Beacon withholds the fleet board from such an agent (backend/mesh.py).
    Not seen: variables a systemd unit or launchd plist sets itself."""
    env_file = Path(cfg["env_file"])
    lines = env_file.read_text().splitlines() if env_file.exists() else []
    hermes = cfg["hermes"]
    if len(hermes) > 5 and hermes[1] == "exec" and hermes[5] == "hermes":  # docker exec -u <user> <container>
        try:
            lines += subprocess.run(hermes[:5] + ["env"], capture_output=True, text=True,
                                    timeout=30).stdout.splitlines()
        except (OSError, subprocess.TimeoutExpired) as exc:
            log(f"could not read the container's environment: {exc}")
    found = set()
    for line in lines:
        match = ENV_LINE_RE.match(line)
        if (match and match.group(1).endswith("_ALLOW_ALL_USERS")
                and match.group(2).strip().strip("\"'").lower() in ("true", "1", "yes")):
            found.add(match.group(1))
    config = env_file.parent / "config.yaml"
    if config.exists() and CONFIG_OPEN_RE.search(config.read_text()):
        found.add("allow_all_users")
    return sorted(found)


def parts_text(obj) -> str:
    parts = obj.get("parts") if isinstance(obj, dict) else None
    return "\n".join(p["text"] for p in parts or [] if isinstance(p, dict) and isinstance(p.get("text"), str))


def deliver_locally(url: str, token: str, text: str, context_id: str | None, push_url: str | None = None) -> dict:
    """One A2A SendMessage to the agent on this host. Returns the report for
    Beacon: ok + reply, or the error and whether retrying later is safe. Only
    "never got there" is transient; a refusal is definite failure. A timeout
    means the agent has it: with `push_url` it is still working and will send
    Beacon the answer itself ("working"), without one the outcome is unknown
    ("uncertain"). Neither is ever sent again."""
    message = {"role": "ROLE_USER", "parts": [{"text": text}], "messageId": uuid.uuid4().hex}
    if context_id:
        message["contextId"] = context_id
    params = {"message": message}
    if push_url:
        params["configuration"] = {"taskPushNotificationConfig": {"url": push_url}}
    body = json.dumps({"jsonrpc": "2.0", "id": uuid.uuid4().hex, "method": "SendMessage",
                       "params": params}).encode()
    request = urllib.request.Request(url, data=body, method="POST", headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json", "A2A-Version": "1.0"})
    try:
        with urllib.request.urlopen(request, timeout=LOCAL_REPLY_TIMEOUT) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        try:
            payload = json.load(exc)
        except Exception:
            payload = None
        if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
            return {"ok": False, "transient": False, "error": str(payload["error"].get("message"))}
        return {"ok": False, "transient": exc.code in (502, 503, 504), "error": f"HTTP {exc.code}"}
    except urllib.error.URLError as exc:  # no connection: it never got the message
        return {"ok": False, "transient": True, "error": str(exc.reason)}
    except (socket.timeout, OSError) as exc:  # waiting for the answer: it is working on it
        if push_url:
            return {"ok": False, "transient": False, "working": True,
                    "error": f"no answer within {LOCAL_REPLY_TIMEOUT} s; the agent sends it to Beacon when done"}
        return {"ok": False, "transient": False, "uncertain": True,
                "error": f"delivery uncertain: no answer: {exc}"}
    if not isinstance(payload, dict) or isinstance(payload.get("error"), dict):
        error = payload.get("error", {}).get("message") if isinstance(payload, dict) else "unreadable answer"
        return {"ok": False, "transient": False, "error": str(error)}
    result = payload.get("result") or {}
    answer = result.get("task") or result.get("message") or result
    status = answer.get("status") or {}
    reply = (parts_text(status.get("message")) or "\n".join(parts_text(a) for a in answer.get("artifacts") or [])
             or parts_text(answer))
    return {"ok": True, "reply": reply or f"(no text; task state {status.get('state')})"}


def post_report(cfg: dict, pull_token: str, message_id: int, report: dict) -> None:
    request = urllib.request.Request(
        f"{cfg['beacon']}/mesh/{cfg['agent']}/inbox/{message_id}", data=json.dumps(report).encode(), method="POST",
        headers={"Authorization": f"Bearer {pull_token}", "Content-Type": "application/json"})
    try:
        urllib.request.urlopen(request, timeout=20).close()
    except Exception as exc:
        # Unreported, the claim lapses on Beacon and the message is offered
        # again later — possibly a duplicate for the agent.
        log(f"could not report message {message_id} to Beacon: {exc}")


SKILL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
MAX_SKILL_BYTES = 64 * 1024


def install_skills(skills: list, skills_dir: Path) -> list:
    """Write Beacon's skills into the agent's skills folder; return the names
    changed. Skipped: a name that isn't a plain id (it becomes a path), a
    file over the size cap, and a checksum that doesn't match the content.
    Nothing is ever deleted, and a skill whose text already matches is not
    rewritten. A changed local copy is replaced: these are Beacon's skills,
    so keep local edits under another name."""
    changed = []
    for skill in skills:
        name, content = skill.get("name", ""), skill.get("content", "")
        if (not SKILL_NAME_RE.fullmatch(name) or not isinstance(content, str)
                or len(content.encode()) > MAX_SKILL_BYTES
                or hashlib.sha256(content.encode()).hexdigest() != skill.get("sha256")):
            log(f"skill {name!r} skipped: not a valid skill")
            continue
        target = skills_dir / name / "SKILL.md"
        if target.exists() and target.read_text() == content:
            continue
        existed = skills_dir.is_dir()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
        # When run as root on a host, match the folder's owner: a Docker
        # agent's files belong to the container user, not root.
        if os.geteuid() == 0 and existed:
            owner = skills_dir.stat()
            for path in (target.parent, target):
                os.chown(path, owner.st_uid, owner.st_gid)
        changed.append(name)
    return changed


PLUGIN_FILE_RE = re.compile(r"^[a-z_]+\.(py|yaml)$")


def match_owner(path: Path, like: Path) -> None:
    """When run as root, give a new file the owner of the folder it went into: a
    Docker agent's files belong to the container user, not root."""
    if os.geteuid() == 0:
        owner = like.stat()
        os.chown(path, owner.st_uid, owner.st_gid)


def install_chat(cfg: dict, state: Path, mesh: dict, managed: dict) -> bool:
    """Install, update or remove Beacon's chat plugin; True when the gateway must
    restart. A plugin folder of that name Beacon did not make is left alone."""
    home = Path(cfg["env_file"]).parent
    target = home / "plugins" / CHAT_PLUGIN
    offer = mesh.get("chat")
    if not offer:
        if not managed.get("chat"):
            return False
        run_hermes(cfg, ["plugins", "disable", CHAT_PLUGIN], tolerate="not")
        if managed["chat"].get("quiet"):
            run_hermes(cfg, ["config", "unset", "display.platforms.beacon.tool_progress"], tolerate="not set")
        shutil.rmtree(target, ignore_errors=True)
        del managed["chat"]
        save_managed(state, managed)
        log("chat plugin removed")
        return True
    if target.exists() and not managed.get("chat"):
        log(f"chat plugin not installed: {target} exists and is not Beacon's")
        return False
    files = []
    for item in offer.get("plugin") or []:
        name, content = item.get("name", ""), item.get("content", "")
        if (not PLUGIN_FILE_RE.fullmatch(name) or len(content.encode()) > MAX_SKILL_BYTES
                or hashlib.sha256(content.encode()).hexdigest() != item.get("sha256")):
            log(f"chat plugin not installed: {name!r} is not a valid file")
            return False  # all of it or nothing: half a plugin does not load
        files.append((name, content))
    if not files:
        return False
    # Recorded first, so that a run that stops halfway can still be undone.
    managed.setdefault("chat", {"enabled": False})
    save_managed(state, managed)
    for folder in (target.parent, target):
        if not folder.exists():
            folder.mkdir()
            match_owner(folder, folder.parent)
    changed = False
    for name, content in files:
        path = target / name
        if not path.exists() or path.read_text() != content:
            path.write_text(content)
            match_owner(path, target)
            changed = True
    if not managed["chat"]["enabled"]:
        run_hermes(cfg, ["plugins", "enable", CHAT_PLUGIN, "--no-allow-tool-override"])
        managed["chat"]["enabled"] = True
        save_managed(state, managed)
        changed = True
    if not managed["chat"].get("a2a"):
        # So that the agent can write to its owner first (the `owner` peer): Hermes
        # turns toolsets on per platform. `tools enable` keeps the others.
        try:
            run_hermes(cfg, ["tools", "enable", "--platform", "beacon", "a2a"])
            managed["chat"]["a2a"] = True
            save_managed(state, managed)
            changed = True
        except subprocess.CalledProcessError as exc:
            log(f"chat: could not turn the a2a tools on, so the agent cannot write first: {exc}")
    if not managed["chat"].get("quiet"):
        # Hermes's own tool lines look like messages. Off for this platform only: the plugin reports tool
        # calls itself, marked, so that the app can fold them.
        try:
            run_hermes(cfg, ["config", "set", "display.platforms.beacon.tool_progress", "off"])
            managed["chat"]["quiet"] = True
            save_managed(state, managed)
            changed = True
        except subprocess.CalledProcessError as exc:
            log(f"chat: could not turn Hermes's tool lines off: {exc}")
    if changed:
        log("chat plugin installed or updated")
    return changed


def read_env(path: Path, owned: set) -> tuple[list[str], dict[str, str]]:
    """(lines this script doesn't own, current values of the ones it does)."""
    kept, current = [], {}
    for line in path.read_text().splitlines() if path.exists() else []:
        key, sep, value = line.partition("=")
        if sep and key in owned:
            current[key] = value
        else:
            kept.append(line)
    return kept, current


def write_env(path: Path, kept: list[str], settings: dict[str, str]) -> None:
    if not path.exists():
        path.touch(mode=0o600)
    # Rewritten in place, so the file keeps its owner and mode.
    path.write_text("\n".join(kept + [f"{k}={v}" for k, v in settings.items()]) + "\n")


def restart(cfg: dict, state: Path) -> None:
    """Ask for a restart, and keep asking until one succeeds.

    Hermes 0.21 waits for running turns before restarting. 0.22 refuses
    while sessions are live (turns, cron jobs) and only offers --yes, which
    interrupts them. So a restart is recorded as pending and retried on
    every run until it goes through — on 0.22 that is the first idle moment,
    and no one's session is cut off.
    """
    # Settle an earlier attempt first, or its success would clear this request.
    settle_restart(state)
    (state / "restart.pending").touch()
    run_pending_restart(cfg, state)


def settle_restart(state: Path) -> None:
    """Read the exit code an earlier detached restart left behind."""
    result = state / "restart.result"
    if not result.exists():
        return
    code = result.read_text().strip()
    result.unlink()
    if code == "0":
        (state / "restart.pending").unlink(missing_ok=True)
        log("restart done")
    else:
        log(f"restart refused or failed (exit {code}); retrying on the next run")


def service_restart(cfg: dict, env: dict, proc: Path = Path("/proc")) -> list | None:
    """The command that restarts the gateway through the systemd user service running it, or None.

    Hermes 0.21 does not know that systemd supervises its gateway: `hermes gateway restart` then runs a
    new gateway inside this cron job, and the service fails over and over because that one holds the
    lock. Through the service the restart is the service's own (a graceful SIGUSR1 where the unit has a
    reload), on every Hermes version."""
    home = Path(cfg["env_file"]).parent
    try:
        pid = int(json.loads((home / "gateway.pid").read_text())["pid"])
        cgroup = (proc / str(pid) / "cgroup").read_text().strip().splitlines()[-1]
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        return None
    unit = cgroup.rsplit("/", 1)[-1]
    if "/user@" in cgroup and unit.endswith(".service") and unit.startswith("hermes"):
        return ["systemctl", "--user", "reload-or-restart", unit]
    # Not running in a service (a gateway left over from such a restart): say so, since nothing
    # restarts it if it dies. Which service should run it is for a person to settle.
    try:
        listed = subprocess.run(["systemctl", "--user", "list-unit-files", "--no-legend", "hermes-gateway*.service"],
                                capture_output=True, text=True, env=env, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    if listed.strip():
        log(f"warning: the gateway (pid {pid}) runs outside its systemd service; nothing restarts it if it stops")
    return None


def run_pending_restart(cfg: dict, state: Path) -> None:
    pending, result, started = state / "restart.pending", state / "restart.result", state / "restart.started"
    settle_restart(state)
    if not pending.exists():
        return
    if started.exists() and time.time() - started.stat().st_mtime < RESTART_STALE_SECONDS:
        return  # one is still running: a graceful drain can take a while
    # sync.json "restart" overrides the command. Docker agents need it: under
    # an s6-supervised image, `hermes gateway restart` stops the platforms but
    # the process never exits, leaving the agent half down. There the sync
    # runs on the host and restarts the container instead.
    env = dict(os.environ)
    runtime_dir = f"/run/user/{os.getuid()}"
    # `systemctl --user` (Linux) needs this; cron doesn't set it.
    if "XDG_RUNTIME_DIR" not in env and os.path.isdir(runtime_dir):
        env["XDG_RUNTIME_DIR"] = runtime_dir
    command = cfg.get("restart") or service_restart(cfg, env) or cfg["hermes"] + ["gateway", "restart"]
    started.touch()
    # Detached, since a graceful drain can take many minutes; the wrapper
    # leaves the exit code for the next run to read.
    # Clear "started" before publishing the result, so a reader that sees the
    # result never also sees the attempt as still running.
    script = (f"{shlex.join(command)}; code=$?; rm -f {shlex.quote(str(started))}; "
              f"echo $code > {shlex.quote(str(result))}")
    with open(state / "restart.log", "a") as out:
        subprocess.Popen(["sh", "-c", script], env=env, stdin=subprocess.DEVNULL,
                         stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
    log(f"restart requested: {' '.join(command)}")


def probe_agent(endpoint: str, token: str) -> tuple:
    """Does the agent on this host answer A2A? ("ok" | "agent" | "network", detail).
    Neither check costs a model turn. /health says its A2A server answers.
    GetTask for a task that doesn't exist, with Beacon's token, must come back
    "not found": that proves the gateway accepts today's tokens, which a
    gateway still running on old settings (a restart it never got) refuses.
    "network" is a failure no restart fixes: the name doesn't resolve, there is
    no route, or the call timed out to an address that isn't this machine's (a
    laptop whose VPN is down)."""
    try:
        with urllib.request.urlopen(endpoint.rstrip("/") + "/health", timeout=PROBE_TIMEOUT) as response:
            body = json.load(response)
    except Exception as exc:
        return probe_failure(endpoint, exc)
    if not (isinstance(body, dict) and body.get("status") == "ok"):
        return "agent", "/health gave an unexpected answer"
    rpc = json.dumps({"jsonrpc": "2.0", "id": "beacon-probe", "method": "GetTask",
                      "params": {"id": "beacon-probe-" + uuid.uuid4().hex}}).encode()
    request = urllib.request.Request(endpoint, data=rpc, method="POST", headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json", "A2A-Version": "1.0"})
    try:
        with urllib.request.urlopen(request, timeout=PROBE_TIMEOUT) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        try:
            payload = json.load(exc)
        except Exception:
            payload = None
        if exc.code == 401 or not isinstance(payload, dict):
            return "agent", f"A2A refused Beacon's token (HTTP {exc.code}): the gateway runs on old settings"
    except Exception as exc:
        return probe_failure(endpoint, exc)
    error = payload.get("error") if isinstance(payload, dict) else None
    if isinstance(error, dict) and error.get("code") in (-32050, -32052):
        return "agent", "A2A refused Beacon's token: the gateway runs on old settings"
    if isinstance(payload, dict) and ("error" in payload or "result" in payload):
        return "ok", ""
    return "agent", "A2A gave an unreadable answer"


def probe_failure(endpoint: str, exc: Exception) -> tuple:
    if isinstance(exc, urllib.error.HTTPError):
        return "agent", f"HTTP {exc.code}"
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    if isinstance(reason, ConnectionRefusedError):
        return "agent", "nothing listens on the A2A port"
    if isinstance(reason, socket.gaierror):
        return "network", f"cannot resolve the endpoint: {reason}"
    if isinstance(reason, (TimeoutError, socket.timeout)):
        if is_local_address(urllib.parse.urlsplit(endpoint).hostname or ""):
            return "agent", "the A2A server does not answer (timed out)"
        return "network", "timed out reaching an address that is not this machine's"
    if isinstance(reason, OSError) and reason.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EADDRNOTAVAIL):
        return "network", f"no route to the endpoint: {reason}"
    return "agent", str(reason)[:200]


def is_local_address(host: str) -> bool:
    """Whether `host` is an address of this machine (one it could listen on)."""
    try:
        family, _, _, _, address = socket.getaddrinfo(host, None)[0]
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            sock.bind((address[0], 0))
        return True
    except OSError:
        return False


def load_health(state: Path) -> dict:
    path = state / "health.json"
    base = {"fails": [], "heals": [], "state": "", "detail": ""}
    return {**base, **json.loads(path.read_text())} if path.exists() else base


def check_health(cfg: dict, state: Path, mesh: dict) -> None:
    """Probe the agent and, where the policy says `heal`, restart a gateway that
    failed twice in a row: gracefully, through the same retrying restart as a
    config change, at most HEALS_PER_HOUR an hour and HEALS_PER_DAY a day.
    After that it stops and says so ("gave-up"), and a person takes over. The
    result travels to Beacon with the next pull."""
    endpoint, token = mesh.get("endpoint"), (mesh.get("inbound") or {}).get("beacon")
    if not endpoint or not token or (state / "restart.pending").exists():
        return  # nothing to probe, or a restart is already on its way
    health, now = load_health(state), time.time()
    heal = bool((mesh.get("health") or {}).get("heal"))
    health["heals"] = [t for t in health["heals"] if now - t < 86400]
    verdict, detail = probe_agent(endpoint, token)
    if verdict == "ok":
        health.update(fails=[], state="ok", detail="")
    elif verdict == "network":
        health.update(fails=[], state="network", detail=detail)
    else:
        if health["fails"] and now - health["fails"][-1] > HEAL_WINDOW_SECONDS:
            health["fails"] = []
        health["fails"].append(now)
        recent = [t for t in health["heals"] if now - t < 3600]
        if len(health["fails"]) < 2:
            health.update(state="failing", detail=detail)
        elif not heal:
            health.update(state="failing", detail=detail + "; healing is off for this agent")
        elif len(health["heals"]) >= HEALS_PER_DAY:
            health.update(state="gave-up", detail=f"{detail}; {HEALS_PER_DAY} restarts today did not help")
        elif len(recent) >= HEALS_PER_HOUR:
            wait = int(3600 - (now - recent[-1])) // 60 + 1
            health.update(state="failing", detail=f"{detail}; next restart allowed in {wait} min")
        else:
            log(f"self-healing: {detail}; restarting the gateway")
            restart(cfg, state)
            health["heals"].append(now)
            health.update(fails=[], state="healing", detail=detail)
    previous = load_health(state)["state"]
    if health["state"] != previous:
        log(f"health: {health['state']}" + (f" ({health['detail']})" if health["detail"] else ""))
    (state / "health.json").write_text(json.dumps(health))


def health_headers(state: Path) -> dict:
    """The last probe's result, for Beacon. Header-safe: one line of ASCII."""
    health = load_health(state)
    if not health["state"]:
        return {}
    detail = " ".join(health["detail"].split()).encode("ascii", "replace").decode()[:400]
    return {"X-Beacon-Health": health["state"], "X-Beacon-Health-Detail": detail or "-"}


# --- inventory: what this host runs, reported to Beacon (backend/inventory.py) ---
# Beacon maps the service states; this only says what the service manager said.
# Whatever could not be read is None, never a guess.

SLOW_FACTS_SECONDS = 3600  # `hermes --version` and the plugin list start Hermes: not on every run
UNIT_RE = re.compile(r"[A-Za-z0-9_@][A-Za-z0-9_.@-]*")
VERSION_RE = re.compile(r"^Hermes Agent v(\S+).*?(?:\b([0-9a-f]{7,40}))?$")


def output_of(command: list, env: dict | None = None, timeout: int = 60) -> str | None:
    """stdout of a command that succeeded, else None."""
    try:
        done = subprocess.run(command, capture_output=True, text=True, env=env, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def version_facts(cfg: dict) -> dict:
    out = output_of(cfg["hermes"] + ["--version"])
    found = VERSION_RE.match((out or "").strip().split("\n")[0].strip())
    return {"hermes": found and found.group(1)[:64], "commit": found and found.group(2)}


def plugin_facts(cfg: dict) -> list | None:
    """The plugins someone installed. Bundled ones follow the Hermes version."""
    out = output_of(cfg["hermes"] + ["plugins", "list", "--user", "--json"])
    if out is None:
        return None
    try:
        return [{key: str(row.get(key) or "")[:200 if key == "source" else 100]
                 for key in ("name", "version", "status", "source")} for row in json.loads(out)][:200]
    except (ValueError, AttributeError, TypeError):
        return [] if "No plugins installed" in out else None


def service_facts(cfg: dict, offer: dict) -> dict:
    """How the agent runs and what its service manager says about it."""
    unknown = {"runtime": None, "active_state": None, "sub_state": None}
    command = cfg.get("restart") or []
    if command[1:2] == ["restart"]:  # `docker restart ... <container>` (the Docker install)
        out = output_of([command[0], "inspect", "--type", "container", "-f", "{{.State.Status}}", command[-1]])
        return {**unknown, "runtime": "docker", "active_state": (out or "").strip()[:32] or None}
    if sys.platform == "darwin":
        label = str(offer.get("launchd") or "")
        if not UNIT_RE.fullmatch(label):
            return unknown
        out = output_of(["launchctl", "print", f"gui/{os.getuid()}/{label}"])
        found = re.search(r"^\s?state = (.+)$", out or "", re.M)
        return {**unknown, "runtime": "launchd", "active_state": found.group(1).strip()[:32] if found else None}
    unit = str(offer.get("service") or "")
    if not UNIT_RE.fullmatch(unit):
        return unknown
    env = dict(os.environ)
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")  # cron does not set it
    out = output_of(["systemctl", "--user", "show", unit, "--no-page", "-p", "LoadState,ActiveState,SubState"], env)
    fields = dict(line.split("=", 1) for line in (out or "").splitlines() if "=" in line)
    if not fields.get("ActiveState"):
        return unknown
    active = "not-found" if fields.get("LoadState") == "not-found" else fields["ActiveState"]
    return {"runtime": "systemd", "active_state": active[:32], "sub_state": (fields.get("SubState") or "")[:32] or None}


def host_facts(home: Path, meminfo: Path = Path("/proc/meminfo")) -> dict:
    facts = {"disk_free_mb": None, "disk_total_mb": None, "mem_free_mb": None, "mem_total_mb": None}
    try:
        disk = shutil.disk_usage(home)
        facts.update(disk_free_mb=disk.free >> 20, disk_total_mb=disk.total >> 20)
    except OSError:
        pass
    try:
        memory = dict(line.split(":", 1) for line in meminfo.read_text().splitlines() if ":" in line)
        facts.update(mem_free_mb=int(memory["MemAvailable"].split()[0]) >> 10,
                     mem_total_mb=int(memory["MemTotal"].split()[0]) >> 10)
    except (OSError, KeyError, ValueError, IndexError):
        pass  # ponytail: Linux only; a Mac reports no memory until someone needs it there
    return facts


def stamp_of(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0


def backup_facts(state: Path) -> dict:
    """When the host's backup jobs last said they succeeded: each touches its stamp
    here, `backup.local` or `backup.offhost`. No stamp, no claim."""
    return {f"backup_{kind}_at": stamp_of(state / f"backup.{kind}") or None for kind in ("local", "offhost")}


def slow_facts(cfg: dict, state: Path, home: Path) -> dict:
    """Version and plugins, asked again after an hour, or at once when the
    config changed or the gateway started anew (as an update makes it)."""
    cache = state / "inventory.json"
    stamp = [stamp_of(home / "config.yaml"), stamp_of(home / "gateway.pid")]
    try:
        kept = json.loads(cache.read_text())
        if kept["stamp"] == stamp and time.time() - kept["at"] < SLOW_FACTS_SECONDS:
            return kept["facts"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    facts = {**version_facts(cfg), "plugins": plugin_facts(cfg)}
    if facts["hermes"] and facts["plugins"] is not None:  # a failed check is tried again next run
        cache.write_text(json.dumps({"stamp": stamp, "at": time.time(), "facts": facts}))
    return facts


def read_section(cfg: dict, key: str) -> tuple:
    """("found", value) as Hermes itself resolves it, ("missing", None), or ("unknown", None).
    `--raw` keeps secrets unmasked so they compare; the value is never logged or sent."""
    if not UNIT_RE.fullmatch(key) or "." in key:  # never an option, never a deeper path
        return "unknown", None
    try:
        done = subprocess.run(cfg["hermes"] + ["config", "get", "--json", "--raw", key],
                              capture_output=True, text=True, timeout=60)
        if done.returncode == 0:
            return "found", json.loads(done.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return "unknown", None
    return ("missing" if "Config key not set" in done.stdout + done.stderr else "unknown"), None


def compare(name: str, want, state: str, live, out: dict) -> None:
    """One verdict per declared leaf, named the way Beacon names it."""
    if isinstance(want, dict) and want:
        for key, child in want.items():
            if state != "found":
                compare(f"{name}.{key}", child, state, None, out)
            elif isinstance(live, dict) and key in live:
                compare(f"{name}.{key}", child, "found", live[key], out)
            else:
                compare(f"{name}.{key}", child, "missing", None, out)
    elif want is not None:  # None: no opinion
        if state == "found" and "${" in json.dumps(want):
            out[name] = "unknown"  # Hermes expands it: what is read is not what was written
        else:
            out[name] = ("match" if live == want else "differs") if state == "found" else state


def setting_facts(cfg: dict, state: Path, home: Path, wanted: dict | None) -> dict:
    """The declared settings against this host's own. Asked again after an hour, or at
    once when the list, the config or .env changed: each section starts Hermes."""
    if not wanted:
        return {}
    cache = state / "settings.json"
    stamp = [str(wanted.get("digest")), stamp_of(home / "config.yaml"), stamp_of(home / ".env")]
    try:
        kept = json.loads(cache.read_text())
        if kept["stamp"] == stamp and time.time() - kept["at"] < SLOW_FACTS_SECONDS:
            return kept["facts"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    verdicts = {}
    for section, want in (wanted.get("config") or {}).items():
        if want is not None:
            compare(section, want, *read_section(cfg, section), verdicts)
    try:
        lines = (home / ".env").read_text().splitlines() if (home / ".env").exists() else []
        names = {found.group(1) for found in map(ENV_LINE_RE.match, lines) if found}
        verdicts.update({f"env:{key}": "match" if key in names else "missing" for key in wanted.get("env_keys") or []})
    except (OSError, ValueError):
        verdicts.update({f"env:{key}": "unknown" for key in wanted.get("env_keys") or []})
    facts = {"settings": dict(list(verdicts.items())[:500]), "compared": str(wanted.get("digest"))[:64]}
    if "unknown" not in verdicts.values():  # a failed check is tried again next run
        cache.write_text(json.dumps({"stamp": stamp, "at": time.time(), "facts": facts}))
    return facts


def report_inventory(cfg: dict, state: Path, pull_token: str, offer: dict | None) -> None:
    """Send what this host runs. Never stops the sync: Beacon shows the age of the last report."""
    url = str((offer or {}).get("url") or "")
    if not url.startswith(cfg["beacon"].rstrip("/") + "/"):
        return  # not asked, or not on Beacon's own address
    home = Path(cfg["env_file"]).parent
    try:
        report = {**slow_facts(cfg, state, home), **service_facts(cfg, offer), **host_facts(home), **backup_facts(state),
                  **setting_facts(cfg, state, home, offer.get("desired"))}
        request = urllib.request.Request(url, data=json.dumps(report).encode(), method="POST",
                                         headers={"Authorization": f"Bearer {pull_token}",
                                                  "Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=20) as response:
            response.read(1024)
    except Exception as exc:
        log(f"inventory not reported: {exc}")


# ---- jobs: long work Beacon asks of this host (backend/jobs.py) ----
# Only the two kinds below exist, and a job brings nothing but an id, a kind and (for a restore) the name
# of a file this sync made itself: no path and no command comes from Beacon.
SNAPSHOT_FILE_RE = re.compile(r"^beacon-snapshot-[0-9]{1,12}\.zip$")
JOB_KINDS = ("snapshot", "restore")


def hermes_root(home: Path) -> Path:
    """Hermes's own root: a named profile's home sits under <root>/profiles. `hermes backup` and
    `hermes import` work on the root, so a snapshot holds every profile in it."""
    return home.parent.parent if home.parent.name == "profiles" else home


def snapshot_dir(home: Path) -> Path:
    # Under backups/, which Hermes leaves out of its own backups: a snapshot never holds the earlier ones.
    return hermes_root(home) / "backups" / "beacon-snapshots"


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        for chunk in iter(lambda: source.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def post_job(cfg: dict, pull_token: str, job_id: int, body: dict) -> bool:
    """True when Beacon took the report. If not, the job's files stay and the next run says it again."""
    request = urllib.request.Request(
        f"{cfg['beacon']}/mesh/{cfg['agent']}/jobs/{job_id}", data=json.dumps(body).encode(), method="POST",
        headers={"Authorization": f"Bearer {pull_token}", "Content-Type": "application/json"})
    try:
        urllib.request.urlopen(request, timeout=20).close()
        return True
    except Exception as exc:
        log(f"could not report job {job_id} to Beacon: {exc}")
        return False


def job_alive(pid_file: Path) -> bool:
    try:
        os.kill(int(pid_file.read_text().strip()), 0)
        return True
    except (OSError, ValueError):
        return False


def last_line(path: Path) -> str:
    try:
        lines = [line.strip() for line in path.read_text(errors="replace").splitlines() if line.strip()]
    except OSError:
        return ""
    return lines[-1][:300] if lines else ""


def prune_snapshots(snapdir: Path, keep: int, newest: str) -> list:
    """Remove the oldest snapshots this sync made, keeping `keep` (the new one counts). Returns the names."""
    found = sorted((f for f in snapdir.glob("beacon-snapshot-*.zip") if SNAPSHOT_FILE_RE.match(f.name)),
                   key=lambda f: (f.name != newest, -f.stat().st_mtime))
    removed = []
    for old in found[max(keep, 1):]:
        try:
            old.unlink()
            removed.append(old.name)
        except OSError as exc:
            log(f"could not remove old snapshot {old.name}: {exc}")
    return removed


def start_job(cfg: dict, state: Path, job: dict, snapdir: Path) -> str | None:
    """Start the job detached, so it outlives this run. Returns why it could not, or None."""
    work = state / "jobs"
    jid, args = job["id"], job.get("args") or {}
    if job["kind"] == "snapshot":
        snapdir.mkdir(parents=True, exist_ok=True)
        os.chmod(snapdir, 0o700)  # a snapshot holds the agent's secrets
        command = cfg["hermes"] + ["backup", "-o", str(snapdir / f"beacon-snapshot-{jid}.zip"), "-k", "0"]
    else:
        name = str(args.get("file") or "")
        target = snapdir / name
        if not SNAPSHOT_FILE_RE.match(name) or not target.is_file():
            return f"this host has no snapshot {name!r}"
        if file_sha256(target) != args.get("sha256"):
            return f"snapshot {name} is not what Beacon was told it holds (its hash differs): not restored"
        command = cfg["hermes"] + ["import", "--force", str(target)]
    exit_file = work / f"{jid}.exit"
    script = (f"umask 077; {shlex.join(command)}; code=$?; echo $code > {shlex.quote(str(exit_file))}.tmp && "
              f"mv {shlex.quote(str(exit_file))}.tmp {shlex.quote(str(exit_file))}")
    with open(work / f"{jid}.log", "w") as out:
        proc = subprocess.Popen(["sh", "-c", script], stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                start_new_session=True)
    (work / f"{jid}.pid").write_text(str(proc.pid))
    log(f"job {jid} ({job['kind']}) started: {' '.join(command[:4])}")
    return None


def finish_job(cfg: dict, state: Path, job: dict, snapdir: Path) -> dict:
    """The report for a job whose exit code is on disk."""
    work, jid = state / "jobs", job["id"]
    code = (work / f"{jid}.exit").read_text().strip()
    tail = last_line(work / f"{jid}.log")
    if job["kind"] == "snapshot":
        name = f"beacon-snapshot-{jid}.zip"
        target = snapdir / name
        if code != "0" or not target.is_file():
            target.unlink(missing_ok=True)  # an incomplete snapshot is not one to restore from
            return {"state": "failed", "error": f"hermes backup exited {code}: {tail}"}
        pruned = prune_snapshots(snapdir, int((job.get("args") or {}).get("keep") or 3), name)
        (state / "backup.local").touch()  # the host's own proof that a local backup exists
        with zipfile.ZipFile(target) as archive:
            files = len(archive.namelist())
        return {"state": "done", "result": {"file": name, "size": target.stat().st_size, "files": files,
                                            "sha256": file_sha256(target), "pruned": pruned}}
    if code == "0":
        return {"state": "done", "result": {"note": f"restored from {(job.get('args') or {}).get('file')}"}}
    return {"state": "failed", "error": f"hermes import exited {code}: {tail}"}


def run_jobs(cfg: dict, state: Path, pull_token: str, jobs: list | None) -> None:
    """Start what Beacon offers, and say how each running or ended job stands. Never stops the sync."""
    for job in jobs or []:
        try:
            if not isinstance(job.get("id"), int) or job.get("kind") not in JOB_KINDS:
                continue
            work = state / "jobs"
            work.mkdir(exist_ok=True)
            jid = job["id"]
            snapdir = snapshot_dir(Path(cfg["env_file"]).parent)
            pid_file, exit_file = work / f"{jid}.pid", work / f"{jid}.exit"
            if exit_file.exists():
                report = finish_job(cfg, state, job, snapdir)
            elif pid_file.exists():
                report = {"state": "running"} if job_alive(pid_file) else \
                    {"state": "failed", "error": "the job stopped without saying how it ended (the host restarted?)"}
            else:
                why = start_job(cfg, state, job, snapdir)
                report = {"state": "running"} if why is None else {"state": "failed", "error": why}
            if post_job(cfg, pull_token, jid, report) and report["state"] != "running":
                for suffix in ("pid", "exit", "log"):
                    (work / f"{jid}.{suffix}").unlink(missing_ok=True)
        except Exception as exc:  # a job problem must never cost the agent its sync
            log(f"job {job.get('id')}: {exc}")


def own_hash() -> str:
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def self_update(cfg: dict, state: Path, pull_token: str, offer: dict | None) -> None:
    """Replace this script with the copy Beacon offers, if it differs. Takes no
    part in the run in progress: the next cron run uses the new file."""
    if not offer or not offer.get("sha256") or offer["sha256"] == own_hash():
        return
    wanted, url = offer["sha256"], str(offer.get("url") or "")
    if not url.startswith(cfg["beacon"].rstrip("/") + "/"):
        log(f"sync update ignored: {url!r} is not on Beacon's own address")
        return
    failed = state / "update.failed"
    if failed.exists():
        tried, _, when = failed.read_text().partition(" ")
        if tried == wanted and time.time() - float(when or 0) < UPDATE_RETRY_SECONDS:
            return
    me = Path(__file__).resolve()
    new = me.with_name(me.name + ".new")
    try:
        request = urllib.request.Request(url, headers={"Authorization": f"Bearer {pull_token}"})
        with urllib.request.urlopen(request, timeout=30) as response:
            data = response.read(MAX_SYNC_BYTES + 1)
        if len(data) > MAX_SYNC_BYTES:
            raise ValueError("the new script is too large")
        if hashlib.sha256(data).hexdigest() != wanted:
            raise ValueError("what Beacon served is not what it announced")
        new.write_bytes(data)
        os.chmod(new, me.stat().st_mode & 0o7777)
        check = subprocess.run([sys.executable, str(new), "--check"], capture_output=True, text=True, timeout=30)
        if check.returncode != 0:
            raise ValueError("the new script does not start: " + (check.stderr.strip().splitlines() or ["?"])[-1])
        (me.with_name(me.name + ".prev")).write_bytes(me.read_bytes())
        os.replace(new, me)
        if failed.exists():
            failed.unlink()
        log(f"sync script updated to {wanted[:12]}; the next run uses it (the old one is {me.name}.prev)")
    except Exception as exc:
        log(f"sync update to {wanted[:12]} failed, keeping this script: {exc}")
        failed.write_text(f"{wanted} {time.time()}")
        if new.exists():
            new.unlink()


def sync(state: Path) -> int:
    cfg = json.loads((state / "sync.json").read_text())
    log_file = state / "sync.log"
    if log_file.exists() and log_file.stat().st_size > MAX_LOG_BYTES:
        log_file.write_text("")
    with open(state / "lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return 0  # a previous run is still going
        pull_token = (state / "token").read_text().strip()
        request = urllib.request.Request(f"{cfg['beacon']}/mesh/{cfg['agent']}",
                                         headers={"Authorization": f"Bearer {pull_token}",
                                                  "X-Beacon-Sync-Version": SYNC_VERSION,
                                                  # "none", not empty: a proxy may drop an empty header.
                                                  "X-Beacon-Open-Chat": ",".join(open_chats(cfg)) or "none",
                                                  # Whether an earlier run's gateway restart is still owed.
                                                  "X-Beacon-Restart": "pending" if (state / "restart.pending").exists() else "none",
                                                  "X-Beacon-Sync-Hash": own_hash(),
                                                  **health_headers(state)})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                mesh = json.load(response)
        except Exception as exc:
            log(f"Beacon unreachable, keeping the last applied config: {exc}")
            fall_back_to_direct(cfg, state)
            return 0

        # Beacon announces where it lives; follow it, so moving Beacon needs
        # no visit to each host. The old Beacon points here until all moved.
        if mesh.get("beacon") and mesh["beacon"] != cfg["beacon"]:
            log(f"Beacon moved: {cfg['beacon']} -> {mesh['beacon']}")
            cfg["beacon"] = mesh["beacon"]
            (state / "sync.json").write_text(json.dumps(cfg, indent=2))

        managed = load_managed(state)
        env_path = Path(cfg["env_file"])
        kept, current = read_env(env_path, owned_keys(mesh, managed))
        settings = env_settings(mesh, pull_token, managed, current)
        if settings != current:
            write_env(env_path, kept, settings)
            log(f"wrote {len(settings)} A2A settings to {env_path}")

        before = dict(managed["peers"])
        apply_peers(cfg, state, mesh, managed)
        if managed["peers"] != before:
            log(f"peer list: {', '.join(managed['peers']) or '(none)'}")
        managed["inbound"], managed["token_envs"] = list(mesh["inbound"]), new_token_envs(mesh)
        # The direct address of each peer that has one, for the next time Beacon cannot be reached.
        managed["direct"] = {p["name"][:-len("-direct")]: {"url": p["url"], "capabilities": p.get("capabilities", [])}
                             for p in mesh["outbound"] if p["name"].endswith("-direct")}
        save_managed(state, managed)

        # Hermes connects MCP servers when the gateway starts: a change to the
        # board server needs a restart, like an inbound change does.
        board = board_server(mesh)
        board_stamp = state / "board.json"
        previous = json.loads(board_stamp.read_text()) if board_stamp.exists() else None
        board_changed = board != previous
        if board_changed and (board or previous):
            entry = board or {**previous, "enabled": False}
            subprocess.run(cfg["hermes"] + ["config", "set", "--force", f"mcp_servers.{BOARD_SERVER}",
                                            json.dumps(entry)], check=True, capture_output=True)
            board_stamp.write_text(json.dumps(board))
            log(f"board MCP server {'set' if board else 'disabled'}")

        # Beacon's skills go beside the profile's .env, which sits in Hermes's home.
        for name in install_skills(mesh.get("skills") or [], Path(cfg["env_file"]).parent / "skills"):
            log(f"skill installed or updated: {name}")

        try:
            chat_changed = install_chat(cfg, state, mesh, managed)
        except (OSError, subprocess.CalledProcessError) as exc:  # chat must never stop the rest of the sync
            log(f"chat plugin: {exc}")
            chat_changed = False
        restarting = (any(settings.get(k) != current.get(k) for k in (*INBOUND_KEYS, *CHAT_KEYS))
                      or (board_changed and (board or previous)) or chat_changed)
        if restarting:
            restart(cfg, state)
        else:
            run_pending_restart(cfg, state)  # an earlier one may have been refused

        for item in mesh.get("inbox") or []:
            if restarting:  # the gateway is draining; hand it back for the next run
                report = {"ok": False, "transient": True, "error": "agent restarting"}
            else:
                report = deliver_locally(mesh["endpoint"], item["token"], item["text"], item.get("context_id"),
                                         item.get("push_url"))
            post_report(cfg, pull_token, item["id"], report)
            log(f"held message {item['id']}: " + ("delivered" if report["ok"] else
                ("handed back" if report["transient"] else "working, answer by push" if report.get("working")
                 else "uncertain" if report.get("uncertain") else "failed") + f" ({report['error']})"))

        if not restarting:
            check_health(cfg, state, mesh)
        report_inventory(cfg, state, pull_token, mesh.get("inventory"))
        run_jobs(cfg, state, pull_token, mesh.get("jobs"))
        self_update(cfg, state, pull_token, mesh.get("sync"))
    return 0


def adopt(state: Path) -> int:
    """Record what Beacon would write right now as Beacon's, changing nothing.
    For an install made before managed.json existed: its current A2A config is
    Beacon's, so the next sync may update and remove it."""
    cfg = json.loads((state / "sync.json").read_text())
    pull_token = (state / "token").read_text().strip()
    request = urllib.request.Request(f"{cfg['beacon']}/mesh/{cfg['agent']}",
                                     headers={"Authorization": f"Bearer {pull_token}"})
    with urllib.request.urlopen(request, timeout=20) as response:
        mesh = json.load(response)
    # Digests stay empty on purpose: adopt cannot see what the agent has, so
    # the next sync writes each peer once more. Harmless, and a peer the agent
    # was still missing is not skipped.
    managed = {"peers": {n: "" for n in peer_list(mesh)},
               "inbound": list(mesh["inbound"]), "token_envs": new_token_envs(mesh)}
    save_managed(state, managed)
    log(f"adopted as Beacon's: {len(managed['peers'])} peers, {len(managed['inbound'])} callers")
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--check"]:  # a new copy proves it starts, before it replaces this one
        print("ok")
        sys.exit(0)
    state_dir = Path(sys.argv[1])
    sys.exit(adopt(state_dir) if "--adopt" in sys.argv[2:] else sync(state_dir))
