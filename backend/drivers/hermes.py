import difflib
import json
import re
import shlex
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path

import yaml

from .. import ssh
from ..schemas import Agent, Host, SecretError

INSTALL_URL = "https://raw.githubusercontent.com/NousResearch/hermes-agent/a55c972e09177e4db3934915e329993858b247d6/scripts/install.sh"
INSTALL_SHA256 = "38547c22f4dd2224ba68a13bc3479309abb17e295b2a2ef79c2d1b8293bd822e"

PROFILE_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
OS_USER_RE = re.compile(r"^[a-z_][a-z0-9_-]*$")

# Hermes puts the `hermes` binary and per-profile command aliases in
# ~/.local/bin (installer writes this to .bashrc/.zshrc, but that file is
# never sourced by the non-interactive `bash -s` shell we pipe scripts into).
PATH_PREFIX = 'export PATH="$HOME/.local/bin:$HOME/.hermes/node/bin:$PATH"'

# A real ssh login gets XDG_RUNTIME_DIR from pam_systemd automatically, but
# `sudo -u <user>` does not register a logind session — `systemctl --user`
# then fails with "Failed to connect to bus" even though the unit and its
# manager are both there. Setting it explicitly is a correct no-op under a
# real login and the actual fix under sudo -u, so it's always included.
RUNTIME_ENV = 'export XDG_RUNTIME_DIR="/run/user/$(id -u)"'

# Header of every multi-line script piped to `bash -s`.
PREAMBLE = f"set -e\n{RUNTIME_ENV}\n{PATH_PREFIX}"

# First step of every action that manages the service with systemd. On a Mac
# (launchd) these would half-work: a config push, for one, saved the keys and
# then found "nothing running to restart".
NEEDS_SYSTEMD = ('command -v systemctl >/dev/null 2>&1 || '
                 '{ echo "[beacon] not supported here: this host has no systemd. Nothing was changed."; exit 64; }')


def named_profile(agent: Agent) -> str | None:
    """The agent's profile, or None for Hermes's default (unnamed) one."""
    return agent.profile if agent.profile and agent.profile != "default" else None


def service_name(agent: Agent) -> str:
    configured = agent.desired.get("service")
    if configured:
        return configured
    profile = named_profile(agent)
    return f"hermes-gateway-{profile}" if profile else "hermes-gateway"


def target_user(agent: Agent) -> str | None:
    return agent.desired.get("os_user") or None


def launchd_label(agent: Agent) -> str:
    """Hermes's own name for the service on macOS (its get_launchd_label)."""
    profile = named_profile(agent)
    return agent.desired.get("service") or (f"ai.hermes.gateway-{profile}" if profile else "ai.hermes.gateway")


def container_of(agent: Agent) -> str | None:
    return agent.desired.get("container") or None


def served_by(agent: Agent) -> str | None:
    """The agent whose gateway serves this one (reach.via): it has no service of its own."""
    return agent.reach.via if agent.reach else None


def _require_own_service(agent: Agent, action: str, docker: bool = False) -> None:
    """Refuse, before any SSH, an action that would hit something other than
    this agent. For a profile served by another gateway, installing or starting
    "its" service runs a second gateway beside the one that serves it. For an
    agent in Docker, Hermes's commands would run against the host's own
    install, if it has one. `docker`: the action handles containers itself."""
    if door := served_by(agent):
        raise ValueError(f"{action} is not supported for {agent.id}: {door}'s gateway serves it, and it has no "
                         "service of its own. Nothing was changed.")
    if container_of(agent) and not docker:
        raise ValueError(f"{action} is not supported for {agent.id}: it runs in Docker, where only Restart agent "
                         "is supported. Nothing was changed.")


def profile_home(agent: Agent) -> str:
    if container_of(agent):  # expanded inside the container (_in_container)
        profile = named_profile(agent)
        return "${HERMES_HOME:-/opt/data}" + (f"/profiles/{profile}" if profile else "")
    # $HOME, not ~ — tilde only expands unquoted, and reconcile() uses this
    # inside a quoted `[ -d "..." ]` test where a literal ~ silently never matches.
    profile = named_profile(agent)
    return f"$HOME/.hermes/profiles/{profile}" if profile else "$HOME/.hermes"


def _cmd_prefix(agent: Agent) -> str:
    profile = named_profile(agent)
    return f"hermes -p {shlex.quote(profile)}" if profile else "hermes"


def _validate_agent(agent: Agent) -> None:
    """Profile and os_user get interpolated into remote shell scripts, so
    every entry point (not just deploy) must reject anything outside a safe
    identifier charset before it reaches ssh.run/stream_script.
    """
    if named_profile(agent) and not PROFILE_RE.match(agent.profile):
        raise ValueError(f"profile {agent.profile!r} must match {PROFILE_RE.pattern}")
    os_user = agent.desired.get("os_user")
    if os_user and not OS_USER_RE.match(os_user):
        raise ValueError(f"desired.os_user {os_user!r} must match {OS_USER_RE.pattern}")
    container = agent.desired.get("container")
    if container and not CONTAINER_RE.fullmatch(container):
        raise ValueError(f"desired.container {container!r} must match {CONTAINER_RE.pattern}")


def _in_container(agent: Agent, command: str) -> str:
    """Run `command` with sh inside the agent's container, as its user."""
    user = str(agent.desired.get("container_user") or "hermes")
    if not CONTAINER_RE.fullmatch(user):
        raise ValueError(f"desired.container_user {user!r} must match {CONTAINER_RE.pattern}")
    return ('d=docker; docker version >/dev/null 2>&1 || d="sudo -n docker"; '
            f"$d exec -i -u {user} {container_of(agent)} sh -c {shlex.quote(command)}")


def _wrap_for_user(agent: Agent, host: Host, command: str) -> str:
    """Run `command` where the agent runs: inside its container if it has one
    (never on the host, whose own Hermes is another agent's), otherwise on the
    host as its user."""
    _validate_agent(agent)
    if container_of(agent):
        return f"bash -c {shlex.quote(_in_container(agent, command))}"
    return _as_host_user(agent, host, command)


def _as_host_user(agent: Agent, host: Host, command: str) -> str:
    """Run `command` on the host, as agent.desired.os_user when that differs
    from the SSH login user (the "new user" deploy mode installs Hermes under
    its own account). A login bash in that user's home, so $HOME and PATH are
    theirs. Not `sudo -i`: it escapes the command for another shell, which
    then drops its newlines and expands its variables, so a script of several
    lines ran as something else. `-n`: if sudo would ask for a password, fail
    at once instead of hanging on a prompt no one can answer over a piped
    session.
    """
    _validate_agent(agent)
    user = target_user(agent)
    if user and user != host.ssh.user:
        return f"sudo -n -u {shlex.quote(user)} -H bash -lc {shlex.quote('cd; ' + command)}"
    return command


