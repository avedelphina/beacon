"""Where an agent runs decides how Beacon reads it, and what it refuses to do.

Most of these run the command Beacon built, with bash and stand-in binaries,
instead of comparing strings: the mistakes here are a command that reaches the
host instead of the container, and an answer made up when none came back.
"""

import os
import subprocess

import pytest

from backend.drivers import hermes
from backend.schemas import AgentReach
from backend.ssh import SSHResult
from tests.conftest import make_agent, make_host

# `launchctl print` of a running gateway, cut down. The endpoint's own "state"
# is indented further and must not be read as the service's.
LAUNCHCTL = """gui/501/ai.hermes.gateway-demo = {
\tactive count = 1
\tstate = running
\tpid = 41694
\tlast exit code = 75: EX_TEMPFAIL
\tendpoints = {
\t\tstate = not running
\t\tpid = 1
\t}
}"""


@pytest.fixture
def on_host(tmp_path, monkeypatch):
    """`ssh` runs the command here. `on_host.add(name, script)` puts a program on
    the host; the real docker, sudo, systemctl, ... are out of reach."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in ("bash", "sh", "cat", "grep", "sed", "tail", "id", "uname", "whoami"):
        (bin_dir / tool).symlink_to(next(f"{d}/{tool}" for d in ("/bin", "/usr/bin") if os.path.exists(f"{d}/{tool}")))

    class Host:
        SSHResult = SSHResult
        calls: list[str] = []
        home = tmp_path / "home"

        @staticmethod
        def add(name: str, script: str) -> None:
            path = bin_dir / name
            path.unlink(missing_ok=True)
            path.write_text("#!/bin/sh\n" + script + "\n")
            path.chmod(0o755)

        def run(self, host, command, timeout=10, input=None):
            self.calls.append(command)
            done = subprocess.run(["bash", "-c", command], text=True, capture_output=True, stdin=subprocess.DEVNULL,
                                  env={"PATH": str(bin_dir), "HOME": str(self.home)})
            return SSHResult(ok=done.returncode == 0, stdout=done.stdout, stderr=done.stderr, returncode=done.returncode)

        def stream_script(self, host, script, timeout=900):
            result = self.run(host, script)
            yield from (result.stdout + result.stderr).splitlines()
            yield f"__BEACON_EXIT__{result.returncode}"

    fake = Host()
    fake.calls = []
    fake.home.mkdir()
    fake.add("uname", "echo Linux")
    monkeypatch.setattr(hermes, "ssh", fake)
    return fake


def docker_agent(**desired):
    return make_agent(desired={"container": "box", **desired})


def served_agent(**kw):
    return make_agent(id="bravo", reach=AgentReach(endpoint="http://100.64.0.1:9900/bravo", via="alpha"), **kw)


# --- macOS ---------------------------------------------------------------------

def a_mac(on_host, launchctl=f"cat <<'END'\n{LAUNCHCTL}\nEND"):
    on_host.add("uname", "echo Darwin")
    on_host.add("launchctl", launchctl)
    on_host.add("hermes", "echo hermes \"$@\" >> \"$HOME/hermes.log\"")


def test_a_mac_is_read_from_launchd(on_host):
    a_mac(on_host, f"echo \"$@\" > \"$HOME/asked\"\ncat <<'END'\n{LAUNCHCTL}\nEND")
    found = hermes.status(make_agent(profile="demo"), make_host())
    assert (found["runtime"], found["state"], found["pid"]) == ("launchd", "active", 41694)
    assert (on_host.home / "asked").read_text().strip().endswith("/ai.hermes.gateway-demo")


@pytest.mark.parametrize("launchctl,state", [
    ("printf '\\tstate = not running\\n'", "inactive"),
    ("printf '\\tstate = something new\\n'", "unknown"),
    ("echo 'Could not find service' >&2; exit 113", "unknown"),
])
def test_a_mac_state_is_never_made_up(on_host, launchctl, state):
    a_mac(on_host, launchctl)
    assert hermes.status(make_agent(), make_host())["state"] == state


@pytest.mark.parametrize("fix", sorted(hermes.FIXES))
def test_reconcile_offers_and_runs_no_fix_on_a_mac(on_host, fix):
    a_mac(on_host, "echo 'Could not find service' >&2; exit 113")
    assert [f["fix"] for f in hermes.reconcile(make_agent(), make_host())] == [None]
    with pytest.raises(ValueError, match="Nothing was changed"):
        hermes.apply_fix(make_agent(), make_host(), fix)
    assert not (on_host.home / "hermes.log").exists()


@pytest.mark.parametrize("action", [
    lambda: hermes.deploy(make_agent(), make_host()),
    lambda: hermes.deploy(make_agent(desired={"install_mode": "new-user", "os_user": "svc"}), make_host()),
    lambda: hermes.push_config(make_agent(desired={"config": {"agent": {"max_turns": 1}}}), make_host()),
    lambda: hermes.decommission(make_agent(desired={"os_user": "svc"}), make_host(), remove_user=True),
])
def test_actions_that_need_systemd_change_nothing_without_it(on_host, action):
    a_mac(on_host)
    on_host.add("sudo", "echo sudo \"$@\" >> \"$HOME/hermes.log\"")
    lines = list(action())
    assert "Nothing was changed" in "\n".join(lines)
    assert lines[-1] == "__BEACON_EXIT__64"
    assert not (on_host.home / "hermes.log").exists()


def test_restart_agent_says_when_there_is_no_systemd(on_host):
    a_mac(on_host)
    result = hermes.restart_agent(make_agent(), make_host())
    assert result["ok"] is False and "no systemd" in result["output"]


def test_hermes_restarts_its_own_gateway_on_a_mac(on_host):
    a_mac(on_host)
    assert hermes.restart(make_agent(profile="demo"), make_host())["ok"]
    assert (on_host.home / "hermes.log").read_text() == "hermes -p demo gateway restart\n"


# --- systemd that does not answer ----------------------------------------------

def test_a_silent_systemd_is_unknown_and_gets_no_fix(on_host):
    on_host.add("hermes", "true")
    on_host.add("systemctl", "echo 'Failed to connect to bus' >&2; exit 1")
    on_host.add("loginctl", "echo yes")
    (on_host.home / ".hermes").mkdir()
    found = hermes.status(make_agent(), make_host())
    assert found["state"] == "unknown" and "Failed to connect to bus" in found["detail"]
    assert [(f["id"], f["fix"]) for f in hermes.reconcile(make_agent(), make_host())] == [("unknown", None)]
    with pytest.raises(ValueError, match="does not offer"):
        hermes.apply_fix(make_agent(), make_host(), "install-and-start")


def test_a_script_reaches_another_user_as_written(on_host):
    """`sudo -i` joined the lines of a script, so agents with an os_user were
    read by something other than the script Beacon built."""
    on_host.add("sudo", '[ "$1 $2 $3 $4" = "-n -u svc -H" ] || exit 9\nshift 4\nexec "$@"')
    (on_host.home / ".hermes").mkdir()
    (on_host.home / ".hermes" / "config.yaml").write_text("agent: {max_turns: 5}\n")
    (on_host.home / ".hermes" / ".env").write_text("TOKEN=secret\n")
    agent = make_agent(desired={"os_user": "svc", "config": {"agent": {"max_turns": 5}}, "env_keys": ["TOKEN"]})
    diff = hermes.config_diff(agent, make_host())
    assert [c["status"] for c in diff["config"]] == ["match"]
    assert diff["env"] == [{"key": "TOKEN", "status": "present"}]


def test_an_unlisted_systemd_state_is_unknown(fake_ssh):
    fake_ssh.result = SSHResult(ok=True, stdout="LoadState=loaded\nActiveState=maintenance\nSubState=x\nMainPID=0",
                                stderr="", returncode=0)
    assert hermes.status(make_agent(), make_host())["state"] == "unknown"


# --- Docker --------------------------------------------------------------------

# Runs what `docker exec -i -u hermes box ...` would run, with the container's HERMES_HOME.
DOCKER = """case "$1" in
  version) exit 0 ;;
  exec) [ -z "$STOPPED" ] || exit 1; shift 5; HERMES_HOME="$HOME/data" exec "$@" ;;
  logs) echo "container output" ;;
  inspect) printf 'Status=%s\\nPid=77\\nStartedAt=2026-12-01T08:00:00Z\\n' running ;;
