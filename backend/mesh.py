"""A2A mesh: which agents call each other directly, and with which token.

Tailscale-style: agents that declare the same `reach.network` call each
other directly, and Beacon only acts as the coordination server that hands
out peer lists. Each agent's host pulls its own config (GET /mesh/{agent})
every few minutes and applies it, so Beacon is never on the message path:
a Beacon outage leaves every agent on its last config, still talking. An
agent without a network is reachable only through Beacon.

Tokens are pairwise and derived — HMAC(BEACON_A2A_SECRET, "caller>target")
— so Beacon keeps one secret instead of N² stored tokens. A host that leaks
its tokens exposes only calls into itself, never another pair. An agent
pulls its config with token("<agent>", "beacon"), which Beacon recomputes
rather than stores. Rotating the secret rotates every token at once and
cuts every agent off from pulling; re-run `install` for each agent.

CLI (runs where Beacon's env is; the output contains a token):
    python -m backend.mesh install <agent-id>   # one-time host bootstrap script
    python -m backend.mesh install <agent-id> --docker <container>   # same, run on the container's host as root
"""

import argparse
import hashlib
import hmac
import io
import json
import logging
import os
import re
import sys
import time
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

from . import opstore, policy, store, templates
from .drivers import get_driver
from .schemas import ID_RE, Agent

logger = logging.getLogger(__name__)

SECRET_ENV = "BEACON_A2A_SECRET"
# A setting name in the sync's open-chat report (X-Beacon-Open-Chat).
CHAT_SETTING_RE = re.compile(r"^[A-Za-z0-9_.]{1,64}$")
# The URL agents' hosts reach Beacon on for pulls, e.g. http://100.64.0.1:8642.
PUBLIC_URL_ENV = "BEACON_PUBLIC_URL"
# Skills Beacon hands every agent with its mesh config; one folder per skill.
SKILLS_DIR_ENV = "BEACON_SKILLS_DIR"
# How long an agent may work on one A2A task before Hermes gives up on it and
# drops the answer. Hermes's own default is 300 s, which is why work longer
# than a short exchange never came back. The host sync writes this as
# A2A_REPLY_TIMEOUT; the mailbox waits this long for a late answer.
REPLY_WINDOW_SECONDS = 4 * 3600
MAX_SKILL_BYTES = 64 * 1024
BEACON_PEER = "beacon"


def public_url() -> str:
    """Beacon's URL as agents' hosts see it, or "" when not configured."""
    return os.environ.get(PUBLIC_URL_ENV, "").rstrip("/")


class MissingSecret(RuntimeError):
    """No mesh secret on this Beacon process, so no token can be derived."""


def token(caller: str, target: str) -> str:
    secret = os.environ.get(SECRET_ENV)
    if not secret:
        raise MissingSecret(f"{SECRET_ENV} is not set on this Beacon process")
    # Hex, not base64: a token passed as a CLI argument must never start with "-".
    return hmac.new(secret.encode(), f"{caller}>{target}".encode(), hashlib.sha256).hexdigest()


def may_pull(agent_id: str, authorization: str | None) -> bool:
    """True only for the agent's own pull token — the config holds secrets."""
    expected = f"Bearer {token(agent_id, BEACON_PEER)}"
    return isinstance(authorization, str) and hmac.compare_digest(authorization, expected)


def skills() -> list[dict]:
    """The skills to hand out: every `<dir>/<name>/SKILL.md`, as name, content
    and checksum. The agent's sync writes the ones that differ from its copy,
    so a skill edited here reaches every agent within one sync interval.
    Skipped quietly: a bad name (it becomes a path on the agent's host) or a
    file over the size cap."""
    root = Path(os.environ.get(SKILLS_DIR_ENV) or Path(__file__).resolve().parent.parent / "skills")
    found = []
    for path in sorted(root.glob("*/SKILL.md")) if root.is_dir() else []:
        if not ID_RE.fullmatch(path.parent.name) or path.stat().st_size > MAX_SKILL_BYTES:
            continue
        content = path.read_text()
        found.append({"name": path.parent.name, "sha256": hashlib.sha256(content.encode()).hexdigest(),
                      "content": content})
    return found