def _parse_kv(stdout: str) -> dict[str, str]:
    pairs = (line.split("=", 1) for line in stdout.splitlines() if "=" in line)
    return {key.strip(): value.strip() for key, value in pairs}


# What each service manager says -> Beacon state. Anything unlisted is
# "unknown": a state Beacon does not know is not a stopped agent.
_STATES = {"active": "active", "reloading": "active", "failed": "failed", "inactive": "inactive",
           "activating": "starting", "deactivating": "stopping"}
_LAUNCHD_STATES = {"running": "active", "not running": "inactive"}
_CONTAINER_STATES = {"running": "active", "restarting": "crashlooping", "created": "inactive", "exited": "inactive",
                     "paused": "inactive", "removing": "stopping", "dead": "failed"}


def service_names(agent: Agent) -> dict:
    """What the host sync asks its service manager about (backend/mesh.py)."""
    return {"service": service_name(agent), "launchd": launchd_label(agent)}


def service_state(runtime: str | None, active_state: str | None, sub_state: str | None) -> str:
    """Beacon's state for what a host reported its service manager said."""
    if active_state == "not-found":
        return "not-installed"
    if runtime == "systemd" and active_state == "activating" and sub_state == "auto-restart":
        return "crashlooping"
    table = {"systemd": _STATES, "launchd": _LAUNCHD_STATES, "docker": _CONTAINER_STATES}.get(runtime or "", {})
    return table.get(active_state or "", "unknown")


def _pid(value: str | None) -> int | None:
    return int(value) if value and value.isdigit() and value != "0" else None


def _container_status(agent: Agent, host: Host) -> dict:
    """Docker's word on the container, asked as the SSH login user (the agent's
    own account has no business with Docker). It says nothing about the gateway
    inside: under s6 that can be half down in a running container."""
    name = container_of(agent)
    fields_wanted = "Status={{.State.Status}}{{println}}Pid={{.State.Pid}}{{println}}StartedAt={{.State.StartedAt}}"
    inspect = f"docker inspect --type container -f {shlex.quote(fields_wanted)} {shlex.quote(name)}"
    result = ssh.run(host, f"{inspect} || sudo -n {inspect}")
    if err := result.transport_error:
        return {"reachable": False, "runtime": "docker", "state": "unreachable", "detail": err}

    fields = _parse_kv(result.stdout)
    raw = fields.get("Status")
    if not raw:
        if re.search(r"no such (container|object)", result.stderr, re.IGNORECASE):
            return {"reachable": True, "runtime": "docker", "state": "not-installed",
                    "detail": f"no container {name!r} on host"}
        return {"reachable": True, "runtime": "docker", "state": "unknown",
                "detail": f"Docker gave no answer: {result.stderr.strip() or 'no output'}"}
    state = _CONTAINER_STATES.get(raw, "unknown")
    return {
        "reachable": True, "runtime": "docker", "state": state, "active_state": raw, "sub_state": None,
        "pid": _pid(fields.get("Pid")),
        "since": fields.get("StartedAt") if state == "active" else None,
        "detail": "this is the container; the gateway inside it was not checked",
    }


def _launchd_status(agent: Agent, fields: dict[str, str], stderr: str) -> dict:
    raw = fields.get("state")
    state = _LAUNCHD_STATES.get(raw or "", "unknown")
    result = {"reachable": True, "runtime": "launchd", "state": state, "active_state": raw, "sub_state": None,
              "pid": _pid(fields.get("pid")), "since": None}
    if raw is None:
        # Not "not-installed": Hermes runs the gateway as a plain process
        # where launchd cannot supervise it.
        result["detail"] = (f"launchd gave no state for {launchd_label(agent)!r}; the gateway may run outside it"
                            + (f" ({stderr.strip()})" if stderr.strip() else ""))
    return result


def status(agent: Agent, host: Host) -> dict:
    _validate_agent(agent)
    if door := served_by(agent):
        return {"runtime": "served", "state": "unknown",
                "detail": f"{door}'s gateway serves this agent; see {door} for its state"}
    if container_of(agent):
        return _container_status(agent, host)

    unit = shlex.quote(service_name(agent))
    # One leading blank: only the service's own lines, not those of its
    # endpoints, which are indented further.
    inner = (
        f'{RUNTIME_ENV}; {PATH_PREFIX}; if [ "$(uname -s)" = Darwin ]; then echo Runtime=launchd; '
        f'launchctl print "gui/$(id -u)/"{shlex.quote(launchd_label(agent))} | grep -E "^[[:space:]](state|pid) = "; '
        f"else systemctl --user show {unit} --no-page -p LoadState,ActiveState,SubState,MainPID,ActiveEnterTimestamp; fi"
    )
    result = ssh.run(host, _wrap_for_user(agent, host, inner))

    if err := result.transport_error:
        return {"reachable": False, "state": "unreachable", "detail": err}

    fields = _parse_kv(result.stdout)
    if fields.get("Runtime") == "launchd":
        return _launchd_status(agent, fields, result.stderr)

    if fields.get("LoadState") == "not-found":
        return {"reachable": True, "runtime": "systemd", "state": "not-installed",
                "detail": f"no unit {service_name(agent)!r} on host"}
    if not fields.get("ActiveState"):
        # No systemd, or no user manager to ask (lingering off, wrong user).
        return {"reachable": True, "state": "unknown",
                "detail": f"systemd gave no answer: {result.stderr.strip() or 'no output'}"}

    active_state = fields["ActiveState"]
    sub_state = fields.get("SubState")
    if active_state == "activating" and sub_state == "auto-restart":
        # Found on a real box: a unit whose profile dir had been deleted kept
        # retrying every 5s (restart counter in the thousands). Plain
        # "activating" would read as a normal first start, not a crash loop.
        state = "crashlooping"
    else:
        state = _STATES.get(active_state, "unknown")

    return {
        "reachable": True,
        "runtime": "systemd",
        "state": state,
        "active_state": active_state,
        "sub_state": sub_state,
        "pid": _pid(fields.get("MainPID")),
        "since": fields.get("ActiveEnterTimestamp") or None,
    }