esac"""


@pytest.mark.parametrize("raw,state", [
    ("running", "active"), ("restarting", "crashlooping"), ("exited", "inactive"), ("dead", "failed"), ("new", "unknown"),
])
def test_a_container_is_read_from_docker(on_host, raw, state):
    on_host.add("docker", DOCKER.replace(" running ;;", f" {raw} ;;"))
    found = hermes.status(docker_agent(), make_host())
    assert (found["runtime"], found["state"], found["active_state"]) == ("docker", state, raw)
    assert "gateway inside it was not checked" in found["detail"]


@pytest.mark.parametrize("error,state", [
    ("Error response from daemon: No such container: box", "not-installed"),
    ("Error: No such object: box", "not-installed"),
    ("permission denied while trying to connect to the Docker daemon socket", "unknown"),
    ("dial unix /var/run/docker.sock: connect: no such file or directory", "unknown"),
])
def test_only_docker_itself_can_say_a_container_is_missing(on_host, error, state):
    on_host.add("docker", f"echo '{error}' >&2; exit 1")
    assert hermes.status(docker_agent(), make_host())["state"] == state


def test_a_container_agent_is_read_inside_its_container(on_host):
    data = on_host.home / "data"
    (data / "logs").mkdir(parents=True)
    (data / "config.yaml").write_text("agent: {max_turns: 5}\n")
    (data / ".env").write_text("INSIDE=secret\n")
    (data / "logs" / "gateway.log").write_text("from inside\n")
    # The host's own Hermes: another agent's, and never this one's answer.
    (on_host.home / ".hermes").mkdir()
    (on_host.home / ".hermes" / "config.yaml").write_text("agent: {max_turns: 99}\n")
    on_host.add("docker", DOCKER)
    agent = docker_agent(config={"agent": {"max_turns": 5}}, env_keys=["INSIDE"])

    diff = hermes.config_diff(agent, make_host())
    assert [c["status"] for c in diff["config"]] == ["match"]
    assert diff["env"] == [{"key": "INSIDE", "status": "present"}]
    assert hermes.logs(agent, make_host()) == "from inside\n"


def test_a_stopped_container_is_not_drift_and_still_has_logs(on_host):
    on_host.add("docker", "STOPPED=1\n" + DOCKER)
    agent = docker_agent(config={"agent": {"max_turns": 5}})
    diff = hermes.config_diff(agent, make_host())
    assert diff["reachable"] is False and diff["config"] == []
    assert hermes.logs(agent, make_host()) == "container output\n"


def test_a_configured_log_path_stays_a_path_on_the_host(on_host):
    log = on_host.home / "host.log"
    log.write_text("from the host\n")
    assert hermes.logs(docker_agent(log_path=str(log)), make_host()) == "from the host\n"


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read every file")
def test_an_unreadable_config_is_not_drift(on_host):
    (on_host.home / ".hermes").mkdir()
    config = on_host.home / ".hermes" / "config.yaml"
    config.write_text("agent: {max_turns: 5}\n")
    config.chmod(0)
    diff = hermes.config_diff(make_agent(desired={"config": {"agent": {"max_turns": 5}}}), make_host())
    assert diff["reachable"] is False and "could not read the configuration" in diff["detail"]


# --- refusals ------------------------------------------------------------------

ACTIONS = {
    "deploy": lambda a: list(hermes.deploy(a, make_host())),
    "push_config": lambda a: list(hermes.push_config(a, make_host())),
    "decommission": lambda a: list(hermes.decommission(a, make_host())),
    "purge": lambda a: list(hermes.decommission(a, make_host(), purge=True)),
    "update": lambda a: list(hermes.update_agent(a, make_host())),
    "update_plugin": lambda a: hermes.update_plugin(a, make_host(), "demo"),
    "restart": lambda a: hermes.restart(a, make_host()),
    "restart_agent": lambda a: hermes.restart_agent(a, make_host()),
}


@pytest.mark.parametrize("action", sorted(ACTIONS))
def test_a_served_profile_is_never_managed_as_its_own_service(fake_ssh, action):
    agent = served_agent(profile="bravo", desired={"config": {"agent": {"max_turns": 1}}})
    with pytest.raises(ValueError, match="alpha's gateway serves it.*Nothing was changed"):
        ACTIONS[action](agent)
    assert fake_ssh.calls == []


@pytest.mark.parametrize("action", sorted(set(ACTIONS) - {"restart_agent"}))
def test_an_unsupported_action_on_a_container_never_reaches_the_host(fake_ssh, action):
    agent = make_agent(profile="demo", desired={"container": "box", "config": {"agent": {"max_turns": 1}}})
    with pytest.raises(ValueError, match="Docker.*Nothing was changed"):
        ACTIONS[action](agent)
    assert fake_ssh.calls == []


@pytest.mark.parametrize("fix", sorted(hermes.FIXES))
def test_no_fix_runs_for_a_served_profile_or_a_container(on_host, fix):
    on_host.add("docker", DOCKER)
    on_host.add("hermes", "touch \"$HOME/ran\"")
    for agent in (served_agent(), docker_agent()):
        with pytest.raises(ValueError, match="Nothing was changed"):
            hermes.apply_fix(agent, make_host(), fix)
    assert not (on_host.home / "ran").exists()


def test_a_served_profile_points_to_its_gateway_without_ssh(fake_ssh):
    found = hermes.status(served_agent(), make_host())
    assert (found["runtime"], found["state"]) == ("served", "unknown") and "see alpha" in found["detail"]
    assert hermes.reconcile(served_agent(), make_host())[0]["severity"] == "info"
    assert fake_ssh.calls == []