def record_open_chat(agent_id: str, report: str) -> None:
    """Store what the agent's host sync reported with its pull: the names of
    the settings that open its chat to anyone, or "none". Runtime state, so
    the opstore, not fleet YAML. A change is logged when it moves the board."""
    parts = [] if report.strip().lower() == "none" else [p.strip() for p in report.split(",") if p.strip()]
    # A name that doesn't look like a setting still counts as open.
    names = sorted({p if CHAT_SETTING_RE.fullmatch(p) else "unrecognized" for p in parts})[:32]
    with opstore.connect() as conn:
        row = conn.execute("SELECT open_json FROM chat_exposure WHERE agent = ?", (agent_id,)).fetchone()
        conn.execute("INSERT INTO chat_exposure (agent, open_json, reported_at) VALUES (?, ?, ?) "
                     "ON CONFLICT (agent) DO UPDATE SET open_json = excluded.open_json, "
                     "reported_at = excluded.reported_at", (agent_id, json.dumps(names), time.time()))
    if row is None or json.loads(row["open_json"]) != names:
        agent = store.get_agent(agent_id)
        if agent.reach and agent.reach.board:
            if names:
                logger.warning("board withheld from %s: its chat is open to anyone (%s)", agent_id, ", ".join(names))
            elif row is not None:
                logger.info("board back for %s: its chat no longer reports open access", agent_id)


def open_chats() -> dict[str, list[str]]:
    """agent id -> the settings its host last reported as opening its chat
    to anyone. An agent missing here has never reported (an older sync)."""
    with opstore.connect() as conn:
        return {r["agent"]: json.loads(r["open_json"]) for r in conn.execute("SELECT * FROM chat_exposure")}


def has_board(agent: Agent) -> bool:
    """The agent is opted in to the board: reach.board, or a client's own board access."""
    return bool((agent.reach and agent.reach.board) or (agent.client and agent.client.board))


def board_allowed(agent: Agent, exposure: dict[str, list[str]] | None = None) -> bool:
    """reach.board, unless the agent's host reported a chat open to anyone:
    Hermes offers its MCP servers on every chat platform, so a stranger could
    write to the board through it. An older sync reports nothing, and then
    the operator's reach.board stands. The report comes from the agent's own
    host, so it catches a chat opened later by mistake, not a hostile host."""
    if not has_board(agent):
        return False
    if agent.client is not None:
        return True  # an operator's own client has no chat platforms to be left open
    return not (open_chats() if exposure is None else exposure).get(agent.id)


def call_token(caller: str, target: Agent | str) -> str:
    """The token `caller` presents to `target`'s gateway. For an agent served by another's gateway
    (reach.via) that is the other's: one gateway has one set of tokens."""
    if isinstance(target, str):
        try:
            target = store.get_agent(target)
        except (store.NotFound, store.InvalidId):
            return token(caller, target)
    return token(caller, (target.reach.via if target.reach else None) or target.id)


def may_call(caller: str, target: Agent, fleet: list[Agent] | None = None) -> bool:
    """The access policy, in one place: Beacon (operators) always; otherwise
    fleet/policy.yaml must allow it (backend/policy.py; no file means Beacon
    only), and the target's own `reach.callers`, if set, must include the
    caller too. Applied to direct calls (the target's inbound tokens), the
    mailbox, and board assignments, so no path routes around it. Pass `fleet`
    when asking in a loop, to avoid reading the records again each time.

    Nobody calls a client, Beacon included: it listens for nothing and takes no work."""
    if target.client is not None:
        return False
    if caller == BEACON_PEER:
        return True
    callers = target.reach.callers if target.reach else None
    if callers is not None and caller not in callers:
        return False
    agents = fleet if fleet is not None else store.list_agents()
    source = next((a for a in agents if a.id == caller), None)
    return source is not None and policy.allows(policy.load(), source, target)