def logs(agent: Agent, host: Host, lines: int = 200) -> str:
    _validate_agent(agent)
    configured_log_path = agent.desired.get("log_path")
    # Keep the generated $HOME default unquoted so the remote shell expands it;
    # quote only operator-supplied paths to prevent command injection.
    log_path = shlex.quote(configured_log_path) if configured_log_path else f"{profile_home(agent)}/logs/gateway.log"
    if container_of(agent) and not configured_log_path:
        # `docker logs` also answers for a stopped container, where exec cannot.
        inside = _in_container(agent, f"tail -n {int(lines)} {log_path}")
        command = f"{inside} || $d logs --tail {int(lines)} {container_of(agent)} 2>&1"
        return _log_text(ssh.run(host, f"bash -c {shlex.quote(command)}"))
    unit = shlex.quote(service_name(agent))
    # Fall back to the journal when the app-level log file doesn't exist yet —
    # a unit that has never started successfully (bad profile, missing venv)
    # writes nothing to gateway.log but still has a systemd exit trail.
    inner = (
        f"{RUNTIME_ENV}; "
        f"if [ -f {log_path} ]; then tail -n {int(lines)} {log_path}; "
        f"elif command -v journalctl >/dev/null 2>&1; then "
        f"journalctl --user -u {unit} -n {int(lines)} --no-pager --output=short-iso; "
        f'else echo "no log file, and this host has no journal" >&2; exit 1; fi'
    )
    # A configured log_path is a path on the host, for an agent in Docker too.
    return _log_text(ssh.run(host, _as_host_user(agent, host, inner)))


def _log_text(result: ssh.SSHResult) -> str:
    if err := result.transport_error:
        return f"[unreachable] {err}"
    return result.stdout if result.ok else f"[error] {result.stderr.strip()}"


def validate_deploy(agent: Agent) -> None:
    mode = agent.desired.get("install_mode", "simple")
    if mode not in ("simple", "add-profile", "new-user"):
        raise ValueError(f"desired.install_mode must be one of simple/add-profile/new-user, got {mode!r}")
    if mode == "add-profile" and not named_profile(agent):
        raise ValueError("install_mode 'add-profile' requires a non-default agent.profile")
    if mode == "new-user" and not agent.desired.get("os_user"):
        raise ValueError("install_mode 'new-user' requires desired.os_user")
    _validate_agent(agent)


def _bringup_script(agent: Agent) -> str:
    """Install Hermes if missing, create the profile if named, then install
    and start its gateway service. Safe to re-run: each step checks before
    acting, so this covers both a bare host (nothing installed yet) and an
    existing install that just needs another profile.
    """
    profile = named_profile(agent)
    profile_step = ""
    if profile:
        p = shlex.quote(profile)
        profile_step = f"""
if [ -d "$HOME/.hermes/profiles/{profile}" ]; then
  echo "[beacon] profile {profile} already exists"
else
  echo "[beacon] creating profile {profile}"
  hermes profile create {p}
fi
"""
    cmd_prefix = _cmd_prefix(agent)

    return f"""\
{PREAMBLE}
{NEEDS_SYSTEMD}

if command -v hermes >/dev/null 2>&1; then
  echo "[beacon] hermes already installed ($(hermes --version 2>&1 | head -1))"
else
  echo "[beacon] installing hermes"
  installer=$(mktemp)
  trap 'rm -f "$installer"' EXIT
  curl --fail --silent --show-error --location --retry 3 --output "$installer" {INSTALL_URL}
  printf '%s  %s\n' {INSTALL_SHA256} "$installer" | sha256sum --check --status
  bash "$installer" --skip-setup
  rm -f "$installer"
  trap - EXIT
  {PATH_PREFIX}
fi
{profile_step}
loginctl enable-linger "$(whoami)" 2>/dev/null || sudo -n loginctl enable-linger "$(whoami)" 2>/dev/null || echo "[beacon] warning: could not enable linger — service may stop when this SSH session ends"

echo "[beacon] installing gateway service"
{cmd_prefix} gateway install || echo "[beacon] gateway install returned non-zero (may already be installed)"

echo "[beacon] starting gateway"
{cmd_prefix} gateway start

echo "[beacon] done"
"""


def _new_user_script(agent: Agent) -> str:
    user = shlex.quote(agent.desired["os_user"])
    inner = _bringup_script(agent)
    return f"""\
set -e
{NEEDS_SYSTEMD}
if id -u {user} >/dev/null 2>&1; then
  echo "[beacon] user {agent.desired['os_user']} already exists"
else
  echo "[beacon] creating user {agent.desired['os_user']}"
  sudo -n useradd -m -s /bin/bash {user}
fi
sudo -n loginctl enable-linger {user} || echo "[beacon] warning: could not enable linger for {agent.desired['os_user']}"

sudo -n -u {user} -i bash -s <<'BEACON_INNER'
{inner}
BEACON_INNER
"""


def deploy(agent: Agent, host: Host) -> Iterator[str]:
    _require_own_service(agent, "Deploy")
    validate_deploy(agent)
    mode = agent.desired.get("install_mode", "simple")
    script = _new_user_script(agent) if mode == "new-user" else _bringup_script(agent)
    yield from ssh.stream_script(host, script, timeout=900)


def _decommission_script(agent: Agent, purge: bool) -> str:
    cmd_prefix = _cmd_prefix(agent)
    home = profile_home(agent)
    purge_step = ""
    if purge:
        purge_step = f"""
echo "[beacon] purging profile data at {home}"
rm -rf "{home}"
"""
    return f"""\
{PREAMBLE}

echo "[beacon] uninstalling gateway service"
{cmd_prefix} gateway uninstall 2>&1
{purge_step}
echo "[beacon] done"
"""


def decommission(agent: Agent, host: Host, purge: bool = False, remove_user: bool = False) -> Iterator[str]:
    """Stop and uninstall the gateway service. `purge` also deletes the
    profile's data (memory, sessions, skills) — refused for the default
    profile, since that directory is shared with every other profile on the
    same install, not this agent's alone. `remove_user` additionally deletes
    the OS account (only meaningful for a new-user-mode agent).
    """
    _require_own_service(agent, "Decommission")
    _validate_agent(agent)
    if remove_user and not target_user(agent):
        raise ValueError("remove_user requires desired.os_user")
    if purge and not named_profile(agent):
        raise ValueError("purge is only allowed for a named (non-default) profile, to avoid wiping a shared ~/.hermes")

    inner = _decommission_script(agent, purge)

    if remove_user:
        user = shlex.quote(agent.desired["os_user"])
        script = f"""\
set -e
{NEEDS_SYSTEMD}
sudo -n -u {user} -i bash -s <<'BEACON_INNER'
{inner}
BEACON_INNER

echo "[beacon] removing user {agent.desired['os_user']}"
sudo -n loginctl terminate-user {user} 2>/dev/null || true
sleep 1
sudo -n userdel -r {user} 2>&1
"""
    else:
        script = _wrap_for_user(agent, host, inner)

    yield from ssh.stream_script(host, script, timeout=120)


_MISSING = object()

# desired.config only declares the keys Beacon manages — a real config.yaml
# also carries fields the CLI/agent itself writes (_config_version,
# onboarding.seen, command_allowlist, ...). Diffing the whole live file
# against desired would report those as permanent "drift" for no reason, so
# comparison is scoped to exactly the paths present in desired.config.


def _flatten(prefix: str, value) -> Iterator[tuple[str, object]]:
    if isinstance(value, dict) and value:
        for k, v in value.items():
            yield from _flatten(f"{prefix}.{k}" if prefix else k, v)
    else:
        yield prefix, value


def _get_path(tree: dict, path: str):
    node = tree
    for seg in path.split("."):
        if not isinstance(node, dict) or seg not in node:
            return _MISSING
        node = node[seg]
    return node


# --- config-key schema guardrail -------------------------------------------
#
# `hermes config set` only hard-refuses the narrow wrong-prefix case
# (gateway.discord.foo where discord.foo is known); a plain typo like
# `model.primary` is WRITTEN with a post-write notice and exit code 0, so
# Beacon's fail-closed push would report success while the key does nothing.
# Beacon therefore validates desired.config paths itself, one notch stricter
# than the CLI, against a checked-in snapshot of hermes's DEFAULT_CONFIG
# (backend/drivers/hermes_config_schema.yaml — regenerate with
# scripts/dump_hermes_config_schema.py):
#
#   ok    — path follows the known schema (or a free-form section: an empty
#           dict in DEFAULT_CONFIG means user-chosen keys, e.g.
#           model.aliases.<role>)
#   warn  — unknown TOP-LEVEL key; legal in hermes (custom keys bridge to the
#           environment for skills) but worth seeing before a fleet-wide push
#   error — unknown subkey of a POPULATED known section: almost certainly a
#           typo, and `config set` would accept it silently. push_config
#           refuses; config_diff flags the finding.

SCHEMA_PATH = Path(__file__).with_name("hermes_config_schema.yaml")


@lru_cache(maxsize=1)
def _config_schema() -> dict:
    return yaml.safe_load(SCHEMA_PATH.read_text())


def validate_config_key(path: str, schema: dict | None = None) -> tuple[str, str | None]:
    """Validate one dotted desired.config path against the schema snapshot.

    Returns (level, detail): level is "ok" (detail None), "warn", or "error".
    Mirrors hermes_cli.config._validate_config_key's acceptance rules; the
    difference is that an unknown subkey of a populated section is an ERROR
    here, where the CLI would only print a notice.
    """
    schema = schema if schema is not None else _config_schema()
    tree, open_roots = schema["tree"], set(schema["open_roots"])
    extra_roots, containers = set(schema["extra_roots"]), set(schema["platform_containers"])

    segments = path.split(".")
    if not path or any(not seg for seg in segments):
        return "error", f"invalid config path {path!r} (empty segment)"

    top = segments[0]
    # Leading-underscore keys are intentionally non-schema (tooling), and
    # `platforms` containers take a user-chosen platform name as their child.
    if top.startswith("_") or top in containers:
        return "ok", None
    if top in open_roots or top in extra_roots:
        return "ok", None
    if top not in tree:
        suggestion = next(iter(difflib.get_close_matches(top, sorted(tree), n=1, cutoff=0.6)), None)
        detail = f"unknown top-level config key {top!r} — hermes allows custom top-level keys, but this isn't part of the known schema"
        if suggestion:
            detail += f" (did you mean {suggestion!r}?)"
        return "warn", detail

    node = tree[top]
    consumed = [top]
    for seg in segments[1:]:
        # null node = leaf or free-form (empty-dict) mapping: anything below
        # is accepted, same as the CLI. A `platforms` segment anywhere opens
        # the rest of the path.
        if not isinstance(node, dict) or seg in containers:
            return "ok", None
        if seg not in node:
            sibling = next(iter(difflib.get_close_matches(seg, sorted(node), n=1, cutoff=0.6)), None)
            detail = f"{path!r} is not a known config path — {'.'.join(consumed)} only has known subkeys"
            if sibling:
                detail += f" (did you mean {'.'.join(consumed + [sibling])!r}?)"
            return "error", detail
        consumed.append(seg)
        node = node[seg]
    return "ok", None


def validate_config(config: dict) -> list[dict]:
    """Validate every flattened path in a desired.config-shaped dict.
    Returns only the non-ok findings: [{path, level, detail}]."""
    findings = []
    for path, _value in _flatten("", config) if config else []:
        level, detail = validate_config_key(path)
        if level != "ok":
            findings.append({"path": path, "level": level, "detail": detail})
    return findings


def _read_live_config(agent: Agent, host: Host) -> tuple[dict, list[str]]:
    home = profile_home(agent)
    script = (
        # Unreadable is an error, not an empty config: that would read as drift.
        f'if [ -e "{home}/config.yaml" ]; then cat "{home}/config.yaml" || exit 1; fi\n'
        f'echo "__BEACON_ENV_KEYS__"\n'
        # key NAMES only — values are secrets and must never leave the host.
        f'grep -oE "^[A-Za-z_][A-Za-z0-9_]*=" "{home}/.env" 2>/dev/null | sed "s/=$//"\n'
    )
    result = ssh.run(host, _wrap_for_user(agent, host, script), timeout=15)
    if err := result.transport_error:
        raise RuntimeError(err)
    config_part, marker, env_part = result.stdout.partition("__BEACON_ENV_KEYS__\n")
    if not marker:  # the script did not get that far (a stopped container, no sudo, an unreadable file)
        raise RuntimeError(f"could not read the configuration: {result.stderr.strip() or 'no output'}")
    live_config = yaml.safe_load(config_part) or {}
    if not isinstance(live_config, dict):
        live_config = {}
    env_keys = [line.strip() for line in env_part.splitlines() if line.strip()]
    return live_config, env_keys


def config_diff(agent: Agent, host: Host) -> dict:
    """Compare desired.config (a declared subset of config.yaml) and
    desired.env_keys (expected .env key NAMES, never values) against what's
    actually on the host. Read-only.
    """
    _validate_agent(agent)
    desired_config = agent.desired.get("config") or {}
    desired_env_keys = agent.desired.get("env_keys") or []

    try:
        live_config, live_env_keys = _read_live_config(agent, host)
    except RuntimeError as e:
        return {"reachable": False, "detail": str(e), "config": [], "env": []}

    config_findings = []
    for path, desired_value in (_flatten("", desired_config) if desired_config else []):
        live_value = _get_path(live_config, path)
        if live_value is _MISSING:
            status = "missing-live"
        elif live_value == desired_value:
            status = "match"
        else:
            status = "drift"
        schema_level, schema_detail = validate_config_key(path)
        config_findings.append({
            "path": path, "status": status,
            "desired": desired_value, "live": None if live_value is _MISSING else live_value,
            "schema": schema_level,  # "ok" | "warn" (unknown top-level) | "error" (unknown subkey — push will refuse)
            **({"schema_detail": schema_detail} if schema_detail else {}),
        })

    env_findings = [
        {"key": k, "status": "present" if k in live_env_keys else "missing"}
        for k in desired_env_keys
    ]

    return {"reachable": True, "config": config_findings, "env": env_findings}