def peers(agent: Agent, fleet: list[Agent]) -> list[Agent]:
    """Agents `agent` calls directly: same declared network, reachable, not itself."""
    network = agent.reach.network if agent.reach else None
    if network is None:
        return []
    return [a for a in fleet if a.id != agent.id and a.reach is not None and a.reach.network == network]


CHAT_PLUGIN_DIR = Path(__file__).resolve().parent / "drivers" / "hermes_chat_plugin"


def chat_offer(agent: Agent, beacon_url: str | None) -> dict | None:
    """For an agent whose owner may talk with it (backend/chat.py): where its plugin connects, and the
    plugin itself, which the host sync installs and keeps up to date."""
    if not (beacon_url and agent.owner and agent.reach.chat):
        return None
    files = []
    for path in sorted([*CHAT_PLUGIN_DIR.glob("*.py"), *CHAT_PLUGIN_DIR.glob("*.yaml")]):
        content = path.read_text()
        files.append({"name": path.name, "sha256": hashlib.sha256(content.encode()).hexdigest(), "content": content})
    return {"url": f"{beacon_url}/mesh/{agent.id}/chat", "plugin": files, "owner_ids": agent.reach.chat_ids, "local": agent.reach.chat_local}


def config(agent_id: str) -> dict:
    """Everything `agent_id` needs to sit in the mesh, agent-type neutral:
    where to listen, who may call in with which token, and whom to call.
    """
    agent = store.get_agent(agent_id)
    if agent.reach is None:
        raise ValueError(f"agent {agent_id!r} has no reach block; it is not in the mesh")
    fleet = store.list_agents()
    direct = peers(agent, fleet)
    direct_ids = {p.id for p in direct}
    # Everyone else with a reach block: on another network, or on none.
    relayed = [a for a in fleet if a.id != agent.id and a.reach is not None and a.id not in direct_ids]
    served = [a for a in fleet if a.reach is not None and a.reach.via == agent.id]
    endpoint = urlsplit(agent.reach.endpoint)
    listen = urlsplit(f"//{agent.reach.bind}") if agent.reach.bind else endpoint
    loopback = listen.hostname in ("127.0.0.1", "localhost", "::1")
    beacon_url = public_url()
    health = policy.health_for(policy.load(), agent)
    outbound = []
    # Only peers that will accept this agent: no peer-list entries that can
    # only ever be refused.
    for p in (p for p in direct if may_call(agent.id, p, fleet)):
        if not beacon_url:
            outbound.append({"name": p.id, "url": p.reach.endpoint, "token": call_token(agent.id, p),
                             "capabilities": p.reach.capabilities})
            continue
        # The plain name goes through Beacon's mailbox: an answer that outlasts the
        # call's wait comes back later instead of being lost, and an offline peer gets
        # voicemail. Same token: the mailbox checks it and delivers with it, so the peer
        # still sees who wrote (backend/mailbox.py). `-mailbox` is the same route, kept
        # for agents that were told that name; `-direct` is for when Beacon is unreachable.
        via_beacon = {"url": f"{beacon_url}/a2a/{p.id}", "token": token(agent.id, p.id),
                      "capabilities": [*p.reach.capabilities, "mailbox"]}
        outbound.append({"name": p.id, **via_beacon})
        outbound.append({"name": f"{p.id}-mailbox", **via_beacon})
        outbound.append({"name": f"{p.id}-direct", "url": p.reach.endpoint, "token": call_token(agent.id, p),
                         "capabilities": p.reach.capabilities})
    if beacon_url:
        # No direct path to these: one entry under the plain name, through
        # Beacon's relay. Agents call a peer by its id either way; Beacon carries it.
        for p in (p for p in relayed if may_call(agent.id, p, fleet)):
            outbound.append({"name": p.id, "url": f"{beacon_url}/a2a/{p.id}", "token": token(agent.id, p.id),
                             "capabilities": [*p.reach.capabilities, "relay"]})
    if beacon_url and agent.owner and agent.reach.chat:
        # Its own owner, as a peer: how an agent writes first (backend/chat.py).
        outbound.append({"name": "owner", "url": f"{beacon_url}/a2a/owner", "token": token(agent.id, "owner"),
                         "capabilities": ["mailbox"]})
    return {
        "agent": agent.id,
        # How peers reach this agent; its own sync delivers held messages here.
        "endpoint": agent.reach.endpoint,
        # Where to pull from next time: lets Beacon move hosts without anyone
        # touching each agent's host.
        "beacon": beacon_url or None,
        "listen": {
            "port": listen.port or (443 if listen.scheme == "https" else 80),
            "host": None if loopback else listen.hostname,
            "reply_timeout": REPLY_WINDOW_SECONDS,
        },
        # Callers from every network: a relayed caller arrives through Beacon
        # with its own token. The access policy still decides who.
        # Whoever may call this agent, or one its gateway serves, gets in at the door.
        "inbound": {name: token(name, agent.id)
                    for name in (BEACON_PEER, *(p.id for p in fleet if p.id != agent.id and p.reach is not None and any(
                        may_call(p.id, behind, fleet) for behind in (agent, *served) if p.id != behind.id)))},
        "outbound": outbound,
        # The agent signs in to the board with its pull token, which it has.
        "board": {"url": f"{beacon_url}/board/mcp"} if beacon_url and board_allowed(agent) else None,
        "skills": skills(),
        "chat": chat_offer(agent, beacon_url),
        # How the host sync looks after this agent (fleet policy `health`).
        "health": health,
        "sync": sync_offer(agent, health, beacon_url),
        "inventory": inventory_offer(agent, beacon_url),
    }