def _cli_value(value) -> str:
    if isinstance(value, (dict, list)):
        return json.dumps(value)  # JSON is valid YAML flow syntax — `config set` structured-value-detects it
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def push_config(agent: Agent, host: Host) -> Iterator[str]:
    """Push every key declared in desired.config via `hermes config set`,
    then restart the gateway if it's currently active so the change actually
    takes effect. None values are skipped — there's no clear unset semantics
    here, so "no opinion" just means don't touch that key.

    Schema guardrail: before anything reaches the host, every declared path
    is validated against the known-config snapshot. An unknown subkey of a
    populated section (`model.primary`, `delegation.max_childs`) is refused
    outright — `config set` would WRITE it with a mere notice and exit 0,
    leaving the agent silently misconfigured while a fail-closed push
    reported success. Unknown top-level keys pass with a streamed warning,
    matching the CLI's custom-key support.
    """
    _require_own_service(agent, "Config push")
    _validate_agent(agent)
    desired_config = agent.desired.get("config") or {}
    if not desired_config:
        raise ValueError("desired.config is empty — nothing to push")

    schema_findings = validate_config({p: v for p, v in _flatten("", desired_config) if v is not None})
    errors = [f for f in schema_findings if f["level"] == "error"]
    if errors:
        lines = [f"  {f['path']}: {f['detail']}" for f in errors]
        raise ValueError(
            "desired.config declares unknown config paths — refusing to push "
            "(fix the path, or move genuinely custom keys to the top level):\n" + "\n".join(lines)
        )

    cmd_prefix = _cmd_prefix(agent)
    unit = shlex.quote(service_name(agent))
    lines = [PREAMBLE, NEEDS_SYSTEMD, ""]
    for finding in schema_findings:  # warnings only — errors raised above
        # shlex.quote the whole message: detail text is built from operator
        # YAML keys and must not expand inside the remote shell.
        lines.append(f"echo {shlex.quote('[beacon] warning: ' + finding['detail'])}")
    for path, value in _flatten("", desired_config):
        if value is None:
            continue
        lines.append(f'echo "[beacon] set {path}"')
        lines.append(f"{cmd_prefix} config set {shlex.quote(path)} {shlex.quote(_cli_value(value))}")
    lines.append(
        f'if [ "$(systemctl --user is-active {unit} 2>/dev/null)" = "active" ]; then '
        f'echo "[beacon] restarting gateway to apply config"; {cmd_prefix} gateway restart; '
        f'else echo "[beacon] gateway not active — config saved but nothing running to restart"; fi'
    )
    lines.append('echo "[beacon] done"')

    script = _wrap_for_user(agent, host, "\n".join(lines))
    yield from ssh.stream_script(host, script, timeout=120)


# Fix ids reconcile() can propose and apply_fix() can run. Each maps to a
# short, fast, targeted command — never the full installer (that's deploy()'s
# job). {hermes} = profile-scoped CLI prefix, {unit} = quoted service name.
FIXES = {
    # install the gateway service and start it
    "install-and-start": "{hermes} gateway install && {hermes} gateway start",
    # clear the failed state and start the service
    "restart-failed": "systemctl --user reset-failed {unit}; {hermes} gateway start",
    # start the (installed but stopped) service
    "start": "{hermes} gateway start",
    # remove the systemd unit for a profile that no longer exists
    "uninstall-orphan": "{hermes} gateway uninstall",
    # enable linger so the service survives SSH logout
    "enable-linger": 'loginctl enable-linger "$(whoami)" 2>/dev/null || sudo -n loginctl enable-linger "$(whoami)"',
}


_FINDING_SEVERITY = {"active": "ok", "starting": "info", "inactive": "warn", "stopping": "warn", "unknown": "warn"}


def _status_finding(found: dict) -> list[dict]:
    """Reconcile where Beacon can look but has no fixes: what status() says, no more."""
    state, raw = found["state"], found.get("active_state")
    summary = f"{found.get('runtime', 'service')}: {raw or state}"
    if found.get("detail"):
        summary += f" ({found['detail']})"
    severity = "info" if found.get("runtime") == "served" else _FINDING_SEVERITY.get(state, "critical")
    return [{"id": "healthy" if state == "active" else state, "severity": severity, "summary": summary, "fix": None}]


def reconcile(agent: Agent, host: Host) -> list[dict]:
    """Read-only diagnosis of the drift/breakage patterns found in the wild:
    an orphaned unit (profile dir deleted, unit left behind), a unit stuck in
    `failed` after a one-off crash, a unit installed but never started, and
    linger left off (service dies when the SSH session that deployed it ends).
    Each finding names a `fix` id for apply_fix() — nothing here mutates state.
    """
    _validate_agent(agent)
    if served_by(agent) or container_of(agent):
        return _status_finding(status(agent, host))
    unit = shlex.quote(service_name(agent))
    home = profile_home(agent)
    target = target_user(agent) or host.ssh.user
    script = (
        f"{RUNTIME_ENV}; {PATH_PREFIX}\n"
        f'echo "OS=$(uname -s)"\n'
        f'echo "HERMES_PRESENT=$(command -v hermes >/dev/null 2>&1 && echo yes || echo no)"\n'
        f'echo "PROFILE_DIR=$([ -d "{home}" ] && echo yes || echo no)"\n'
        f"systemctl --user show {unit} --no-page -p LoadState,ActiveState,SubState,MainPID\n"
        f'echo "LINGER=$(loginctl show-user "$(whoami)" -p Linger --value 2>/dev/null || echo unknown)"\n'
    )
    result = ssh.run(host, _wrap_for_user(agent, host, script), timeout=20)

    if err := result.transport_error:
        return [{"id": "unreachable", "severity": "critical", "summary": err, "fix": None}]

    fields = _parse_kv(result.stdout)
    if fields.get("OS") == "Darwin":
        return _status_finding(status(agent, host))
    findings = []

    if fields.get("HERMES_PRESENT") == "no":
        return [{"id": "not-installed-on-host", "severity": "critical",
                  "summary": f"hermes isn't on PATH for {target} — nothing to reconcile, run Deploy first",
                  "fix": None}]

    profile_exists = fields.get("PROFILE_DIR") == "yes"
    unit_loaded = fields.get("LoadState") == "loaded"
    active_state = fields.get("ActiveState", "inactive")
    sub_state = fields.get("SubState", "dead")

    if not fields.get("LoadState") or not fields.get("ActiveState"):
        # No answer is not "no service": offering to install one could start a second gateway.
        findings.append({"id": "unknown", "severity": "warn",
                          "summary": f"systemd gave no answer: {result.stderr.strip() or 'no output'}", "fix": None})
    elif not profile_exists:
        if unit_loaded:
            findings.append({"id": "orphaned-unit", "severity": "critical",
                              "summary": f"{service_name(agent)!r} is installed but its profile dir ({home}) is gone",
                              "fix": "uninstall-orphan"})
        else:
            findings.append({"id": "not-deployed", "severity": "info",
                              "summary": "not deployed on this host yet — use Deploy, not Reconcile", "fix": None})
    elif not unit_loaded:
        findings.append({"id": "service-missing", "severity": "warn",
                          "summary": "profile exists but the gateway service isn't installed", "fix": "install-and-start"})
    elif active_state in ("active", "reloading"):
        findings.append({"id": "healthy", "severity": "ok", "summary": "active and running", "fix": None})
    elif active_state == "failed":
        findings.append({"id": "stuck-failed", "severity": "warn",
                          "summary": "failed and systemd gave up retrying — safe to reset and restart", "fix": "restart-failed"})
    elif active_state == "activating" and sub_state == "auto-restart":
        findings.append({"id": "crashlooping", "severity": "critical",
                          "summary": "crash-looping — check logs before restarting, this isn't a simple stopped/failed state",
                          "fix": None})
    elif active_state == "inactive":
        findings.append({"id": "not-started", "severity": "warn",
                          "summary": "installed but not running", "fix": "start"})
    else:
        findings.append({"id": "unexpected-state", "severity": "warn",
                          "summary": f"unexpected state active={active_state} sub={sub_state}", "fix": None})

    if fields.get("LINGER") != "yes":
        findings.append({"id": "linger-disabled", "severity": "warn",
                          "summary": f"linger not enabled for {target} — service stops when the SSH session ends",
                          "fix": "enable-linger"})

    return findings


def _fix_command(agent: Agent, fix: str) -> str:
    if fix not in FIXES:
        raise ValueError(f"unknown fix {fix!r}, must be one of {sorted(FIXES)}")
    return FIXES[fix].format(hermes=_cmd_prefix(agent), unit=shlex.quote(service_name(agent)))


def _run_command(agent: Agent, host: Host, command: str, timeout: int = 60, as_agent_user: bool = True) -> dict:
    inner = f"{RUNTIME_ENV}; {PATH_PREFIX}; {command}"
    result = ssh.run(host, _wrap_for_user(agent, host, inner) if as_agent_user else inner, timeout=timeout)

    if err := result.transport_error:
        return {"ok": False, "output": err}
    return {"ok": result.ok, "output": (result.stdout + result.stderr).strip()}


def apply_fix(agent: Agent, host: Host, fix: str) -> dict:
    """Run a fix that reconcile() offers at this moment. The caller may be
    acting on an old answer or none at all, and the wrong fix can start a
    second gateway beside a healthy one."""
    _validate_agent(agent)
    command = _fix_command(agent, fix)
    findings = reconcile(agent, host)
    if fix not in {finding["fix"] for finding in findings}:
        now = "; ".join(finding["summary"] for finding in findings)
        raise ValueError(f"Reconcile does not offer {fix!r} for {agent.id} now ({now}). Nothing was changed.")
    return _run_command(agent, host, command)


# What `hermes gateway restart` prints (exit 1) when sessions are live and it has
# no terminal to ask on — Hermes 1.0 and later. Matched to tell "refused, you may
# override" from a real failure; the output names the live work either way.
LIVE_SESSIONS_REFUSAL = "Refusing to restart the gateway"


def restart(agent: Agent, host: Host, interrupt: bool = False) -> dict:
    """Plain `gateway restart` — the everyday operate action, distinct from
    reconcile's problem-triggered fixes (works regardless of current state).
    Longer timeout than _run_command's default: a graceful restart drains
    the old process and waits for the new one to report runtime-ready,
    which took longer than 60s in practice.

    Over SSH there is no terminal, so Hermes refuses while sessions are live
    rather than cut them off. That refusal is the safe default: it comes back
    as `refused: true` with the live work named, so the page can show it and
    offer `interrupt=True` (`--yes`), which restarts anyway and drops those
    sessions. Only a deliberate second call passes it.
    """
    _require_own_service(agent, "Restart gateway")
    _validate_agent(agent)
    flag = " --yes" if interrupt else ""
    result = _run_command(agent, host, f"{_cmd_prefix(agent)} gateway restart{flag}", timeout=120)
    if not result["ok"] and LIVE_SESSIONS_REFUSAL in result["output"]:
        result["refused"] = True
    return result


def restart_agent(agent: Agent, host: Host) -> dict:
    """Whole-agent restart, for when `restart` (gateway only) isn't enough.

    Docker agents (desired.container) restart the container: under the
    s6-supervised official image `hermes gateway restart` stops the chat
    platforms but never exits, leaving the agent half down (see
    mesh_install_docker_script). Everything else gets a plain systemd
    restart of the gateway unit, which skips Hermes's graceful drain and
    works on a gateway that is wedged. `sudo -n` fallback because the SSH
    login user is often not in the docker group; it fails closed if sudo
    would prompt.
    """
    _require_own_service(agent, "Restart agent", docker=True)
    _validate_agent(agent)
    if container := container_of(agent):
        restart = f"docker restart -t 120 {shlex.quote(container)}"
        # Not as os_user: that account has no business owning the container.
        return _run_command(agent, host, f"{restart} || sudo -n {restart}", timeout=180, as_agent_user=False)
    return _run_command(agent, host, f"{NEEDS_SYSTEMD}; systemctl --user restart {shlex.quote(service_name(agent))}",
                        timeout=120)


PLUGIN_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")


def list_plugins(agent: Agent, host: Host) -> list[dict]:
    _validate_agent(agent)
    result = _run_command(agent, host, f"{_cmd_prefix(agent)} plugins list --json", timeout=30)
    if not result["ok"]:
        raise RuntimeError(result["output"])
    try:
        return json.loads(result["output"])
    except json.JSONDecodeError:
        if "No plugins installed" in result["output"]:
            return []
        raise RuntimeError(f"couldn't parse plugin list: {result['output']}")