def inventory_offer(agent: Agent, beacon_url: str | None) -> dict | None:
    """Where the host sync reports what it runs, and the service names to ask about."""
    names = getattr(get_driver(agent.type), "service_names", None)
    if not beacon_url or names is None:
        return None
    return {"url": f"{beacon_url}/mesh/{agent.id}/inventory", **names(agent), "desired": settings_wanted(agent)}


def settings_wanted(agent: Agent) -> dict | None:
    """The settings the host sync compares with its own, and a digest that says which
    list a report was compared with. Sent only to the agent's own host, which gets the
    same values on a config push. None when the record declares none, or cannot be
    read: a broken template must not stop the pull."""
    try:
        desired = templates.resolve(agent)
        wanted = {"config": desired.get("config") or {}, "env_keys": desired.get("env_keys") or []}
        if not (wanted["config"] or wanted["env_keys"]):
            return None
        digest = hashlib.sha256(json.dumps(wanted, sort_keys=True).encode()).hexdigest()
        return {**json.loads(json.dumps(wanted)), "digest": digest}
    except (store.NotFound, ValueError, TypeError):  # TypeError: a YAML date and the like
        return None


def sync_script(agent: Agent) -> bytes | None:
    """The host sync's source for this agent's type, byte for byte, or None."""
    path = getattr(get_driver(agent.type), "MESH_SYNC", None)
    return path.read_bytes() if path else None


def sync_hash(agent: Agent) -> str | None:
    script = sync_script(agent)
    return hashlib.sha256(script).hexdigest() if script is not None else None


def sync_offer(agent: Agent, health: dict, beacon_url: str | None) -> dict | None:
    """Where the host sync may fetch its own newer copy, only when the policy
    says `update_sync` for this agent. Whoever can save the policy (a person in
    a browser session) decides whether Beacon may replace code that runs on a
    host, so this is off by default. The sync takes the script only from the
    address it already pulls its config from."""
    digest = sync_hash(agent) if health.get("update_sync") and beacon_url else None
    return {"sha256": digest, "url": f"{beacon_url}/mesh/{agent.id}/sync.py"} if digest else None


def install_script(agent_id: str, docker: str | None = None, docker_user: str = "hermes") -> str:
    """`docker` names the agent's container: the script then runs on the
    container's host as root instead of inside the agent's environment."""
    agent = store.get_agent(agent_id)
    if agent.reach is None:
        raise ValueError(f"agent {agent_id!r} has no reach block; nothing to install")
    if agent.reach.via:
        raise ValueError(f"agent {agent_id!r} is served by {agent.reach.via}'s gateway: there is nothing to install for it")
    beacon_url = public_url()
    if not beacon_url:
        raise ValueError(f"{PUBLIC_URL_ENV} is not set; agents need it to reach Beacon")
    driver = get_driver(agent.type)
    pull_token = token(agent.id, BEACON_PEER)
    if docker:
        return driver.mesh_install_docker_script(agent, beacon_url, pull_token, docker, docker_user)
    return driver.mesh_install_script(agent, beacon_url, pull_token)


def rekey_script(agent_id: str, state: str = "$HOME/.hermes/beacon-mesh") -> str:
    """For a host whose agent got another id (backend/rename.py): its sync learns the new id and
    the token derived from it, and runs once. Everything else on the host the sync brings in line
    itself. `state`: the sync's directory, where it is not the usual one. Holds a token: pipe it."""
    agent = store.get_agent(agent_id)
    if agent.reach is None:
        raise ValueError(f"agent {agent_id!r} has no reach block; its host has no sync")
    return "\n".join([
        f"# Beacon: new id for this agent's sync: {agent.id}. Contains its pull token: pipe it, don't keep it.",
        "set -eu",
        f'dir="{state}"',
        '[ -f "$dir/sync.json" ] || { echo "[beacon] no sync.json in $dir" >&2; exit 1; }',
        'cp -p "$dir/sync.json" "$dir/sync.json.before-rename"',
        'cp -p "$dir/token" "$dir/token.before-rename"',
        "(umask 077; cat > \"$dir/token\" <<'BEACON_TOKEN'",
        token(agent.id, BEACON_PEER),
        "BEACON_TOKEN",
        ")",
        "python3 - \"$dir/sync.json\" <<'BEACON_ID'",
        "import json, sys",
        "cfg = json.load(open(sys.argv[1]))",
        f"cfg['agent'] = {agent.id!r}",
        "json.dump(cfg, open(sys.argv[1], 'w'), indent=2)",
        "BEACON_ID",
        'python3 "$dir/sync.py" "$dir" | tee -a "$dir/sync.log"',
    ]) + "\n"


def print_policy() -> int:
    """The whole who-can-call-whom picture in one table, for checking a policy
    before it is applied. Exit 1 when something looks wrong."""
    try:
        loaded = policy.load()
    except ValueError as exc:  # pydantic validation errors are ValueErrors
        print(f"error: fleet/policy.yaml is invalid:\n{exc}", file=sys.stderr)
        return 1
    fleet = store.list_agents()
    found = policy.problems(loaded, fleet)
    grid = policy.matrix(loaded, fleet)
    ids = sorted(grid)
    if ids:
        width = max(len(i) for i in ids)
        print(f"{'caller -> target':<{width}}  " + " ".join(f"{i[:6]:<6}" for i in ids))
        for caller in ids:
            print(f"{caller:<{width}}  " + " ".join(f"{'yes' if t in grid[caller] else '.':<6}" for t in ids))
        print("\nBeacon (operators, MCP clients) may call everyone. Replies are always allowed.")
    for line in found:
        print(f"WARNING: {line}")
    return 1 if found else 0


def client_token_text(agent_id: str) -> str:
    """A new token for a client agent, with the settings to paste into the client. Printed once on the
    operator's own terminal: Beacon keeps only its hash, so lose it and mint another. Pipe it to where
    the client keeps its settings, do not keep the output. It reaches the board and the workflow tools
    as that agent, and nothing else; the Agents tab revokes it. The page mints them too, for the signed-in
    operator."""
    from . import clients
    agent = store.get_agent(agent_id)
    if agent.client is None or not agent.client.board:
        raise ValueError(f"{agent_id!r} is not a client agent with board access (set `client: {{board: true}}` on it)")
    _, secret = clients.mint(agent.id, "command line", "client-token command")
    return client_settings(agent.id, secret)