def update_plugin(agent: Agent, host: Host, plugin: str) -> dict:
    """Note: `name` from list_plugins() is the manifest name, which isn't
    always what `plugins update` expects — it wants the installed directory
    name (e.g. list_plugins reports "deltachat", the update target is
    "deltachat-platform"). Found on a real box; there's no clean way to
    resolve one from the other short of guessing, so the caller needs the
    "source"/install-dir identifier, not the display name.
    """
    _require_own_service(agent, "Plugin update")
    _validate_agent(agent)
    if not PLUGIN_NAME_RE.match(plugin):
        raise ValueError(f"plugin name {plugin!r} must match {PLUGIN_NAME_RE.pattern}")
    result = _run_command(agent, host, f"{_cmd_prefix(agent)} plugins update {shlex.quote(plugin)}", timeout=90)
    # An update can introduce a new revision that Hermes's own security scan
    # flags — real box, real example: the scanner's traversal/exfiltration
    # heuristics fired on a plugin's own test fixtures (strings like
    # "../../../etc/passwd" as TEST DATA for path-traversal *prevention*
    # tests), and Hermes auto-disabled the plugin as a result — silently
    # taking down whatever platform it served until someone notices and
    # re-enables it. Surface that as a first-class flag, not something
    # buried in a wall of scan-report text.
    result["disabled_by_scan"] = "has been disabled" in result["output"]
    return result


def update_agent(agent: Agent, host: Host) -> Iterator[str]:
    """`hermes update` — the shared code checkout, not a per-profile thing
    (matches how a real box showed the same code-level bug across every
    profile sharing one install). Runs as whichever OS user this agent's
    install actually lives under, not scoped by -p profile.
    """
    _require_own_service(agent, "Update")
    _validate_agent(agent)
    script = f"""\
{PREAMBLE}
echo "[beacon] updating hermes"
hermes update --yes
echo "[beacon] done"
"""
    yield from ssh.stream_script(host, _wrap_for_user(agent, host, script), timeout=300)


MESH_SYNC = Path(__file__).with_name("hermes_mesh_sync.py")

# The sync's schedule, as the shell of an install script sees it ($py and
# $dir are set by then).
SYNC_LINE = r'*/5 * * * * \"$py\" \"$dir/sync.py\" \"$dir\" >> \"$dir/sync.log\" 2>&1'


def _schedule_lines(agent_id: str, who: str) -> list[str]:
    """The end of an install script: print the cron line, or with `--schedule`
    (the enrollment command passes it) put it in the crontab of whoever runs
    the script. A line for this sync already there is replaced, so running it
    again never doubles it. With no crontab command it prints the line, as
    without the flag. Either way the script says what it did."""
    return [
        f'line="{SYNC_LINE}"',
        'if [ "${1:-}" = "--schedule" ] && command -v crontab >/dev/null 2>&1; then',
        '  { crontab -l 2>/dev/null | grep -vF "$dir/sync.py" || true; printf "%s\\n" "$line"; } | crontab -',
        f'  echo "[beacon] mesh sync for {agent_id} installed, run once, and scheduled every 5 minutes ({who})"',
        "else",
        f'  echo "[beacon] mesh sync for {agent_id} installed and run once. To keep it in sync, schedule ({who}):"',
        '  echo "  $line"',
        "fi",
    ]


def mesh_install_script(agent: Agent, beacon_url: str, pull_token: str) -> str:
    """One-time host bootstrap for the A2A mesh pull (see backend/mesh.py).

    Drops `beacon-mesh/` next to the profile's config.yaml — the agent's
    pull token (0600), hermes_mesh_sync.py, and sync.json — and runs one
    sync. The token arrives in a heredoc, so it never reaches argv or `ps`.
    Absolute python3/hermes paths go into sync.json because a scheduler's
    PATH usually has neither. It deliberately does not schedule itself:
    adding the printed cron line (or a systemd timer / launchd agent that
    runs the same command) is the operator's step. Re-running replaces
    everything but the schedule.
    """
    _validate_agent(agent)
    profile_args = ["-p", named_profile(agent)] if named_profile(agent) else []
    sync_json = (
        "import json, os, sys\n"
        "state, hermes, config = sys.argv[1:4]\n"
        f"cfg = {{'beacon': {beacon_url!r}, 'agent': {agent.id!r}, 'hermes': [hermes, *{profile_args!r}],\n"
        "       'env_file': os.path.join(os.path.dirname(config), '.env')}\n"
        "json.dump(cfg, open(os.path.join(state, 'sync.json'), 'w'), indent=2)"
    )
    return "\n".join([
        f"# Beacon A2A mesh install for {agent.id}. Contains its pull token: pipe it, don't keep it.",
        PREAMBLE,
        'hermes_bin="$(command -v hermes)"',
        # Not the operator's activated venv: a scheduled sync must outlive it.
        'py="$(PATH="$(printf %s "$PATH" | tr : "\\n" | grep -vxF "${VIRTUAL_ENV:-/nonexistent}/bin" | paste -sd: -)" command -v python3 || command -v python3)"',
        f'config_path="$({_cmd_prefix(agent)} config path 2>/dev/null | tail -n 1)"',
        '[ -f "$config_path" ] || { echo "[beacon] no config.yaml found" >&2; exit 1; }',
        'dir="$(dirname "$config_path")/beacon-mesh"',
        'install -d -m 700 "$dir"',
        "(umask 077; cat > \"$dir/token\" <<'BEACON_TOKEN'",
        pull_token,
        "BEACON_TOKEN",
        ")",
        "cat > \"$dir/sync.py\" <<'BEACON_SYNC_PY'",
        MESH_SYNC.read_text().rstrip("\n"),
        "BEACON_SYNC_PY",
        "\"$py\" - \"$dir\" \"$hermes_bin\" \"$config_path\" <<'BEACON_SYNC_JSON'",
        sync_json,
        "BEACON_SYNC_JSON",
        # The outbound tools (a2a_call, ...) are off per platform by default; a
        # peer's task can't be passed on without them. Chat platforms are the
        # operator's call.
        f"{_cmd_prefix(agent)} tools enable a2a --platform a2a",
        '"$py" "$dir/sync.py" "$dir" | tee -a "$dir/sync.log"',
        *_schedule_lines(agent.id, "for this user"),
    ]) + "\n"


CONTAINER_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*$")