def client_settings(agent_id: str, secret: str) -> str:
    """What to paste into the client, for a token that was just minted."""
    url = (public_url() or "https://<your-beacon-url>") + "/board/mcp"
    return (
        f"Client agent: {agent_id}\n"
        f"Board MCP endpoint: {url}\n"
        f"Bearer token: {secret}\n\n"
        "Claude Code:\n"
        f"  claude mcp add --transport http beacon-board {url} --header \"Authorization: Bearer {secret}\"\n\n"
        "Claude Desktop: download the extension on the Agents tab, AI clients (or "
        f"{url.removesuffix('/board/mcp')}/api/clients/desktop.mcpb),\n  open it, and paste the token when it asks.\n\n"
        "Any MCP client with streamable-HTTP servers (Codex and others): add a server named beacon-board with\n"
        f"  url {url} and the header  Authorization: Bearer {secret}\n\n"
        "Treat the token like a password: it acts as this agent on the board. It is shown only now; revoke\n"
        "it from the Agents tab if it leaks.\n")


def desktop_extension(url: str, version: str) -> bytes:
    """beacon.mcpb, a Claude Desktop extension: opened, it asks for the token and is connected. It holds
    no secret (a downloaded file stays in Downloads); Desktop keeps what is typed in the OS keychain."""
    manifest = {
        "manifest_version": "0.3",
        "name": "beacon-board",
        "display_name": "Beacon board",
        "version": version,
        "description": "Your Beacon board and workflow requests, as your own client agent.",
        "author": {"name": "Beacon"},
        "server": {
            "type": "node",
            "entry_point": "server/index.js",
            "mcp_config": {
                "command": "node",
                "args": ["${__dirname}/server/index.js"],
                "env": {"BEACON_URL": "${user_config.url}", "BEACON_TOKEN": "${user_config.token}"},
            },
        },
        "user_config": {
            "url": {"type": "string", "title": "Board MCP address", "default": url, "required": True,
                    "description": "Where this Beacon serves its board over MCP. Filled in for you; change it only if Beacon moves."},
            "token": {"type": "string", "title": "Client token", "sensitive": True, "required": True,
                      "description": "Starts with bcl_. Beacon shows it once: Agents tab, AI clients."},
        },
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr("manifest.json", json.dumps(manifest, indent=2))
        bundle.write(Path(__file__).with_name("desktop_proxy.js"), "server/index.js")
    return out.getvalue()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.mesh", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("policy", help="print who may call whom, and anything in fleet/policy.yaml that looks wrong")
    install = sub.add_parser("install", help="print the one-time host bootstrap script for one agent")
    install.add_argument("agent_id")
    install.add_argument("--docker", metavar="CONTAINER", help="agent runs in this container; script runs on its host as root")
    install.add_argument("--docker-user", default="hermes", help="user Hermes runs as in the container (default: hermes)")
    rekey = sub.add_parser("rekey", help="print the script that gives a renamed agent's sync its new id and token")
    rekey.add_argument("agent_id")
    rekey.add_argument("--dir", default="$HOME/.hermes/beacon-mesh", help="the sync's directory on the host")
    client = sub.add_parser("client-token", help="print the board token and MCP settings for one client agent (an operator's AI client)")
    client.add_argument("agent_id")
    args = parser.parse_args(argv)
    if args.cmd == "policy":
        return print_policy()
    if args.cmd == "client-token":
        try:
            sys.stdout.write(client_token_text(args.agent_id))
        except (store.NotFound, ValueError, MissingSecret) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        return 0
    try:
        sys.stdout.write(rekey_script(args.agent_id, args.dir) if args.cmd == "rekey"
                         else install_script(args.agent_id, args.docker, args.docker_user))
    except (store.NotFound, ValueError, MissingSecret) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