def mesh_install_docker_script(agent: Agent, beacon_url: str, pull_token: str, container: str,
                               container_user: str = "hermes") -> str:
    """Like mesh_install_script, for an agent in Docker — but runs on the
    *host*, as root (docker access), not inside the container.

    The sync lives on the host side of the data volume (found with `docker
    inspect`), drives Hermes through `docker exec`, and restarts the
    container rather than the gateway: under the s6-supervised official
    image, `hermes gateway restart` stops the chat platforms but never
    exits, leaving the agent half down. Schedule it with the host's own
    scheduler (cron, or DSM Task Scheduler on Synology), as root.
    """
    _validate_agent(agent)
    for value, what in ((container, "container"), (container_user, "container user")):
        if not CONTAINER_RE.fullmatch(value):
            raise ValueError(f"{what} {value!r} must match {CONTAINER_RE.pattern}")
    profile_args = ["-p", named_profile(agent)] if named_profile(agent) else []
    sync_json = (
        "import json, os, sys\n"
        "state, docker, data = sys.argv[1:4]\n"
        f"exec_ = [docker, 'exec', '-u', {container_user!r}, {container!r}]\n"
        f"cfg = {{'beacon': {beacon_url!r}, 'agent': {agent.id!r},\n"
        f"       'hermes': exec_ + ['hermes', *{profile_args!r}],\n"
        "       'env_file': os.path.join(data, '.env'),\n"
        f"       'restart': [docker, 'restart', '-t', '120', {container!r}]}}\n"
        "json.dump(cfg, open(os.path.join(state, 'sync.json'), 'w'), indent=2)"
    )
    exec_user = f'"$docker" exec -u {container_user} {container}'
    return "\n".join([
        f"# Beacon A2A mesh install for {agent.id} in container {container}. Run on the host as root.",
        "# Contains its pull token: pipe it, don't keep it.",
        "set -e",
        'docker="$(command -v docker || echo /usr/local/bin/docker)"',
        'py="$(command -v python3)"',
        f'home="$({exec_user} printenv HERMES_HOME || true)"',
        '[ -n "$home" ] || home=/opt/data',
        f'data="$("$docker" inspect -f "{{{{range .Mounts}}}}{{{{if eq .Destination \\"$home\\"}}}}{{{{.Source}}}}{{{{end}}}}{{{{end}}}}" {container})"',
        f'[ -d "$data" ] || {{ echo "[beacon] no host path for $home in {container}" >&2; exit 1; }}',
        'dir="$data/beacon-mesh"',
        'install -d -m 700 "$dir"',
        "(umask 077; cat > \"$dir/token\" <<'BEACON_TOKEN'",
        pull_token,
        "BEACON_TOKEN",
        ")",
        "cat > \"$dir/sync.py\" <<'BEACON_SYNC_PY'",
        MESH_SYNC.read_text().rstrip("\n"),
        "BEACON_SYNC_PY",
        "\"$py\" - \"$dir\" \"$docker\" \"$data\" <<'BEACON_SYNC_JSON'",
        sync_json,
        "BEACON_SYNC_JSON",
        # The sync rewrites .env in place from the host; it must already exist,
        # owned by the container user, or Hermes can't read it.
        f"{exec_user} sh -c 'touch \"$HERMES_HOME/.env\"'",
        f"{exec_user} hermes{' ' + ' '.join(profile_args) if profile_args else ''} tools enable a2a --platform a2a",
        '"$py" "$dir/sync.py" "$dir" | tee -a "$dir/sync.log"',
        *_schedule_lines(agent.id, "as root on this host"),
    ]) + "\n"


# --- secret files (backend/secret_pipe.py) -----------------------------------

SECRET_EXITS = {3: "something other than a file is at that name", 4: "no such secret",
                5: "the secret is too large"}


def _secret_shell(agent: Agent, host: Host, box: str, script: str, stdin: str | None = None) -> list[str]:
    """Run `script` inside the agent's beacon-secrets/<box>, as the agent's user (in its
    container, if it has one), and return what it marked with `BEACON:`. Neither the command
    nor any error carries a value: values travel only on stdin and marked stdout.

    Not _wrap_for_user: what its login shell's profile prints would mix with the answer.
    """
    _validate_agent(agent)
    container = container_of(agent)
    root = f"{profile_home(agent)}/beacon-secrets"
    inner = (f'set -e; umask 077; mkdir -p "{root}/inbox" "{root}/outbox"; '
             f'chmod 700 "{root}" "{root}/inbox" "{root}/outbox"; cd "{root}/{box}"; {script}')
    if container:
        inner = _in_container(agent, inner)
    command = f"bash -c {shlex.quote(inner)}"
    if not container and (os_user := target_user(agent)) and os_user != host.ssh.user:
        command = f"sudo -n -u {shlex.quote(os_user)} -H {command}"
    result = ssh.run(host, command, timeout=30, input=stdin)
    if err := result.transport_error:
        raise SecretError(err)
    if not result.ok:
        raise SecretError(SECRET_EXITS.get(result.returncode) or result.stderr.strip() or "the host command failed")
    return [line.removeprefix("BEACON:") for line in result.stdout.splitlines() if line.startswith("BEACON:")]


# `name` is checked by secret_pipe before it gets here.
def secret_put(agent: Agent, host: Host, name: str, encoded: str) -> str:
    """Write the base64 value to inbox/<name>, mode 0600, whole or not at all; returns the path."""
    quoted = shlex.quote(name)
    marked = _secret_shell(agent, host, "inbox", (
        f"if [ -L {quoted} ] || [ -d {quoted} ]; then exit 3; fi; t=$(mktemp .tmp.XXXXXX); "
        f'base64 -d > "$t" || {{ rm -f "$t"; exit 1; }}; mv -f "$t" {quoted}; echo "BEACON:$(pwd)"/{quoted}'), encoded)
    if not marked:
        raise SecretError("the host did not confirm the write")
    return marked[0]


def secret_get(agent: Agent, host: Host, name: str, max_bytes: int) -> str:
    """outbox/<name> as base64. Leaves the file: secret_remove it once it has arrived."""
    quoted = shlex.quote(name)
    marked = _secret_shell(agent, host, "outbox", (
        f"if [ -L {quoted} ] || [ ! -f {quoted} ]; then exit 4; fi; "
        f"if [ $(wc -c < {quoted}) -gt {max_bytes} ]; then exit 5; fi; "
        f"printf BEACON:; base64 < {quoted} | tr -d '\\n'; echo"))
    if not marked:
        raise SecretError("the host did not return the secret")
    return marked[0]


def secret_remove(agent: Agent, host: Host, name: str) -> None:
    _secret_shell(agent, host, "outbox", f"rm -f -- {shlex.quote(name)}")


def secret_names(agent: Agent, host: Host) -> list[str]:
    """What waits in the outbox."""
    return _secret_shell(agent, host, "outbox",
                         'for f in *; do if [ -f "$f" ] && [ ! -L "$f" ]; then echo "BEACON:$f"; fi; done')
