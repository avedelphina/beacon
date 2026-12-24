# Beacon

Central console for a fleet of [Hermes](https://github.com/NousResearch/hermes-agent)
agents spread across hosts, profiles, and OS users. Deploy, track, configure,
troubleshoot, reconcile, and decommission them from one place instead of an
SSH session per host.

Built agent-type-agnostic on purpose: Hermes is the first driver, not the
only one it's meant to ever support.

## How it's built

- **Source of truth**: the fleet (hosts, agents, templates, cron jobs, the
  access policy) lives in Beacon's SQLite store, `state/beacon.db`, with a
  history of every change and who made it. YAML is how it goes in and out:
  `python -m backend.fleet import|export` (see [Fleet storage](#fleet-storage)).
- **Backend**: FastAPI ([backend/](backend/)), reads/writes that store and
  runs everything else over SSH.
- **Drivers**: agent-type-specific logic lives behind a small module
  interface ([backend/drivers/hermes.py](backend/drivers/hermes.py)) — `status`,
  `logs`, `deploy`, `reconcile`, `config_diff`/`push_config`, `decommission`.
  A second agent type means writing a second driver module, not touching
  the core.
- **Frontend**: a single static page ([frontend/](frontend/)) — vanilla
  HTML/CSS/JS, no build step, no framework. It works on a phone: the tab bar
  scrolls sideways, and tables turn into one card per row.
- **Transport**: the system `ssh` binary, either with a static key or an
  `ssh_config` file (see [Teleport / tbot](#teleport--tbot) below) — never a
  Python SSH library, so anything that works from your terminal works here.

## Quickstart

### Local

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp fleet/hosts.yaml.example fleet/hosts.yaml   # first run only
.venv/bin/uvicorn backend.app:app --port 8642
```

Open `http://localhost:8642`.

### Docker

```bash
cp fleet/hosts.yaml.example fleet/hosts.yaml   # first run only

# only needed once, ever — establishes tbot's stored identity in
# ./tbot/storage. Get a token from `tctl bots add beacon --roles=agent`.
# Skip this if a host in hosts.yaml only uses ssh.key, not config_file.
TELEPORT_PROXY_SERVER=teleport.example.com:443 TBOT_TOKEN=<join-token> ./tbot/run.sh
# Ctrl-C once it logs "Fetched new bot identity" — the compose stack takes it from here.

docker compose up -d --build
```

Two services: `tbot` (renews the Machine ID identity into `./tbot/data`)
and `beacon` (reads it). `state/` is bind-mounted too, so your fleet
persists across rebuilds; back it up (see [Fleet storage](#fleet-storage)). See
[Teleport / tbot](#teleport--tbot) for the details.

Copy `.env.example` to `.env` and fill it in to require login — see
[Authentication](#authentication). No `.env`, no login: Beacon runs open,
same as local dev.

### Running unprivileged

`beacon` and `tbot` run as uid 10001 (`mcp` too). A one-shot `init` container
runs first, as root, and owns the directories they write (`./state`,
`./tbot/data`, `./tbot/storage`) for that user, so an upgrade needs no manual
step.

- **Static SSH key** in `./ssh` (see above): Beacon must be able to read it.
  `init` does not touch `./ssh`. Run `sudo chown 10001 ssh/fleet_ed25519` (keep
  mode 0600), or the host's `ssh` fails to read the key.
- **Back to root:** set `BEACON_RUN_AS=0:0` in `.env`. `init` then hands the
  directories back to root.
- **`tbot/run.sh`** on the bare host writes `tbot/data` and `tbot/storage` as
  your own user. Use either the container or the script for those directories,
  not both.
- **Files you edit by hand** in `./state` or `./tbot` need `sudo` after `init`
  runs, because uid 10001 owns them. `./fleet` is not touched; a
  `python -m backend.fleet export` run in the container needs `./fleet` to be
  writable by that user.
- **Another uid** has no passwd entry in the image, and `ssh` refuses to run as
  it. Keep 10001 unless you rebuild the image.

## Data model

### Fleet storage

The fleet runs from `state/beacon.db`, one row per record. A write is one
transaction, so two people editing at once cannot lose each other's changes,
and each change is kept with who made it (the latest 100 per record; cron
job runs are not kept). Nothing reads YAML while Beacon runs.

YAML is for moving the fleet:

```bash
python -m backend.fleet export fleet     # write the store out as YAML, for Git or a backup
python -m backend.fleet import fleet     # merge a YAML fleet into the store
```

The layout is the one in the sections below (`hosts.yaml`, `agents/`,
`templates/`, `cron_jobs/`, `decommissioned/`, `policy.yaml`), so the two
directions undo each other. Import checks every record first and changes
nothing if any is invalid (`--skip-invalid` imports the valid ones); a record
with the same id is replaced, and no other record is touched. In Docker, run
them with `docker compose exec beacon python -m backend.fleet ...`.

**Backing up the database.** `export` carries the fleet records only. The whole store (fleet, history,
board, requests, mail, chats, devices) is copied and put back with:

```bash
python -m backend.db backup [file]     # a consistent copy while Beacon runs
python -m backend.db restore <file>    # stop Beacon first
```

In Docker, back up with `docker compose exec beacon python -m backend.db backup`; the copy appears in
`./state/backups/`. To restore: `docker compose stop beacon mcp`, then
`docker compose run --rm beacon python -m backend.db restore state/backups/<file>`, then
`docker compose up -d`. Stop the scheduler tick for that time too.

- A copy is not encrypted and holds everything Beacon knows. Keep it as you keep `state/`, and move
  one off the host: a copy on the same disk is not a backup of that disk.
- Not in it: files sent in chat (`state/chat-files`) and the settings in `.env`. Without the same
  `BEACON_A2A_SECRET`, agents' tokens no longer match.
- Restore first copies the database it replaces to `state/backups/before-restore-…`.
- A restore brings back the past: a device you removed since, or a request you answered, is as it
  was when the copy was made.
- **Schema version.** From 0.60.0 the database records its schema version, and a Beacon refuses one
  newer than it supports. To go back after an upgrade that raised it, restore the copy made before
  the upgrade, using the older version's `restore`. Versions before 0.60.0 do not check.

**First start.** A store with no fleet imports `fleet/` by itself, once. After
that, Beacon never reads the directory again, so an old copy of `fleet/` that
comes back with a deploy cannot put old records back. The store file is now the
thing to back up and to keep from being replaced by an old copy: `export` on a
schedule gives you a copy in a form you can diff.

The sections below show each record as YAML, which is its exported form.

### Renaming an agent

```bash
python -m backend.fleet rename OLD NEW           # what would change
python -m backend.fleet rename OLD NEW --apply
python -m backend.mesh rekey NEW | ssh <its user>@<host> bash
```

Everything that refers to the agent moves in one transaction: its record, the
policy (comments too), other agents' `callers`, cron jobs, cards, requests,
mail, conversations, health and its name and picture. What people and agents
wrote stays as written. Back up the database first.

The agent's sync token is derived from its id, so until `rekey` has run on its
host the sync is refused and the agent keeps its last settings. `rekey` gives
the sync the new id and token and runs it once; the sync then renames the A2A
settings itself and restarts the gateway as for any change. Other agents pick up
the new name at their next sync. Where the sync does not live in
`~/.hermes/beacon-mesh`, pass `--dir`. Not covered: `BEACON_GITEA_AGENT_MAP`
(the command warns), the agent's own memory, and client agents.

### `fleet/hosts.yaml`

```yaml
hosts:
  - id: edge-01
    address: 10.20.4.11
    ssh:
      user: deploy
      key: ~/.ssh/fleet_ed25519   # OR config_file (mutually exclusive with key)
      port: 22
    tags: [prod, edge]
```

`ssh.key` and `ssh.config_file` are mutually exclusive — exactly one is
required. `config_file` points at an `ssh_config` (e.g. one a Teleport tbot
identity generates); when set, Beacon connects with `ssh -F <file>` and lets
that file's own `Host` block own auth and host-key verification instead of
`-i`/`-p`. Static-key hosts require a reviewed known-hosts file configured by
`BEACON_KNOWN_HOSTS`; Beacon uses strict checking and never trusts a new key
automatically.

**Static keys under Docker.** The `beacon` container sees none of your
`~/.ssh`. `docker-compose.yml` mounts `./ssh` read-only at `/etc/beacon`, so put
the private key (mode 0600) and the reviewed `known_hosts` there and use the
container's paths: `key: /etc/beacon/fleet_ed25519`, and
`BEACON_KNOWN_HOSTS=/etc/beacon/known_hosts` (the compose default). A host with
a `~/.ssh/...` key path fails every call from the container with "Identity file
... not accessible".

A host can have no `ssh` block at all:

```yaml
  - id: partner-box
    address: 192.0.2.7
```

Beacon never logs in to such a host. Its agents join the mesh, the mailbox,
and the board like any other agent. Install their sync yourself: pipe the
output of `python -m backend.mesh install <agent>` to the host by any route
you have. Driver actions (status, logs, deploy, config push, restart) refuse
with 409, and the Agents tab shows the status as `unknown`. Use this for an
agent on a machine where Beacon has no account, or for an agent that is not
Hermes.

### `fleet/agents/<id>.yaml`

```yaml
id: edge-01-primary
type: hermes          # selects the driver
host: edge-01         # must match a hosts.yaml id
profile: primary      # omit or "default" for Hermes's default profile
owner: tom
notes: "handles EU relay traffic"

templates: [anthropic-stack]   # config templates merged under `desired` — see Templates

desired:
  install_mode: simple       # simple | add-profile | new-user
  os_user: null              # required for install_mode: new-user
  service: null               # override the systemd unit name (rarely needed)
  log_path: null               # override the log file path (rarely needed)
  config: {}                   # config.yaml keys Beacon manages — see Config below
  env_keys: []                 # expected .env key NAMES — values never leave the host
  hermes: null                 # the Hermes commit to run, quoted — see Drift

reach:                       # omit entirely if this agent is inventory-only
  transport: a2a             # A2A v1.0 JSON-RPC, the only transport so far
  endpoint: http://10.20.4.11:9900   # where JSON-RPC is POSTed, as every caller sees it
  network: tailnet           # agents sharing a network call each other directly
  bind: 0.0.0.0:9900         # optional: where the agent listens, if not the endpoint (Docker, NAT)
  board: false               # true: the agent gets the fleet board's MCP tools (see Fleet board)
  callers: [edge-02-primary] # optional: only these agents may call it (see Access policy)
  capabilities: [relay]      # declared, not enforced — see Agent bus
```

Only what you actually declare is managed. An agent record with an empty
`desired` is valid — Beacon just won't have an opinion about it beyond
`status`/`logs`.

Nothing here holds live state (running/stopped, PID, current config).
`status()` and `config_diff()` always poll the host fresh — YAML never goes
stale in that direction.

## Agent bus

Beacon calls an agent by name over [A2A](https://a2a-protocol.org) v1.0,
the Linux Foundation agent-to-agent standard. Beacon does not invent a
protocol: any A2A agent can be a target, and Hermes (0.20+) speaks it
natively. The main caller today is an MCP client such as Claude, which
cannot speak A2A itself.

```text
caller  --session or MCP bearer-->  POST /api/agents/{id}/call
                                         |
                                         | A2A SendMessage (JSON-RPC, bearer token)
                                         v
                                    target's A2A endpoint
```

`reach` on the agent record says how. `transport` is `a2a` and nothing else
yet. `endpoint` is the URL that JSON-RPC is POSTed to, as every caller sees
it. Hermes serves its own profile at `/` and other local profiles under a
path, so a path is allowed. `network` is a label; see [A2A mesh](#a2a-mesh).
`capabilities` are a declaration for the registry. Beacon does not route or
authorize on them.

Beacon calls as the peer `beacon`. The token is derived from
`BEACON_A2A_SECRET` (see below), so nothing is stored per agent. If the
secret is missing, the call fails rather than going out unauthenticated.

`GET /api/agents/registry` returns `id`, `callable`, and `capabilities` for
every agent. It does not return endpoints or token-env names. A caller names
an agent; it does not learn how to reach it.

`POST /api/agents/{id}/call` takes `{"message": "...", "context_id": "..."}`.
`message` is required and non-empty. `context_id` is optional. Without it,
the agent starts a new thread. To continue a thread, pass back the
`context_id` from an earlier reply. The response is:

```json
{"agent": "<id>", "task_id": "...", "context_id": "...",
 "state": "TASK_STATE_COMPLETED", "reply": "<agent text>"}
```

The call blocks until the agent answers. Hermes gives up after
`A2A_REPLY_TIMEOUT` (300 s by default) and answers `TASK_STATE_FAILED`.
Beacon waits 330 s, so the agent's verdict arrives first. A failed or
rejected task is a normal 200 response with that `state`. Hermes also caps
one thread at `A2A_MAX_PINGPONG_TURNS` (5 by default, 20 at most). After the
cap, it rejects the turn. Start a new thread at that point.

An agent with no `reach` block is inventory-only: deploy, status, and the
rest still work, and a call to it returns 502. An unknown id returns 404.
These also return 502, and the detail never includes the token:

- the target refuses the token or the peer (the A2A error message and code
  are passed through);
- the target does not answer;
- the target returns a body Beacon cannot read.

Auth is the existing gate. With OIDC configured, the route wants a session
cookie or `Authorization: Bearer <BEACON_MCP_TOKEN>`. Without it, Beacon is
open, same as every other route. The call does not take `confirm=true`: it
changes no host, and the only thing it spends is one turn on the target.
The same two operations are MCP tools, `agent_registry` and `call_agent`.

If the agent is offline, the call fails with 502, and a call that the
agent takes longer than 330 seconds to answer fails too. Add
`"queue_if_offline": true` to go through the
[mailbox](#mailbox-relay-and-voicemail) instead. An answer within 90
seconds comes back at once. Otherwise the response has a task id (`mbx-N`)
and `state: TASK_STATE_SUBMITTED` (the agent is offline) or
`TASK_STATE_WORKING` (it is still working). Read the answer later with
`GET /api/mailbox/tasks/{task_id}` (MCP tool: `mailbox_task`), or in
`GET /api/mailbox` (MCP tool: `mailbox`) with recipient `beacon`.

Not yet built: streaming. See ROADMAP.md, "Priority track — agent
communication".

### A2A mesh

Agents call each other directly, Tailscale-style. Beacon is only the
coordination server: it decides who peers with whom and hands out tokens.
Each agent's host pulls its own config from Beacon every few minutes and
applies it. Beacon is never on the message path. If Beacon is down, every
agent keeps its last config and keeps talking.

- **Peers:** two agents peer directly when their `reach.network` labels
  match. The label is free text, for example `tailnet` or `office-lan`.
  Beacon does not check that the network exists or that it is reachable.
- **Other networks:** an agent on another network, or on none, appears in
  the peer list under its plain name with Beacon's relay URL. Agents call
  `edge-02-primary` the same way in both cases, and Beacon carries the call when
  there is no direct path. Every agent accepts callers from every network,
  because a relayed caller arrives with its own token. The access policy
  (`reach.callers`) still decides who may call.
- **Tokens:** pairwise and derived, `HMAC(BEACON_A2A_SECRET, "caller>target")`.
  Beacon keeps one secret, not N² tokens. A host that leaks its tokens
  exposes only calls into itself. An agent pulls with its own derived token,
  `token(<agent>, "beacon")`. To rotate everything, change the secret, then
  run `install` for every agent again (the old pull tokens stop working).
- **Transport security:** use a network that encrypts (WireGuard, for
  example), or put a TLS terminator in front of each agent and use an
  `https://` endpoint. See [TLS without an overlay network](#tls-without-an-overlay-network).

**The pull endpoint.** `GET /mesh/{agent-id}` returns that agent's config:

```json
{"agent": "edge-01-primary",
 "listen": {"port": 9900, "host": "100.64.0.11"},
 "inbound": {"beacon": "<token>", "edge-02-primary": "<token>"},
 "outbound": [{"name": "edge-02-primary", "url": "http://100.64.0.12:9900",
               "token": "<token>", "capabilities": []}]}
```

The only credential it accepts is that agent's own pull token. A browser
session or the MCP bearer does not work, because the response contains
tokens. The format is not specific to Hermes; another A2A agent type needs
only its own sync. Agents' hosts must reach Beacon for this, so set these in
`.env`:

```bash
BEACON_MESH_BIND=100.64.0.1:8642          # extra port binding for agents
BEACON_PUBLIC_URL=http://100.64.0.1:8642  # the URL their sync calls
```

The UI and MCP keep their own bindings (`BEACON_BIND_HOST`). The extra
binding serves the whole app, so configure OIDC before you set it.

**Bringing in an agent that already runs (the Agents tab).** Add the agent
with its A2A endpoint and network (the form has a section for it), or press
**Enroll** on an agent that has them. Beacon makes a code that works once,
for 15 minutes, and shows one command to run on the agent's host:

```bash
curl -fsS https://beacon.example/enroll/<code> | bash -s -- --schedule
```

Run it as the user that runs the agent (for an agent in Docker, on its host
with `sudo`; the wizard asks for the container name). The command fetches the
agent's install script, which holds its pull token, so the token never passes
through the browser, the clipboard or a terminal history, and it works on hosts
Beacon cannot SSH into. The host must trust Beacon's certificate for `curl`.
Only a person in the web UI can create a code (CL4); the MCP token cannot. A
code is stored only as a hash, and an expired, used, or unknown code all
answer the same 404. Beacon's own access log shows the code in the request
path, which is harmless once it is used or expired.

**Asked for through the board.** The second way: an agent (for itself) or an
MCP client (for any agent) calls `enroll_request` on `/board/mcp`, which makes
a CL4 approval on a board card. A person approves it in the web UI, and the
requester calls `enroll_claim` once to get the same command. Nothing needs a
browser session at claim time, because the person's approval was the session.
The tools need a credential, so this serves a client with the MCP bearer, or an
agent that already syncs and needs its sync re-installed; a new agent with no
token still takes the command from the Enroll dialog. A request that is not
Beacon's own text for its target is refused at claim.

A checklist fills in while the host catches up: the command ran, the first
sync pulled, a second pull arrived (so the schedule works), the agent answers
over A2A, and its chat status was reported. `GET /api/agents/{id}/onboarding`
returns the same.

`--schedule` is opt-in. It adds the 5-minute sync to the crontab of whoever
runs the script, replacing an earlier line for the same sync and keeping every
other line, and the script says so. Without it, or with no `crontab` command,
the script only prints the line, as before. Hosts that use another scheduler
(launchd, a NAS task scheduler) leave the flag out and add the line there.

**Joining from the command line.** The same script, from where Beacon's
environment is. The output contains the agent's pull token, so pipe it to
the host and do not save it:

```bash
python -m backend.mesh install edge-01-primary | ssh root@edge-01 'bash -s'
```

The script does these things on the host:

1. It puts `beacon-mesh/` next to the profile's `config.yaml`: the pull
   token (mode 0600), `sync.py`, and `sync.json`.
2. It turns on the `a2a` toolset for the `a2a` platform. Without it, an
   agent cannot pass a peer's task on to another peer.
3. It runs one sync.
4. It prints a cron line. **Add the schedule yourself:** unless you pass
   `--schedule` (above), the script does not install a cron job, a systemd
   timer, or a launchd agent on its own.

**Updating the sync on an existing agent.** An agent installed before
`managed.json` existed treats Beacon's current entries as the owner's, so a
revoked peer would never be removed. Adopt first, then switch scripts. Put the
new script next to the old one, run it with `--adopt`, and move it into place:

```bash
python3 sync.new.py <state-dir> --adopt && mv sync.new.py sync.py
```

`--adopt` changes nothing on the agent. It records what Beacon would write now
as Beacon's, and the next sync writes each peer once more.

**Each sync** (`beacon-mesh/sync.py`, stdlib only):

- It writes `A2A_PORT`, `A2A_HOST`, `A2A_AGENT_NAME`, `A2A_PEER_TOKENS`,
  `A2A_TRUSTED_PEERS`, and one `A2A_TOKEN_<PEER>` per peer into the profile
  `.env`. Tokens go into `.env` directly, never into argv.
- It adds, updates, and removes Beacon's peers in `a2a_agents` one entry at
  a time (`hermes config set --force a2a_agents.<peer>` and `hermes config
  unset`). Tokens appear there only as `${env:A2A_TOKEN_<PEER>}` references.
- **It only touches what Beacon created.** A record of Beacon's own names, in
  `managed.json` beside `sync.py`, says which peers, callers, and token
  variables are Beacon's. Anything else in the agent's A2A configuration
  stays exactly as it is: a peer the agent's owner added, a caller in
  `A2A_PEER_TOKENS`/`A2A_TRUSTED_PEERS`, a token variable for an outside
  service. The caller lists are merged, with the owner's entries first. If an
  owner's entry has the same name as one of Beacon's, Beacon's wins. A fresh
  install has no `managed.json`, so it adopts nothing and removes nothing.
  `A2A_PORT`, `A2A_HOST`, and `A2A_AGENT_NAME` are always Beacon's, because
  they follow the agent's `reach` block.
- **This does not make outside peers go through the policy.** The policy governs
  what Beacon manages. An agent's owner can still add a peer by hand, as on any
  host they control. Beacon neither blocks nor removes it.
- Outbound changes take effect on the agent's next turn, with no restart.
  Inbound changes (who may call in) need a restart, because Hermes reads
  them at startup. For those, the sync asks for a graceful
  `hermes gateway restart`. The request is kept until it succeeds and is
  retried on every run. Hermes 0.21 waits for running turns before
  restarting. Hermes 0.22 instead refuses while sessions are live, and
  offers only `--yes`, which would interrupt them. The retry gets past
  that: the restart happens at the first idle moment, and no session is
  cut off.
- With each pull, it reports which settings open the agent's chat to
  anyone (see [Fleet board](#fleet-board)): the names, never the values.
- If Beacon cannot be reached, nothing changes. A lock file stops two
  runs from overlapping.

To let agents reach peers from a chat platform, turn the toolset on there
yourself, for example
`hermes -p <profile> tools enable a2a --platform deltachat-platform`.
Agents then use Hermes's `a2a_call`, `a2a_orchestrate`, and `a2a_history`
tools against their peers by name.

**Agents in Docker.** Callers dial the published port; the container
listens on its own address. Declare both:

```yaml
reach:
  endpoint: http://100.64.0.20:9901   # published, tailnet IP only
  bind: 0.0.0.0:9900                     # inside the container
  network: tailnet
```

If the container shares a host-networked Tailscale sidecar
(`network_mode: "service:tailscale"`), it can bind the tailnet IP itself.
Then leave out `bind` and do not publish a port.

1. Otherwise, publish the port on the endpoint address only, for example
   `ports: ["100.64.0.20:9901:9900"]`, and recreate the container.
2. Run the install **on the container's host, as root**:

   ```bash
   python -m backend.mesh install nas-agent --docker hermes-nas | ssh root@nas 'bash -s'
   ```

   The script finds the host path of the data volume with
   `docker inspect`. It puts `beacon-mesh/` there and writes `sync.json`
   with Hermes behind `docker exec -u hermes <container>` and restart as
   `docker restart -t 120 <container>`. Then it runs one sync. If the
   container user is not `hermes`, add `--docker-user`.
3. Schedule the printed line as root with the host's scheduler: cron, or
   Task Scheduler on Synology DSM.

The sync restarts the container, not the gateway. In the s6-supervised
official image, `hermes gateway restart` stops the chat platforms, but the
process does not exit, and the agent stays half down. `docker restart -t
120` gives running turns two minutes to finish. If `sudo` asks for a
password, copy the script to the host and run it there with `sudo bash`.

#### TLS without an overlay network

Hermes's A2A server does not speak TLS. On a network that does not encrypt
traffic (a plain LAN, the internet), put a TLS terminator on each agent's
host and give the agent an `https://` endpoint. Beacon does not install or
manage the terminator. Any CA works; step-ca with ACME is a good fit.

1. Let the agent listen on loopback only, and let the terminator listen on
   the network:

   ```yaml
   reach:
     endpoint: https://edge-01.lan.example:9443   # the terminator, as callers see it
     bind: 127.0.0.1:9900                          # Hermes, behind it
     network: office-lan
   ```

   For example, with Caddy: `edge-01.lan.example:9443 { reverse_proxy 127.0.0.1:9900 }`.
2. Install your CA's root certificate in the operating system's trust store
   on every agent's host. Hermes verifies with the platform store, so its
   `a2a_call` then trusts the peers. The host sync (`urllib`) uses OpenSSL's
   default paths. Where those do not include the root, as with some NAS
   Pythons, run the sync with `SSL_CERT_FILE=<root.pem>`.
3. Give Beacon the same root as `BEACON_CA_FILE` (PEM). Beacon trusts it in
   addition to the public roots, for its own calls to agents: the bus, the
   relay, and the mailbox. Without it, those calls fail with
   `CERTIFICATE_VERIFY_FAILED`, and the mailbox holds the message.

The bearer tokens still carry identity. Mutual TLS waits until Hermes
supports client certificates.

### Agents served by another's gateway

One Hermes gateway can serve several profiles, each on a path of its own. Each
can be an agent in Beacon: its `reach.endpoint` carries the path and `reach.via`
names the agent whose gateway it is (same host).

```yaml
# config.yaml of the gateway's own (default) profile, then restart the gateway
platforms:
  a2a:
    extra:
      agents:
        kid: {profile: kid}
```

```yaml
# the agent's record in Beacon
reach: {endpoint: "http://100.64.0.9:9901/kid", network: tailnet, via: house}
```

Callers get the token for `house`, whose sync lets in whoever may call any agent
behind it. **The access rules are therefore not enforced between them:** one port,
one set of tokens, so a caller allowed one can technically reach every agent that
gateway serves. A served agent has no sync of its own: it can be called, and
cannot call, take board cards or chat. The gateway's own agent cannot be deleted
while others are served by it. To keep it as only the door, give it
`reach.callers: []`.

### Access policy

Who may call whom is decided by one policy (exported as `fleet/policy.yaml`),
written in the style of Tailscale's ACLs. Agents carry **tags** in their own
record, and rules connect agents and tags. The policy is stored as the YAML
text you wrote, comments and layout included. `fleet/policy.yaml.example` has
a starting point.

```yaml
# fleet/policy.yaml
tags: [family-a, family-b]        # optional: declared, so a typo is an error
rules:
  - {from: [tag:family-a], to: [tag:family-a]}
  - {from: [tag:family-b], to: [tag:family-b]}
  - {from: [coordinator], to: ["tag:family-*"]}   # one agent reaches every family
deny:                                       # checked first; always wins
  - {from: [tag:family-b], to: [tag:family-a]}
```

```yaml
# fleet/agents/<id>.yaml
tags: [family-a]       # adding another bot to a family is this one line
```

- **Selectors:** an agent id, `tag:<name>` (the name may contain `*`
  wildcards), or `*` for every agent.
- **Rules are one-way:** `from` may call `to`. Add a rule the other way if
  both should be able to start a conversation.
- **Allowed means** no `deny` rule matches and some `rules` entry does.
- **No policy means Beacon only.** Without one, no agent may
  call another. To let everyone talk to everyone, write it down:
  `rules: [{from: ["*"], to: ["*"]}]`.
- **Beacon itself** (operators and MCP clients) is always allowed and is
  not part of any rule, so nobody locks themselves out.
- **Replies are never blocked.** The answer to a call that was allowed is
  allowed, whether it comes straight back or later through the mailbox. A
  late reply arrives from Beacon, which every agent trusts, because a
  one-way rule would otherwise make the caller refuse it.
- **Tags belong on the agent, not the host.** Several agents often share one
  host.
- **Routing is separate.** `reach.network` still decides *how* a peer is
  reached (direct, or through Beacon's relay). The policy decides *whether*.
- **`reach.callers`** remains as an extra, per-agent limit on top of the
  policy: both must allow the call.

One rule, `mesh.may_call`, applies on every path, so no path routes around it:

- **Direct calls:** the target's `A2A_PEER_TOKENS` holds only allowed
  callers, so Hermes refuses anyone else. The host sync distributes the
  list.
- **The mailbox:** Beacon refuses with HTTP 403, `"<target> does not
  accept calls from <caller>"`, and logs the refusal. A message queued
  before a policy change is checked again at delivery and marked `failed`
  with the reason.
- **The board:** an agent cannot assign a card to an agent that would
  not accept a call from it. Handing over work is a way of calling. People
  and Beacon are not limited.
- **Peer lists:** an agent's list includes only peers that accept it, so
  it is never offered a call that can only fail.

**Check a policy before you apply it.** `python -m backend.mesh policy`
prints the full who-may-call-whom table and lists anything that looks wrong:
a tag that is not declared, a tag or id that matches no agent, or a missing
file. It exits 1 if it finds something. `GET /api/policy` returns the same
information, and `GET /api/agents/registry` shows each agent's `tags` and
`callers`. Beacon also logs the problems at startup. An invalid file does not
stop Beacon; it answers calls as if nothing were allowed, so check the log.

**Tags in the app.** The **Agents** tab has a Tags column, filter chips
above the list (one per tag, plus "untagged"), and tick boxes. Tick one or more
agents and use **Tag…** to add or remove a tag on all of them at once. The
**Policy** tab lists every tag with its agents under the editor. Tags can also
be set in an agent's edit form or in its YAML. Tag changes change who may call
whom, so check the Policy tab first.

**Changing tags, `reach.callers`, or `reach.board` is a human-only action
(CL4).** The MCP token cannot do it, so it cannot regroup agents to get
around the policy editor.

**The Policy tab** edits the file in the browser. **Check** validates the
text and shows, before anything is saved, what it would do: errors, likely
mistakes, the new who-may-call-whom table with added paths marked `+` and
removed ones `−`, and the agents that would restart. **Save** asks for
confirmation, then writes the text exactly as typed, so comments and layout
survive. It is a **human-only** action (CL4): a logged-in browser
session can save, but the MCP token cannot, so no automated caller can widen
its own reach. MCP clients may read the policy and preview a change
(`get_policy`, `preview_policy`).

- A save is refused if the text is invalid (HTTP 422), or if the policy changed
  since the editor loaded it (HTTP 409), so nobody overwrites another edit.
- Every saved version is kept with the time and who saved it (the newest 100;
  `store.history("policy", "policy")`). Restore one by pasting it into the
  editor.
- Beacon is always allowed, so no policy can lock the operators out.
- The agent form has a **Tags** field. It also keeps an agent's `reach` and
  any other field it doesn't show when you save (see CHANGELOG).

**A change restarts agents.** A policy change alters who each agent accepts.
The agents affected restart once, gracefully, on their next sync.

**Names.** An agent is identified by its fleet **id** (the file name in
`fleet/agents/`), never by a display name. Two agents may share a persona or
display name, as long as their ids differ (for example `team-a-helper` and
`team-b-helper`). Tokens, peer lists, `callers`, mailbox senders, and board
authors all use the id. An id is unique within a Beacon, and `beacon` is
reserved. Renaming an agent means a new id, with new tokens; cards and held
messages keep the old id as text.

### Self-healing and quiet agents

The policy's `health` list says how each agent is looked after, with the same
selectors as the access rules:

```yaml
health:
  - {for: ["*"], heal: true, quiet_after: 30m}
  - {for: ["tag:mobile"], quiet_after: 3d, mailbox_ttl: 7d}
  - {for: ["tag:family-*"], heal: false}
```

Later entries win, field by field. An agent that no entry matches gets no
healing, 30 minutes, 72 hours, 24 hours, and no self-update of its sync. Saving the policy is human-only, so an agent
cannot switch its own healing on or off. The Policy tab's **Check** shows what
each agent ends up with.

- **`heal`.** On every run (every 5 minutes) the agent's host sync probes the
  agent on its own host. It asks `/health`, then sends `GetTask` for a task
  that doesn't exist, using Beacon's token. The answer must be "not found",
  which proves the gateway accepts today's tokens; a gateway still running on
  old settings refuses it. Neither check costs a model turn. Two failures in a
  row, no more than 15 minutes apart, restart the gateway, through the same
  graceful, retrying restart as a configuration change: it never cuts a running
  session, and Docker agents restart their container. There is at most one such
  restart an hour and three a day. After that the sync stops and reports
  `gave-up`, and a person takes over. A failure that no restart fixes is
  reported as `network` and left alone: the name doesn't resolve, there is no
  route, or the call timed out to an address that isn't this machine's (a
  laptop whose VPN is down). Without `heal`, the sync still probes and reports;
  it only doesn't restart. Healing never changes configuration.
- **`quiet_after`** (`30m`, `12h`, `3d`, or `never`) is how long an agent may
  go without syncing. Within it, the Agents tab shows **away** in grey instead
  of **offline** in red. Past it, operators and the agent's owner get an email
  (when mail is set up), and another when it syncs again. Every agent's pull
  checks the others, and so does the [scheduler tick](#cron-jobs), which
  notices even when no agent syncs. Silence counts only while Beacon was there
  to hear it: after Beacon was stopped, restarted or asleep for more than 3
  minutes, nobody is reported quiet for 15 minutes, until agents have synced
  again. Something that is down in front of Beacon while Beacon itself runs (a
  proxy, a network) still reads as quiet agents.
- **`mailbox_ttl`** is how long the mailbox holds a message for the agent. For
  a laptop that is off over a long weekend, use `7d`.
- **`remind_after`** (default `24h`, or `never`) is how long a board card may
  wait on the agent before Beacon reminds it (see **Fleet board**).
- **`update_sync`** (default `false`) lets the host sync replace itself. When it
  is `true`, each pull carries the checksum of the sync script Beacon holds and
  an address on Beacon itself to fetch it from. The sync downloads it with its
  pull token (sent nowhere else), checks it against the announced checksum,
  runs the new copy once with `--check` to prove that it starts, keeps the old
  one as `sync.py.prev`, and swaps the new one in for its next run. A failure
  leaves the running script alone and is not retried for an hour. This is Beacon
  choosing the code that runs on a host, so it is off until a person turns it on
  (saving the policy is human-only), and whoever controls Beacon controls those
  scripts. Beacon records the checksum each sync reports, and the Agents tab
  shows **sync outdated** against any host that runs an older copy. A host
  needs one manual install of a version that has this feature first.

The sync's findings arrive with its next pull, so a few minutes after the
fact. Beacon keeps every change (`GET /api/agents/{id}/health-events`) and
shows the latest on the Agents tab. Operators and the owner get an email when a
gateway is restarted, when healing gives up, and when the agent answers again;
not for a single failed probe, and not for a network problem. These need the
new sync (0.27.0); an older one reports nothing and heals nothing.

### Open asks

An agent that asks a peer and cannot go on has no timer, so it can wait for ever. Beacon keeps the
question and brings it up again, in steps (`backend/asks.py`): the agent asked is reminded, twice,
half an hour apart; then the agent that waits is told to stop waiting (ask someone else, find another
way, or make a workflow request if only a person can decide); then people (operators and the owners of
both agents) get one email. Agents run around the clock, so these waits count the clock, not working
hours. Three things start one:

- **The agent opens it** with `ask_open(target, question, card_id?)` right after asking, which is how a
  direct question, one Beacon cannot see, becomes visible. `ask_close(id, outcome, note)` ends it: the
  asker closes it `answered` or `withdrawn`; the agent asked, `answered` or `declined` (the asker is
  told why, so it can ask someone else). `ask_list` shows an agent's asks. At most 20 are open per agent,
  and Beacon will not carry a reminder to an agent the asker may not call (the access policy decides, as
  for a call).
- **Beacon opens it** for a relayed message whose answer did not come at once (`working`). It closes by
  itself when the answer arrives or the message expires. A message still held for an offline agent is not
  chased: nobody has it yet.
- **A card blocked `waiting` on an agent** has the board's own ladder (reminders to that agent, then
  people), and the agent that waits on the card is now told too, once, to stop waiting.

The reminders and steps are not tunable yet: 30 minutes, 2 reminders. People are told once per ask.

### Mailbox: relay and voicemail

**Who a message is from.** A message from a peer is delivered under the sender's own token,
so the receiving agent's log shows the sender. A reply or a notice is delivered under Beacon's
token (an answer must not need the answerer to be allowed to call back), so that log shows the
peer `beacon`. Two places say who wrote it: the first line of the text (`[Reply from <peer>
via the Beacon mailbox ...]`, `[Notice from <agent> via the Beacon mailbox]`), and Beacon's own
mailbox records, where `sender` is the real author of every row. `GET /api/mailbox` lists them
and filters by `sender`, `recipient` and `kind`. Direct agent-to-agent traffic is not recorded
centrally.

`POST /a2a/{agent}` is an A2A endpoint that Beacon serves for each agent.
Every agent's peer list has two entries per peer: `<peer>`, which is
direct, and `<peer>-mailbox`, which goes through Beacon. An agent uses the
mailbox entry when the direct call fails, and for any work that can take
longer than a minute or two (see **Long work** below).

- **The target answers within 90 seconds:** Beacon forwards the call and
  returns the reply (relay). Beacon keeps nothing.
- **The target cannot be reached:** Beacon keeps the message and answers
  `TASK_STATE_SUBMITTED` (voicemail). The message travels with the target's
  next mesh-config pull, which is within 5 minutes of the agent coming
  back. The target's own sync then delivers it to the agent on its own
  host and reports the result (pull delivery). Beacon therefore never needs
  to reach the agent, and this works behind NAT too. A sync older than
  version 2 does not announce pull delivery. For such a host, Beacon calls
  the agent itself when the pull arrives. Either way the pull is the
  liveness signal, so Beacon needs no scheduler.
- **The reply goes back to the original caller as a new message** from the
  target. Hermes's A2A tools cannot poll a task for a late result, so a
  late answer must arrive like any other message. Replies are never
  answered again, so nothing loops.
- **Identity is kept end to end.** The caller presents its own pairwise
  token for the target. Beacon checks it, then delivers with that same
  token, so the target sees the real sender. Beacon never accepts its own
  token from an agent, so no agent can pose as Beacon.
- **Only messages that never arrived are queued:** no connection, or HTTP
  502/503/504 from a proxy in front of the agent. A refusal is returned as
  an error. A message that arrived is never sent again, so nothing is done
  twice.
- **Undelivered messages expire after 72 hours.** The sender then gets a
  notice.
- **An answer that does not come is chased** (see **Open asks** below).
- **Across networks:** the same endpoint relays between networks. It is
  the plain-name peer entry for agents on another network. The caller must
  reach Beacon at `BEACON_PUBLIC_URL`, and Beacon must reach the target.
- **Agents that Beacon cannot reach** still get held messages and late
  replies, through their own sync (pull delivery). They need only to reach
  Beacon.

**Long work.** Hermes has two time limits that used to lose every answer
that took longer than a short exchange. The caller's `a2a_call` gives up
after 120 seconds. The target drops an answer that it finds after
`A2A_REPLY_TIMEOUT`, which is 300 seconds by default. The mailbox works
around both:

1. Beacon waits at most 90 seconds for an answer. That is less than the
   caller's limit, so the caller is never cut off.
2. If the answer is not ready, the caller immediately gets the state
   `TASK_STATE_WORKING` and a task id `mbx-N`. The target keeps working.
3. Every delivery tells the target where to send the finished task: an A2A
   push notification to `{BEACON_PUBLIC_URL}/a2a/{agent}/push/{N}?k=<key>`.
   The key is derived for that agent and message, so nobody else can settle
   it.
4. When the push arrives, Beacon stores the answer and delivers it to the
   caller as a new message, like a voicemail reply. A push carries at most
   2000 characters, so Beacon fetches a longer answer with `GetTask`.
5. The host sync sets each agent's `A2A_REPLY_TIMEOUT` to 4 hours, so the
   agent keeps the answer for that long. Hermes reads this value at
   startup, so the first sync after an upgrade restarts each gateway once.

The same applies when Beacon delivers held messages, and when the host sync
delivers them locally: the sync waits 60 seconds, then leaves the answer to
the push. If no answer arrives within 4 hours and 15 minutes, the task
expires and the caller gets a notice. Without `BEACON_PUBLIC_URL` there is
nowhere to push to. A message that gets no answer in time is then marked
`uncertain`, which is final, and it is not sent again.

A direct call (`<peer>`, not `<peer>-mailbox`) still ends after 120 seconds
for the caller. The target finishes the work, but its answer never reaches
the caller. Use the mailbox entry, or a board card, for long work.

**Task status.** `GET /api/mailbox/tasks/{task_id}` and the MCP tool
`mailbox_task` return a mailbox task as an A2A task, with the delivery
details. The state is `SUBMITTED` while the message is held, `WORKING`
while it is being delivered or worked on, `COMPLETED` with the answer, or
`FAILED` (failed, uncertain, or expired). The sender and the target can also
use A2A `GetTask` on `/a2a/{agent}`. The mailbox does not stream, so
`SubscribeToTask` is refused. Board assignment notices have task ids too,
shown on the card.

The messages live in the operational store, `state/beacon.db` (SQLite;
`BEACON_STATE_DIR` changes the directory). In Docker it is the `./state`
volume. It holds the fleet as well as runtime state: never commit it, and back
it up (`python -m backend.fleet export` gives a copy as YAML).

**Moving Beacon.** Each pulled config includes `"beacon"`: the URL that
the agent's next sync should call. To move Beacon, run the new instance
with the same `fleet/`, `state/`, and `BEACON_A2A_SECRET`. Then set the
old instance's `BEACON_PUBLIC_URL` to the new URL. Every agent's sync
switches over on its next pull, and nobody has to touch the agents' hosts.
Keep the old instance until every agent has moved.

### Chat with your own agent

An agent's **owner** can talk with it (`backend/chat.py`; plan and design in
[docs/chat-plan.md](docs/chat-plan.md)): in the app's **Chats** tab, and in the web
page's **Chat** tab, which shows once you own an agent with chat on. The app asks for
Face ID or Touch ID first; in the browser the login session is enough (it ends after
8 hours, where a device stays logged in). Continuing an agent's other conversations
is in the app only.

With chat on, the agent's host sync installs Beacon's `beacon-chat` platform
plugin into the profile (`plugins/beacon-chat`), enables it, writes
`BEACON_CHAT_*` to `.env` and restarts the gateway once. The plugin connects out
to Beacon with the agent's pull token: no port is opened. Turning chat off
removes the folder and the settings again (Hermes keeps the plugin's name in its
disabled list). The plugin's code comes from Beacon: turning chat on lets whoever
controls Beacon run code in that agent, as `update_sync` does for the host sync. A folder of that name Beacon did not make is left alone. The
host needs the sync from this release, and the gateway's Python must trust
Beacon's certificate (`SSL_CERT_FILE` for a private CA).

Scheduled jobs (`deliver: beacon`), `hermes send --to beacon` and Hermes's own
restart notices arrive in one conversation of their own.

Tool calls made for a chat show as one foldable row (tool name and a short,
redacted preview). The sync turns Hermes's own tool lines off for this platform
and the plugin reports calls through the `pre_tool_call` hook, which it never
uses to block or change one.

**Continuing other conversations.** While the agent is connected, the app and the
web page list its command-line and desktop conversations (only with `reach.chat_local`, off by
default), and direct messages from the ids the
owner put on the agent (`reach.chat_ids`, `platform:user id` as Hermes keeps
them; changing them is CL4). Never group chats, other people's direct messages,
or what agents said to each other. The app offers the id of the agent's home chat
as a hint when it is not on the list. A conversation is continued as a **copy**;
the original is not touched. Beacon passes the list and the messages on and keeps
none of them. Command-line conversations belong to whoever used the host's shell:
leave `chat_local` off for an agent owned by someone else than its administrator. This part uses Hermes internals (`sessions.py` in the plugin);
if an update breaks it, only "continue" stops working.

**Elsewhere.** The Chats list (web page and app) shows, under Beacon's own
conversations, every own agent's other conversations at once, grouped by where they
were said (Terminal, Telegram, Delta Chat…), as the Hermes desktop app shows them
beside its own. Beacon asks each connected agent when the list is opened (at most
8 seconds each), names the ones that are away, and keeps nothing; opening one reads
it, and Continue here makes the copy. Never a guest's agent.

| Route | Who | |
|---|---|---|
| `GET /api/chat/elsewhere` | owner | every own connected agent's other conversations: `[{agent, sessions, problem}]` |
| `GET /api/chat/agents/{agent}/sessions[/{id}]` | owner | the agent's other conversations; one of them |
| `POST …/sessions/{id}/continue` | owner | a new thread holding a copy of it |

**Models.** The owner picks their agent's provider and default model, and each
auxiliary task's (vision, compression, title generation… and delegation), from the
Models button in a conversation or in the chat list (the app: the agent's screen and
the conversation's toolbar). Beacon asks the agent's chat plugin (1.12 or later), which
answers from Hermes's own pickers: only the providers this profile holds a key or a
login for, each with its curated models (another model can be typed by its name). A
choice is saved the way `/model --global` and `hermes model` save one, so a provider's
old endpoint and key go with it. Hermes's config stays the truth: Beacon stores none of
it, and an admin who wants one model fleet-wide still uses `desired.config` and a push.
In a conversation the owner can also pick a model for that conversation only: a
`/model <model> --provider <provider> --session` message (or `/model reset`), the only
form of `/model` Beacon and the plugin let through. A gateway serving several profiles
refuses: whose config it would be is not clear.

| Route | Who | |
|---|---|---|
| `GET /api/chat/agents/{agent}/models` | owner | `{provider, model, providers: [{slug, name, models, total, login, tasks, chat}], tasks: [{task, name, about, provider, model, custom}], warning}`, asked of the agent live |
| `PUT /api/chat/agents/{agent}/models` | owner | `{task, provider, model, confirm}`: `task` is `default` or a task's key (`provider` may be `auto` there); `set_model`, CL2 |

**"@name"** in the owner's message sends it to that agent instead of the
conversation's own (name both to ask both). Only the owner can: an agent's "@" does
nothing, so there are no chains. Only agents the same person owns, with chat on.
The agent called in gets up to ten earlier messages it has not seen, quoted as
information in its own session for this thread; another agent's words are included
only if `may_call(author, reader)` allows, else it is told something was withheld.
`/stop` reaches everyone in the thread, `/approve` and `/deny` whoever spoke last.

**Files**, 10 MB at most.

- *From the agent:* it writes `MEDIA:/path` in its answer (the plugin's platform
  hint says so; where Hermes does not stream, any file path it mentions counts
  too). Nothing is uploaded: Beacon gets the name and size, and the file
  stays on the agent's host. When the owner taps it, the plugin checks it with
  Hermes's delivery rules again and passes it through Beacon, which keeps none of
  it. Only offered files can be asked for.
- *To the agent:* a photo, camera shot or file waits in `state/chat-files/`
  (readable by Beacon only) until the agent has taken it, is taken back, expires
  or its conversation is deleted. Backups made meanwhile hold it.

| Route | Who | |
|---|---|---|
| `POST /api/chat/files?agent=&name=&text=&thread=` | owner | the body is the file |
| `PUT /api/agents/{id}/chat` | operator, CL4 | `{chat, chat_local, chat_ids, confirm}`: only the chat settings (the app's agent screen) |
| `GET /api/chat/messages/{id}/file` | owner | fetch the agent's file now (always as a download) |
| `GET /mesh/{agent}/chat/file/{message}`, `POST …/file/{request}` | the agent's pull token | take the owner's file; send one asked for |

**The agent writes first.** An agent with chat on also gets a mailbox peer named
`owner` (`/a2a/owner`): an ordinary `a2a_call` to it lands in that same
conversation and notifies. It reaches only the agent's own owner, at most 20
times an hour, and `owner` cannot be an agent's name. The host sync turns the
agent's `a2a` tools on for the chat; to let it write from its other platforms or
scheduled jobs, enable them there. Hermes removes e-mail
addresses and secrets from what it sends this way. A reply goes through the chat
plugin, quoting the message.

- Turn it on per agent (`reach.chat`, "Its owner may chat with it" in the agent
  form). Like other changes to `reach`, only a person can (CL4).
- Only the owner reads or writes: not operators, not AI clients, not other
  agents. It needs login (OIDC). A new owner does not see the old one's
  conversations, and what the old one queued is not delivered.
- A message for an agent that is away waits as long as agent mail does
  (`mailbox_ttl`, 72 h by default) and can be taken back until delivered.
- Conversations are kept **30 days** in `state/beacon.db`, so your backups hold
  them too.
- Search (web and app) looks in conversation names and in what was said, ignoring
  case and diacritics, only in conversations you can open. Tool activity is not searched.
- The only slash commands accepted are `/stop`, `/new`, `/approve` and `/deny`.
- The app asks for no Face ID or Touch ID to read or write chat: the device's own lock screen guards it,
  and a key in its Secure Enclave opens chat silently, so a copied login token alone cannot. The device
  names that key in its login. A device logged in before that logs in again (an older app still names it
  once, after Face ID). A chat Beacon has closed opens again by itself, with no button. Confirmations (CL4 and
  CL5, held commands, secrets, yolo, chat settings) ask each time.
- A notification says that an agent wrote, never what.
- Nothing said in a chat answers a workflow request or satisfies a clearance.
- A conversation's title is written by the agent's own model, after its first answer and then every ten
  messages, from the last twelve things said. A name you gave is never replaced; guest conversations and
  the home channel are left as they are.

| Route | Who | |
|---|---|---|
| `GET /api/chat/search?q=` | a person | their conversations that match, with `match` (words around the newest hit) and `message_id` |
| `PATCH /api/chat/threads/{id}` | whose conversation it is | `title`: your name for it; `pinned`: keep it on top |
| `POST /api/chat/unlock` | owner | the app's signed request that opens chat: silently (`X-Beacon-Presence-Signature`) or after Face ID |
| `PUT /api/app/devices/self/presence-key` | a device, after Face ID | the key that opens chat silently |
| `GET /api/chat/agents` | owner | their agents with chat on, and when the plugin was last there |
| `GET`, `POST /api/chat/threads` | owner | list; start one with `{agent, text}` |
| `GET /api/chat/threads/{id}?since=` | owner | messages changed after a revision; with `since`, a long poll |
| `POST /api/chat/threads/{id}/messages` | owner | `{text, reply_to?}` |
| `DELETE /api/chat/messages/{id}`, `…/threads/{id}` | owner | take back a queued message; delete a conversation |
| `GET`, `POST /mesh/{agent}/chat` | the agent's pull token | the plugin takes what waits and posts what the agent says |

### The operator as a guest

An operator can talk with another person's agent as a **guest**, in the Chat tab of the web page
and of the app (an app asks for them with `guests=true` on `/api/chat/agents` and `/api/chat/threads`;
an older app never sees them). The agent uses no tool for a guest until its owner switches **Let the
operator help** on (1, 4 or 24 hours) in that conversation (in the app, with Face ID or Touch ID); the owner reads every
guest conversation and is told when one starts. It is consent, not a security
boundary: the operator runs the hosts. Needs Hermes 0.23 and chat plugin 1.10.
Rules and how they hold: [docs/guest-help.md](docs/guest-help.md).

### Hermes command approvals and questions

Hermes holds a dangerous command and asks in whatever conversation it is in; its
`clarify` tool asks a question the same way. An agent with chat on can also send
both to its owner: **Send its owner what Hermes waits on** in the agent form or
the app (`reach.chat_approvals`, off by default, CL4). Beacon asks nothing of its
own; it relays what Hermes already asks, and whoever answers first wins.

Commands:

- The app lists them under **Requests**, with the command, where it was asked,
  and how long is left. Hermes refuses an unanswered one after
  `approvals.timeout` (5 minutes by default).
- **Approve once** takes Face ID or Touch ID for that command. **Deny** is also on
  the notification. There is no "session" or "always".
- Only the owner, never an operator who does not own the agent, nor an AI client.
- It covers conversations on the agent's gateway (Telegram, Beacon and other
  platforms), **including other people's conversations with that agent**: turn it
  on only where its owner may see those commands. Prompts in a terminal session
  stay in the terminal. The gateway must be the one that runs the chat plugin.
- Secrets are removed on the host with Hermes's own redaction; a Hermes that
  cannot do that sends nothing. A command over 8000 characters can only be
  denied. The notification names the agent, never the command.
- Who answered, and how, is in the audit (`GET /api/audit`), without the command.

Questions:

- A question asked **in a Beacon conversation** gets buttons under it there, with
  or without the switch: it is the owner's own chat. Typing answers it too.
- With the switch on, questions from the agent's other gateway conversations are
  listed under **Requests**: pick an option (or several), write another answer, or
  skip. The notification names the agent, never the question.
- Answering asks for no Face ID, like writing in a chat. Options are
  answered by number, so Hermes gets its own wording back.
- Hermes stops waiting after `agent.clarify_timeout` (1 hour by default on 0.21,
  90 seconds on 0.23: raise it there if answers from a phone arrive too late).

| Route | Who | |
|---|---|---|
| `GET /api/hermes-approvals` | owner | waiting ones, and what ended in the last 10 minutes |
| `POST /api/hermes-approvals/{id}` | owner | `{"choice": "once" \| "deny"}`; `once` from the app needs the device's signature |
| `GET /api/hermes-questions` | owner | as above, for questions |
| `POST /api/hermes-questions/{id}` | owner | `{picked: [n]}`, `{text}` or `{skip: true}`; from the app needs the chat unlock |

### Yolo mode

For a long job full of gates, an agent's owner can say yes in advance: **Yolo mode**
for 1, 4 or 24 hours, switched on in the agent's dialog (web) or screen (app, with
Face ID or Touch ID). While it lasts Beacon answers for them:

- commands the agent's Hermes holds, "once" each (only where the agent passes them to
  Beacon, `reach.chat_approvals`);
- its approval and review requests up to CL4 that the owner could answer themselves;
- its everyday actions at CL2 and CL3 (`restart`, `apply_fix`, `restart_agent`, `deploy`,
  `update_plugin`, `push_config`) run without `confirm=true`, from MCP as well as the web.
  `push_config` still needs its approved workflow request; yolo only skips the bare confirm.

It never answers CL5, a request to another agent or person, one sent to a person on
purpose, a decision or a question, an enrollment (approving it hands out a token), a
command too long to show whole, or one from a guest conversation; while the operator
may help, commands from Beacon conversations wait too. Hermes's outright blocks and
deny rules still apply. What was already waiting when it was switched on stays waiting.

**What it risks:** Beacon cannot tell who in a conversation set a command off. While it
is on, anyone the agent takes instructions from can get a held command run. Likewise an AI
client holding the MCP token can restart, deploy or update that agent without being asked
again; the audit row says `yolo` and names who asked.

Only the owner switches it on, never an AI client; the owner or an operator switches it
off, and it ends by itself. A request it approves says "Approved by yolo mode … Nobody
read this plan", and each answer is in the audit with `via` `yolo`.

| Route | Who | |
|---|---|---|
| `GET /api/yolo` | operators; a member sees their own | `{agent: until}` |
| `PUT /api/agents/{id}/yolo` | owner (`hours: 0` also an operator) | `{hours: 0\|1\|4\|24}` |

### Names and pictures

An agent may have a display name and a picture. It can say them itself
(`BEACON_PROFILE_NAME`, and `BEACON_PROFILE_AVATAR`, a path to a PNG or JPEG, in
its environment; sent by the chat plugin, so for agents with chat on), and its
owner or an operator can set them in the agent form or the app. A person's choice
wins; clearing it falls back to the agent's. Names are at most 40 characters, and
none may be another agent's name or id, `beacon`, `owner`, or look like an
address. Pictures are PNG or JPEG, 256 KB at most. Presentation only: policy,
`@name` and the audit go by the id, which is shown beside the name.

`GET /api/profiles`, `PUT /api/profiles/{id}` `{name}`, `GET`/`PUT`/`DELETE
/api/profiles/{id}/avatar`.

### Secret transfer

Beacon can move a secret without keeping it (`backend/secret_pipe.py`). The value passes through
Beacon's memory, over the SSH it already has, into or out of a file on the agent's host. Nothing
is queued: if a host is unreachable the transfer fails and you try again.

| From → to | How |
|---|---|
| person → agent | Agents, Inspect, Secrets: paste. It lands in `beacon-secrets/inbox/<name>` |
| agent → person | the agent writes `outbox/<name>` and calls `secret_offer`; you reveal it once, which removes the file |
| agent → agent | the agent writes `outbox/<name>` and calls `secret_send`; it lands in the peer's `inbox/from-<sender>.<name>`. If either agent's host has no SSH, the file rides the two syncs instead (see the vault, below) |

`beacon-secrets/` sits in the agent's Hermes home (its profile's, and inside its container if it
has one), directories 0700, files 0600, at most 64 KiB each.

- **Who.** Pasting and revealing are CL4: a person's browser session, or the app with a Face ID
  signature. The MCP token gets 403. A member reaches only the agents they own. `secret_send`
  follows the access policy, and refuses a recipient whose chat is open to anyone. The audit log
  records who, whom and the name.
- **Needs.** SSH to the agent's host, and for `secret_send` and `secret_offer` the board tools.
- **Limits.** Beacon sees the value while it passes, so a compromised Beacon could capture it.
  Agents that share an OS user can read each other's files. Nothing expires an inbox file. The
  skill tells agents to move files with redirection only; Beacon cannot enforce that, and an agent
  that prints a value sends it to its model provider.

### Secret vault

For the keys an agent needs in its environment (a provider key, a token), Beacon keeps a small store
(`backend/vault.py`) and delivers it through the host sync, so it reaches agents Beacon has **no SSH** to
(a host without SSH settings), which secret transfer cannot.

1. A person stores a secret: Agents, Inspect, **Vault** (a name and the value). It is encrypted
   (AES-256-GCM) with a key from `BEACON_SECRETS_KEY`; with no key the vault is off.
2. They give it to an agent as an environment variable (`LLM_API_KEY`). One secret may go to many agents.
3. The agent's sync pulls it with its own token, writes it into the agent's `.env` (Beacon's names only,
   single-quoted) and restarts the gateway when a value changes; hosts restart when idle, as for any restart.
   Taking the grant away removes the variable on the next pull.

`GET /api/vault[?agent=]`, `PUT`/`DELETE /api/vault/{name}`, `PUT`/`DELETE /api/vault/{name}/grants/{agent}`.
All of it is CL4: a person's browser session or the app with Face ID; the MCP token gets 403, and a member
reaches none of it. The list shows names, notes and grants, never a value, and whether each host reported
the current value (`delivered`).

- **Needs.** The agent is in the mesh (has a `reach` block) and its host runs sync version 8 or later
  (older syncs are sent nothing; with `update_sync` they update themselves).
- **Agent to agent without SSH.** `secret_send` works when either agent has no SSH (sync version 9 on both
  hosts, and the vault key set). Beacon tells the sender's sync to upload `outbox/<name>`, holds it encrypted
  for at most a day, and the recipient's sync writes `inbox/from-<sender>.<name>` and reports it, after which
  Beacon forgets it and the recipient gets a notice naming the file. The sender is told if the file is missing
  or the day passes. The same checks as over SSH apply (access policy, no chat open to anyone), and the audit
  row is finished when the file arrives, or fails.
- **Refused.** Variables Beacon or the system uses (`A2A_*`, `BEACON_*`, `HERMES_*`, `PATH`, ...), values over
  one line or containing `${`, and agents whose chat is open to anyone (they get nothing, and lose what they had).
- **Limits.** Beacon holds the values, so someone with its database and `BEACON_SECRETS_KEY` has them all,
  and the key is not rotatable yet. The pull carries the value, so run Beacon behind TLS or on an overlay
  network. In `.env` the value is as readable as any other key there, and an agent that prints its environment
  sends it to its model provider. Nothing but a person's action and the host's report is recorded: reads are
  not audited. It is meant to be replaced by a real secret manager (OpenBao) behind the same grants.

### Client agents: an operator's own AI client

Claude Code, Codex, or any MCP client can take part in Beacon under its own identity, so what it
does is recorded under its name and the access policy applies to it. It is an agent in the fleet
with a `client` block instead of a `reach` block. It is bound to one operator (`acts_for`), has a
ceiling (`max_clearance`, 0 to 3, never higher) and an off switch (`enabled`).

**Making one.** An operator opens the **Agents** tab, **AI clients**, **Add my client**, and chooses
the kind (`claude-<you>`, `codex-<you>`) and the highest clearance it may answer. Beacon makes the agent
(on an inventory-only host named `clients`, with no SSH, so nothing runs there) and shows its first
token once, with the command to paste (`claude mcp add ...` for Claude Code, a URL and a header for
other clients). You can only make your own, and only from a browser session: the MCP service token
cannot. The same page makes more tokens (**New token**), rotates them (**Rotate** revokes the
others), revokes one, and turns the client off. On Beacon's host,
`python -m backend.mesh client-token <id>` mints one without the page.

**Claude Desktop.** Its connector screen has no field for a bearer header, so it gets an extension
instead. In the dialog that shows the token, **download the extension** (`beacon.mcpb`, also at
`/api/clients/desktop.mcpb` when signed in), open the file with Claude Desktop, and paste the token when
it asks. Nothing else to install and no config file to edit: it runs on Desktop's own Node, forwards to
`/board/mcp`, and holds no secret itself (Desktop keeps the token in the OS keychain). It also trusts the
operating system's certificates where Desktop's Node can read them (22.15 or newer), for a Beacon behind
a private CA.

**Its token.** A client's token is random and shown once. Beacon keeps only a hash of it, so a lost
token is replaced, not recovered, and the API never returns one. Each token is revoked on its own,
with who made it and when it was last used on the page. It is not the derived pull token a fleet agent
holds; that one does not work for a client. A token reaches the board and the workflow tools as that
client, and nothing else.

**Who may change it.** Any operator can revoke a token or turn a client off, so whoever notices a leak
can stop it. Turning it back on, raising `max_clearance`, and making tokens are for the operator it acts for.
Its binding is not editable through the agent record: `PUT /api/agents/{id}` refuses a change to the
`client` block, and `/api/clients` is the one place that checks who is asking. Each change is a recorded
action (`create_client`, `mint_client_token`, `update_client` at CL4; `disable_client` at CL2).

**What it does for you.** Ask your client to check your workflows and it lists the requests you can
see, addressed to you or to `human`, each with a `delegate` note: whether it may answer, and why not when
it may not. It answers, for you, the requests addressed to you or to any operator, up to the clearance you gave
it (never above CL3). That is an independent agent review, which is what CL0 to CL3 ask for; it is not you
approving, and the page and the card's history say so ("answered by claude-you, an AI client, for you").
You are told by push and email what it answered, as it happens. When it is unsure it calls
`workflow_require_human`, after which only a person in the web page can answer.

**What it never does.**
- It never answers CL4 or 5. When one arrives where it can see it, you are told at once, and it is
  told to tell you in the session.
- It never answers a request that it or you made: an independent reviewer must. Another operator's
  client may.
- It never answers a request sent to a person (`require_human`), one addressed to another operator, or
  one above its ceiling, and it stops the moment it is turned off, its tokens are revoked, or you are no
  longer an operator.

**What it is not.** It is never called (not even by Beacon), assigned a card, sent mail, listed as a
peer, or asked for an answer. It can call the agents the access policy allows, and the policy applies to
the cards it assigns. A client's tool descriptions tell it how to behave as your delegate.

### Outside events (intake)

A forge, a monitor, or anything that can sign a POST sends an event to
`POST /intake/{source}` (`source` is lowercase letters, digits and dashes). The request
carries `X-Hub-Signature-256: sha256=<hmac>`, the HMAC-SHA256 of the body under the source's
secret, as Gitea and GitHub send it. Beacon checks it, then records the event as a board card
for a person to triage. The card is fenced and labelled as someone else's text. Nothing acts
on the event, and no agent sees it unless the operators allow that (the Board tab's intake
visibility setting). A body larger than 64 KiB is refused.

**Native Gitea pull-request intake.** `POST /intake/gitea` is the bounded Gitea-specific
route. It requires `X-Gitea-Signature` containing the raw lowercase HMAC-SHA256 digest,
`X-Gitea-Event: pull_request`, `BEACON_INTAKE_SECRET_GITEA`, and the numeric repository ID
in `BEACON_GITEA_REPOSITORY_IDS`. The URL must match `BEACON_GITEA_BASE_URL` (default
`https://git.ocean`) and the event's repository/PR number. A valid event creates or refreshes
one unassigned operator-only triage card with a `gitea/pull_request` reference. It does not
call Gitea, assign an agent, create an approval, or merge anything. The route is disabled
with `404` until both the secret and a non-empty repository allowlist are configured.

**Mapped Gitea PR conversations (disabled by default).** With `BEACON_GITEA_AGENT_MAP` set to a
JSON object mapping Gitea logins to board-capable agent ids (`{"login": "agent"}`), the PR card
records the mapped author, assignees and requested reviewers as participants. Mapped agents may
read the card and comment through the board; state, assignment, references, relationships,
workflows and enrollment stay unavailable to them, and workflow requests on PR cards are hidden
from agents. An event whose snapshot omits a participant field keeps the current roster; a
complete snapshot reconciles membership to it. Every membership change is recorded in the card's
history, but every read checks the current mapping: removing a mapping, or a complete snapshot
without the participant, revokes access immediately, and invalid mapping configuration fails
closed without changing stored memberships. PR events and card comments reach mapped participants
as ordinary mailbox notices; an agent's comment nudges only participants its mesh call policy
allows it to call. Beacon still never writes back to Gitea. With the variable unset, PR cards are
ordinary intake cards and the intake visibility switches apply to them.

- **Secrets, one per source.** Set `BEACON_INTAKE_SECRET_<SOURCE>` (upper case, `-` as `_`)
  for each source, so a valid signature for one source cannot stand for another. A source with
  its own secret accepts only that one. `BEACON_INTAKE_SECRET` is a shared secret for sources
  that have none. With neither set for a source, `/intake/{source}` is a 404.
- **Replays.** A delivery is remembered for 30 days, by the forge's delivery id
  (`X-Gitea-Delivery`, `X-GitHub-Delivery`) or else the body's hash. A second one with the same
  key, a retry or a replayed capture with its still-valid signature, answers `200` with
  `{"card_id": ..., "duplicate": true}` and makes no second card. A new event answers `202`.
  After 30 days a captured request could be replayed once more: the signature carries no time.

### Fleet board

Shared cards for work that spans agents, hosts, or days. Hermes Kanban
stops at the host boundary, and A2A caps one thread at a few turns. A card
is the durable record: title, description, project, assignee, state
(`todo`, `doing`, `blocked`, `review`, `done`), and a history. A card can
also say what moves it on (`next_action`), when it is finished (`done_when`),
and where related work lives elsewhere (`links`, a list of `{url, label}`,
http and https only, at most 20). A link is a label: Beacon never fetches it,
copies its state, or treats it as approval. The assignment notice and the
reminders carry `next_action` and `done_when`, and a change to either is
recorded in the history with its new text. `links` in an update replaces the
whole list. For a structured pointer, a card also holds
**references**: `provider`, `kind`, `external_id`, `url` and `label` (provider and
kind are free words such as `gitea` / `pull_request`, so a new tracker needs no
change), optionally a `workflow_id` (a workflow on the same card, never another
card's), and a hand-typed `last_seen_state` with `last_seen_at`. The URL is http
or https without credentials; a card holds at most 50, and the same provider,
kind and external id appears once. The state is a hint with an age: Beacon
never fetches, polls or checks it, and the page words it as what someone last saw,
not as Beacon's state. `links` stay as they were. The history
records every creation, move, reassignment, and comment, each with its
author. It also records the A2A `context_id` the work happened under.
Cards live in the operational store, not in fleet YAML.

**Finding cards, and the archive.** The Board tab has a search box (every word you type must
appear on the card: its number, title, text, agent, project, state, why it is blocked, or what
it waits on), dropdowns for assignee and project (including "unassigned" and "no project"), and
a "blocked only" tick. They filter the cards the page already holds, so nothing is sent to the
server. A done card stays in the Done column for 48 hours after its last change, then moves to a
collapsible **Archive** under the board. Archived cards open and search like any other, and a
search that matches one opens the archive. A comment or any other change brings a done card
back to the Done column.

**Parents and dependencies.** A card may be part of one other card (`parent_id`; its
`children` list the cards under it), and may depend on others (`depends_on`). From the
dependencies Beacon computes `blocked_by`: the dependencies that are not `done`, which
disappear as each is finished and return if one is reopened. `blocks` is the same edge seen
from the other card. Beacon does not move a card's own state because of them. A card cannot
be its own parent or depend on itself, and a loop of parents or of dependencies is refused.
Set them with `PUT /api/board/cards/{id}/parent` (a null `parent_id` frees it),
`POST /api/board/cards/{id}/dependencies` and `DELETE /api/board/cards/{id}/dependencies/{other}`,
or the tools `card_set_parent`, `card_add_dependency` and `card_remove_dependency`. Each
change is a card history event with its author and optional `context_id`. A viewer sees only
the related cards they may see: a member's own cards and the ones their agents hold, an
agent's everything except intake cards the operators keep from agents.

**Who the human authority is.** The clearances say how much oversight an action needs, and with it who
answers. CL3 is an independent agent's review. **CL4** (execute with human approval) goes to the owner of
the agent that asks: a request that agent addresses to `human` is sent to its owner when it has one (an
agent with none, a person, or Beacon asking keeps `human`), and it may also name an operator. An operator may
always see and answer a CL4, whoever it was addressed to. A CL4 left waiting more than four working hours
on an owner who is not an operator tells the operators once (the scheduler tick does this). **CL5** (human-only)
goes to an operator only: `human`, or an operator's email, never an owner who is not one, and only an operator
can answer it. A CL4 or CL5 addressed to the wrong person is refused with the reason. The agent skill teaches
agents which to choose. Nobody can answer a request they made.

**Working hours.** Agents run around the clock; people do not. `BEACON_WORK_HOURS` (default
`Mon-Fri 08:00-17:00 UTC`; set your own time zone, for example `Mon-Fri 08:00-17:00 Europe/Berlin`) is one
window for the whole fleet. A request's default expiry is two working days, and the four hours before
operators hear about a silent owner are working hours, so a request made on Friday afternoon is still there
on Monday. `always` counts clock time instead (default expiry 24 hours). Holidays and per-person hours are
not known. The first notice is sent as soon as the request is made, at any hour. An `expires_at` set by the
requester is used as given.

**An approval does not expire.** `expires_at` is the time people have to answer (and the requester has to
send a changed plan). A request nobody answered by then becomes `expired`; one that was approved stays
`approved` until the requester reports, withdraws or replaces it, however long that takes. It is not a
change window: Beacon has none, and the agent skill says so, because agents took an approved request past
its time for a closed window and refused to act. A limit on when the work may happen goes in the plan the
person approves.

**Urgent requests.** A request to a person may carry `urgent_reason`: what breaks if it waits. It counts the
clock (operators hear after 30 minutes, default expiry 24 hours), the page and the notices say URGENT with
that reason, the push asks the device to wake (`Urgency: high`), and urgent notices have their own hourly
limit. It changes no clearance and approves nothing.

**"I am not sure": sending a request to a person.** Whoever may answer a pending request can call
`workflow_require_human` (`POST /api/workflows/{id}/require-human`) with a reason. A clearance belongs
to the capability, so the request cannot become a CL4 one; instead it keeps its plan binding and clearance
and from then on only a person in the web page may answer it (the named person if it names one,
otherwise any operator, even when it was addressed to an agent). The operators and the requester are
told, the page and the card's history show the reason, and nothing clears the flag but that person's
answer. CL4 and CL5 requests already need a person.

**Asking a person says whether a peer was asked first.** A request to a person (`human`
or an email) made by an agent carries `consulted`, the peers it asked first with what each
said and the thread, or `consult_skipped`, why it did not. With neither the request is
flagged for the person on the page, in the email and in the card's history. It is never
refused, and a plain `question` is not flagged. Beacon does not check the account against
the mailbox: it is the requester's own, shown so the person can judge the question.

**Blocked says why.** A card moves to `blocked` only with a `blocked_reason`:
`unclear` (the agent does not know how to go on: it is reminded to consult a peer and
try, and people hear only after the reminders), `waiting` (the next step depends on a
named thing, `waiting_on`: an agent, which is reminded instead; `workflow:<id>`, a request
on this card, which is left to its own notices and expiry; or something outside Beacon,
which people are told about again each `remind_after`) or `cannot` (the agent lacks a
capability or access: it must first make a workflow request to a person for exactly what it
lacks, and `waiting_on` is `workflow:<id>`; while the request is open nobody is reminded, and
when it ends, approved, rejected or expired, the agent is reminded to act on the outcome, and
people hear after two reminders). Waiting on a person is refused unless it is a workflow
request, because a request has an owner, an expiry and an answer that moves the card. A card
blocked before this existed has no reason and is reminded as before until someone sets one,
and a `cannot` card from before it needed a request keeps its plain-text wait: people are told
at once and again each `remind_after`, and it stays editable.

**Who uses it, and how:**

- **People:** the **Board** tab in the UI, or `/api/board`
  (`GET /api/board`, `GET|PATCH /api/board/cards/{id}`,
  `POST /api/board/cards`, `POST /api/board/cards/{id}/comments`,
  `GET|POST /api/board/cards/{id}/references`,
  `PATCH|DELETE /api/board/cards/{id}/references/{reference_id}`; a PATCH changes
  only the fields sent, and an explicit null clears `workflow_id` or the state hint).
  Adding, changing, or removing a reference is a card history event with its author
  and optional `context_id`. A logged-in person is recorded by email. The card view shows the next
action, done-when, links, and the card's decision, review, and approval
requests (answered in the Workflows tab); on the board, a card with a request
that waits (`pending` or `changes_requested`) carries a badge.
- **Agents and MCP clients:** the MCP endpoint `/board/mcp` on Beacon
  itself, with the tools `board_list`, `board_card`, `card_create`,
  `card_update`, and `card_comment`, the reference tools `card_references`,
  `card_reference_add`, `card_reference_update` and `card_reference_remove`, and the workflow tools
  `workflow_create`, `workflow_list`, `workflow_get`, `workflow_respond`, and
  `workflow_revise` (the requester changes its plan, while the request waits or after "changes
  requested"), `workflow_withdraw` and `workflow_report` (below),
  plus `agent_owner` (below) and `enroll_request` and `enroll_claim` for enrollment
  (decisions, questions, handoffs, reviews, and approvals attached to a card; every change to
  one is also an event in the card's history, with an optional `context_id`; the agent skill
  explains when to use them, and an agent may leave out `plan_revision` and
  `plan_hash` so that Beacon binds the request to its own text). It is served at the address agents
  already reach for their mesh config. A fleet agent may read every workflow request
  (`workflow_get`, `workflow_list(all_requests=true)`), because plans often name steps of several
  agents; who may answer, change, report or execute one does not change, and requests on cards
  kept from agents (intake) stay hidden. An agent authenticates with its own
  pull token and is recorded under its own name. The MCP bearer is
  recorded as `beacon`. The endpoint has board tools only; fleet operations
  stay in the separate MCP service.

**A requester keeps its request true.** Agents are told to ask people for a whole piece of work,
not step by step; exact bindings are for reviews between agents.

- **Update:** `workflow_revise` (`POST /api/workflows/{id}/revise`) while pending or after "changes
  requested". Same number, new binding. An answer naming the old binding is refused and the request
  stays pending. A pending approval or review below CL4 that a person could answer cannot be updated,
  because the app can approve it from a lock screen; replace it. Enrollment requests cannot either.
- **Withdraw:** `workflow_withdraw` (`POST .../withdraw`, `reason`), pending or approved. An approval
  is then void.
- **Report:** `workflow_report` (`POST .../report`; `outcome` `executed` or `failed`, `note`,
  `links`) on an approved approval, review or decision carried out outside Beacon. It is the
  requester's own account, not checked.
- **Replace:** `replaces=<id>` on create, for the requester's own earlier request on the same card. An
  approved request is never rewritten; the new one shows what the old one said, and the old one is
  withdrawn if it was still open or approved.

**Assigning a card to an agent sends that agent a notice** through the
mailbox, so it hears about the work even while offline. The notice
contains the card itself, so the agent can act even without the board
tools. **A comment on a card assigned to an agent** (from a person, another
agent, or a note on a card update) reaches that agent the same way, unless the
assignee wrote it. Only the assignee is told: comments on an unassigned card,
and state or field changes, send nothing.

**Who may be given a card.** An operator may give a card to any agent in the
mesh. A member (an agent's owner) may give one to their own agents, and to the
agents the policy lists in `members_may_assign` (agent ids or `tag:` selectors,
for example a coordinator that organises work for everyone). Only a person who
saves the policy can change that list. The assignee fields are dropdowns of
what the viewer may choose (`GET /api/board/assignees`). A member who edits a
card keeps its current assignee, even when an operator gave it to someone
else's agent.

**What the agent answers is kept on the card.** An assignment, a comment, or a
reminder reaches the agent as a mailbox notice, and the agent's answer to it is
recorded in the card's history as an `answer`: its acknowledgement, in its own
words. A notice carries a push address like a message, so when the agent's turn
outlasts the sync's wait, the notice shows `working` and the answer still comes
back when the turn ends. An answer is not a change to the card (reminders still
count from the last real change). The Board tab shows, on each open card, where
its latest notice is: waiting for the agent's sync, being delivered, the agent
is on it, the agent has it, the agent answered, or the notice failed (the error
is in the tooltip).

**A card that nothing happens on is brought up again.** An agent acts only in a
turn, so a card it was told about once can sit for days. When nothing has
changed on a card for the agent's `remind_after` (the policy's `health` list,
default `24h`, `never` to turn it off), Beacon reminds whoever has to move it
next: the assignee; for a card in `review`, or one nobody is assigned to, the
agent that made it. The reminder comes on that agent's own pull, so it is
online, and one notice lists all its waiting cards, so it costs one turn. It
asks the agent to do the next step, or to make the card say what is true
(`blocked`, and on what). Each card gets two reminders, a `remind_after`
apart; if nothing changes, operators and the owners involved get one email.
People are emailed at once when only a person can move the card: one in
`review` that its own assignee made, one assigned to a person, or one whose
agent has no board tools. Any change to the card starts over. The card's
history records each reminder and email.

**Board tools are opt-in per agent**, with `reach.board: true`. Hermes
offers an MCP server on every chat platform. For an agent whose chat is
open to strangers, strangers could then write to the board, and an
assignment would reach other agents. That is a way around an allowlisted
agent's restrictions. For each opted-in agent, the host sync adds this to
`config.yaml`:

```yaml
mcp_servers:
  beacon-board:
    url: <BEACON_PUBLIC_URL>/board/mcp
    headers: {Authorization: "Bearer ${env:BEACON_BOARD_TOKEN}"}
```

The token goes into the profile `.env`. The gateway restarts once, because
Hermes connects MCP servers at startup. If `board` is turned off later, the
server entry is disabled and the token is removed. `/board/mcp` enforces
the opt-in as well: an agent without `reach.board` is refused even when it
presents its valid pull token.

**An open chat withholds the board.** With each pull, the host sync reports
which settings let anyone at all message the agent: any `*_ALLOW_ALL_USERS`
flag (for example `GATEWAY_ALLOW_ALL_USERS` or `TELEGRAM_ALLOW_ALL_USERS`)
in the profile `.env` or in a Docker agent's container environment, and
`allow_all_users` in `config.yaml`. It sends the names, never the values.
While any of them is on, Beacon leaves the board out of the agent's mesh
config and refuses it at `/board/mcp`, even with `reach.board: true`. Beacon
logs a warning, and the Agents tab marks the agent "board withheld". When
the chat is locked down again, the next sync gets the board back. An agent
whose sync is older than this reports nothing, and then `reach.board`
decides alone. The sync does not see variables that a systemd unit or a
launchd plist sets itself. The report comes from the agent's own host, so
it catches a chat that someone opened later by mistake. It does not
protect against a host that lies.

**Numbers in text.** A card is written `#12`, a workflow request `!12` and a project `%12`: they are numbered apart.
The web page and the app make all three open what they name, in chat, request plans and card text. A number after
another tracker's word (`Mantis #12`, `issue #12`, `PR #12`) stays text. **Discuss** starts a message with
`About Beacon card #12:`, `About your Beacon request !12 on card #3:` or `About Beacon project %12:`, so the agent
knows whose number it is.

**Links from outside.** A ticket, a pull request or a message can link into Beacon:

| Link | Opens |
|---|---|
| `<beacon>/go/card/12`, `/go/request/12`, `/go/project/12` | that card, request or project |
| `<beacon>/go/agent/<id>`, `/go/fleet/<id>` | the agent's Inspect dialog, or its fleet details |
| `<beacon>/go/board` (also `workflows`, `projects`, `chat`, `agents`, `hosts`, `fleet`, `policy`, `templates`, `cron-jobs`) | that view |

Each of those dialogs has **Copy link**. Beacon's notices link to the item itself, and `board_card`,
`workflow_get` and `project_get` return a `url` (with `BEACON_PUBLIC_URL` set), so agents can link without
guessing. A link carries only a number or an id and grants nothing: the person logs in if needed, is brought
to the item afterwards, and sees it only if they may. Only these paths are ever redirected to. The native
apps do not open these `https` links; they open in the browser.

On a Mac, iPhone or iPad those dialogs also have **Open in app**: `beacon://card/12` (and `request`, `project`,
`agent`, `fleet`) shows the same item in the Apple app. A scheme of Beacon's own, because an https link opens an
app only when the build names the server's domain. Such a link names no server (it opens in the Beacon the app
is logged in to) and only ever shows something. Keep the https link for anything written down.

**Asking a person.** A workflow request names who may answer in
`eligible_responder`, and Beacon refuses a name nobody can answer (before, an
unknown name such as a first name was accepted, and the request sat pending
where no one could see it). There are three kinds of answer:

- `human`: any operator, and the owner of an agent that the request is from or
  about. Use it when it does not matter which person answers.
- A person's **email**: that person only. It must be an operator's, or the
  `owner` of an agent (the owner field is the list of members). An agent finds
  its own owner, or the owner of an agent it may call, with `agent_owner`.
  That person sees the request in the Workflows tab and may answer it, whatever
  case their login uses.
- An **agent id**, if that agent's access policy lets the asker call it.

Clearance 4 and 5 answers still need a person in the web page, and the claim of an
enrollment request still needs `human`.

**Notices.** Nobody has to poll. Beacon tells the other side, best-effort (a
failed notice is logged and never stops the request):

- **Agents** get a mailbox notice, like a board assignment: the responder when
  it is asked, and the requester when the request is answered, with the new
  state and any note. It arrives on the agent's next sync.
- **People** get an email, if you configure a mail server. Without
  `BEACON_SMTP_HOST` nothing is sent. For `human` that is every operator and
  the owners of the agents the request is from or about; for an email
  responder, only that person. The email says who is asking, the clearance, the
  title, the expiry, and the first 800 characters of the summary (marked as
  written by the requester), then one link to Beacon's own page. It carries
  no plan hash and no link the agent supplied. At most 10 emails go to one
  address per hour, so an agent cannot fill an inbox; the rest are logged.
- **People** who turned on notifications also get the subject line as a push
  to their browser or phone, with or without a mail server. See [App and
  notifications](#app-and-notifications).

Settings, all in `.env`: `BEACON_SMTP_HOST`, `BEACON_SMTP_PORT` (587),
`BEACON_SMTP_USER`, `BEACON_SMTP_PASSWORD`, `BEACON_SMTP_FROM` (defaults to the
user). STARTTLS is on by default; `BEACON_SMTP_SECURITY=ssl` (or port 465)
uses TLS from the start, and `none` is for a plain relay on a trusted network.
Set `BEACON_PUBLIC_URL` so the link points at the right address.

To connect Claude Code:

```bash
claude mcp add --scope user --transport http beacon-board http://127.0.0.1:8642/board/mcp \
  --header "Authorization: Bearer $BEACON_MCP_TOKEN"
```

### Projects

A project is long-term work with a name, a **goal**, a **done-when**, an **owner** (an agent or a
person, responsible for delivery), a state (`active`, `paused`, `done`, `abandoned`), a status note,
links and a history. Cards belong to one by name (`project`); a name that matches no open project is
refused, with the similar ones. Nobody approves a project, so agents can start and run their own.
Beacon only coordinates: evidence stays in tickets and repositories, and `done` is the owner's claim.
`done` needs every card and milestone done, and evidence: links to the ticket, pull request or commit,
or the reason there is none.

**Milestones** (title, done-when, optional date) are the progress of a project; cards may point to one.
Closing one needs its cards done and evidence. Changing what one requires, or removing it, is for
whoever set it, as for the goal.

**Activities.** Ongoing work that never finishes (housekeeping, watching something, a standing duty) is an
**activity**: a project with `kind: activity`, in the same list, with the same owner, cards, steering notes,
pause and history. It has a **purpose** (the `goal` field) and **objectives** (milestones, met and reopened as
things change), and no done-when. It is never `done`: it is paused, or retired (`abandoned`, with why). It is
never chased as stalled, since having nothing planned is its normal state, and its owner is asked for a
**weekly review** instead of the twice-daily status: Monday at the first check-in time, on the first working
day of the week. The same text again confirms it; two reviews in a row without one tell the person behind the
owner. `project_update(kind=...)` (and the project's edit form) changes a project into an activity, which drops
its done-when, and back, which needs one. Two of different kinds cannot be merged. An activity is numbered
`%12` like any project.

**Stalled projects.** An active project with a goal and an owner but no unfinished card reminds its
owner after one working day, tells the person behind the owner after three, and is paused after eight
(the scheduler tick; [working hours](#fleet-board) as for other waits). Blocked cards count as
unfinished: the board already chases those.

**Status check-ins.** An owner says where an active project stands at each check-in time: twice a day,
`08:00` and `16:00` by default, on working days, in the time zone of [`BEACON_WORK_HOURS`](#fleet-board)
(UTC, every day, with `always`). Set `BEACON_STATUS_TIMES` (for example `09:00,13:00,17:00`) to change
them (an activity has its weekly review instead). At each one Beacon asks the owner, once, unless the status was updated, or the project made or
resumed, since: an agent by a notice, a person by push or email. Sending the same status again, or the
web page's **Still true**, confirms it and counts as an update. Each check-in that passes without one
is counted; after four in a row the person behind the owner is told, and Beacon keeps asking. Paused
and finished projects are not asked. The check runs on the scheduler tick and on every pull.

**Steering notes.** A person's comment on a project they steer is a steering note: its owner and the
agents with unfinished cards in it get it, and a card's notice says there are notes to read. Agents'
comments are never steering.

**Merging.** A person who steers both can fold one project into another: its cards, milestones and links
move there (and its goal, if the one that stays has none), and it is closed with its history. Its old
name leads to the one that stays, so whoever still uses it is not refused. Reopening it undoes that
redirect, not the move.

**Help wanted.** An unassigned card of an active project can ask for help (`help_wanted`): every agent
the asker may assign it to gets one notice, and the first `card_claim` takes it. A member's call reaches
only the agents that member may assign to. One call per card per day. Whoever may edit the card can instead give it to an agent of their choosing
(an operator to any agent, whatever classes the call named), which closes the call and tells who asked.

**Agent classes.** The access policy may declare `roles`, name to what the class is for; an agent
belongs to every class among its tags, so it can hold several. A call for help may name classes
(`help_roles`), and a workflow request at CL0 to CL3 may be addressed to `role:<name>`: every holder
the requester may call is told, the first answer counts, and the requester never answers itself. An
operator may stand in; a member may not. Membership is read when answering. A class only narrows whom
a request reaches: it grants no call (but a `tag:` rule on the same name does, so check the Policy
tab's preview before tagging). Handoffs and CL4/CL5 cannot be addressed to a class. `role_list`
(`GET /api/roles`) shows the classes and whom of each you may ask.

| Who | May |
|---|---|
| The **owner side**: the owner, the person behind it (an agent's `owner`; else the operators), operators, and a client that started it | rename, change owner, state, status, links |
| Whoever **set the goal** | change goal and done-when. A goal a person set changes only by that person or an operator: an agent asks them (a `question` workflow) and they edit it |
| Agents | see every project, comment, add cards; start projects owned by themselves, by an agent they may call, or by their own owner |
| Members | see the projects they or their agents take part in (own, or hold or made a card in), with all their cards; steer the ones on their side, other agents' cards included; otherwise comment and add cards |

The goal reaches the agent with each assignment. **Pause** is the brake: agents with open cards are
told to stop, no reminders go out for its cards, and what a person paused only a person restarts. The
person behind the owner is told when a project is paused, finished or abandoned. Existing free-text
project names become projects with no goal and no owner on the first start.

Agents use `project_list`, `project_get`, `project_create`, `project_update` and `project_comment`;
`milestone_add`, `milestone_update` and `card_claim`; people the Projects tab.

### Agent skill

[`skills/agent-mesh/SKILL.md`](skills/agent-mesh/SKILL.md) tells an agent how
to use all of the above: how to ask a peer, when to use the `-mailbox` entry,
how to treat messages from peers (as untrusted requests, not commands), how
to work with board cards, and what each error means. It is a Hermes skill.
The text also works as plain instructions for an agent of another type.

**Beacon keeps the skill current.** Beacon puts every
`skills/<name>/SKILL.md` it holds into each agent's mesh config, with a
checksum. The host sync writes a skill into the profile's `skills/`
folder when its text differs from the local copy. A skill edited in this
repository therefore reaches every agent within one sync interval, and
nothing is rewritten when nothing changed.

- The sync accepts only plain skill names, files up to 64 KB, and content
  whose checksum matches. It never deletes a skill.
- These are Beacon's skills. A local edit to one is replaced on the next
  sync, so keep local changes under another name.
- Beacon serves `skills/` from its image; set `BEACON_SKILLS_DIR` to use
  another folder.
- A host whose sync predates this feature ignores the new field. Update its
  `sync.py` (see "Joining an agent").
- Beacon decides what instructions agents receive here, as it already
  decides their peers and tokens. Review changes to `skills/` as you would
  a change to the mesh itself.

### `fleet/templates/<name>.yaml`

A config fragment applied to many agents at once — "every EU relay runs this
model stack" declared in one place instead of copied into every agent file.
Create and change them with `PUT /api/templates/{name}` (CL2) or by importing
YAML; a template that an agent still uses cannot be deleted.

### `fleet/cron_jobs/<id>.yaml`

A scheduled, recurring Beacon action against one or more agents. The scheduler
is external: a system cron/launchd/k8s CronJob calls
`python -m backend.scheduler tick` every minute; Beacon itself has no
background scheduler process. The same tick also does what Beacon owes by the clock:
it expires workflow requests that ran out of time while waiting for an answer (including requests waiting for
their requester to send a changed plan; an approved one never expires), and reminds and escalates stale board
cards for every agent, so neither waits for an agent to pull. Run the tick where
Beacon's own environment is (its mail settings and state directory), for example
`docker compose exec -T beacon python -m backend.scheduler tick`; `--dry-run` runs
none of it.

```yaml
id: nightly-restart
enabled: true
schedule: "0 2 * * *"      # standard 5-field cron, UTC unless you override `timezone`
timezone: UTC
command:
  action: restart           # restart | push_config | status
target_agent_ids:
  - edge-01-primary
  - edge-02-primary
owner: ops
notes: "Restart gateways during the maintenance window"
```

`push_config` pushes `desired.config` to each target agent and restarts its
gateway if active. `status` just collects and stores the result. Arbitrary
shell commands are intentionally not supported in v1 — only the fixed,
auditable Beacon actions above. See [Cron jobs](#cron-jobs) for operating it.

## The key paths below are the **real Hermes schema** (verified against
hermes-agent v2026.9.7+):

```yaml
# fleet/templates/anthropic-stack.yaml
config:
  model:
    default: claude-sonnet-4-5     # bare model id, routed via model.provider
    provider: anthropic
    aliases:                       # free-form role -> provider/model routes
      fast: openrouter/google/gemini-2.5-flash
  fallback_providers:              # ordered chain, pushed as one JSON list
    - provider: openrouter
      model: anthropic/claude-sonnet-4
      base_url: https://openrouter.ai/api/v1
      key_env: OPENROUTER_API_KEY
      api_mode: chat_completions
  auxiliary:
    compression:                   # context compaction / summarization
      provider: openrouter
      model: google/gemini-2.5-flash
env_keys: [ANTHROPIC_API_KEY, OPENROUTER_API_KEY]
```

A second shipped example, `fleet/templates/orchestration.yaml.example`,
covers the `delegation` section — how an agent orchestrates subagents
(`orchestrator_enabled`, `max_concurrent_children`, `max_spawn_depth`,
`subagent_auto_approve`, plus optional per-subagent model pinning and a
separate `delegation.fallback_providers` chain).

A template carries only `config`, `env_keys` and `hermes` (the same shape as those two
keys inside an agent's `desired`). Host-shaping fields — `install_mode`,
`os_user`, `service`, `log_path` — stay per-agent on purpose: a shared
`install_mode` is a good way to break several installs at once.

An agent opts in by listing template names in `templates:`. On every read,
`backend/templates.py` deep-merges those fragments **in listed order**, then
the agent's own `desired` on top — the agent always wins. dicts deep-merge;
scalars and lists are replaced wholesale (`fallback_providers: [...]` in an
agent fully replaces the template's, no element merge). The merge never
touches the file: the agent record keeps its own overrides only, and
`GET /api/agents/{id}` returns both the raw `desired` and the merged
`effective_desired`.

`POST /api/templates/{name}/apply` with `{"agent_ids": [...], "confirm": true}`
adds a template name to several agent records in one call.

#### Config schema guardrail

`hermes config set` only hard-refuses one narrow typo shape (a known key
under the wrong prefix); a plain wrong subkey like `model.primary` is
**written anyway** with a post-write notice and exit code 0 — so a push
would report success while the key does nothing. Beacon therefore validates
every `desired.config`/template path itself before a push, against a
checked-in snapshot of Hermes's `DEFAULT_CONFIG`
(`backend/drivers/hermes_config_schema.yaml`):

- **unknown subkey of a known section** (`model.primary`,
  `delegation.max_childs`) — `push_config` refuses with a 400 naming every
  bad path and a did-you-mean suggestion; `config_diff` flags the finding as
  `schema: "error"` (rendered critical in the UI)
- **unknown top-level key** — legal in Hermes (custom keys bridge to the
  environment for skills), so it pushes, but with a streamed warning and a
  `schema: "warn"` flag in the diff
- free-form sections (`model.aliases.<role>`, `mcp_servers.<name>.*`,
  `platforms.<name>.*`, …) accept anything, matching the CLI

Regenerate the snapshot when the fleet's Hermes version moves:

```bash
python3 scripts/dump_hermes_config_schema.py [path/to/hermes-agent]
```

## Capabilities

| Capability | What it does | Where |
|---|---|---|
| **Deploy** | Installs and starts the gateway. Three modes: `simple` (fresh single-user install), `add-profile` (a named profile on an existing install), `new-user` (create the OS account first, then install under it). Idempotent — safe to re-run. | `POST /api/agents/{id}/deploy` (streamed) |
| **Track** | Live status: running/stopped/failed/crash-looping/not-installed, PID, uptime, and what runs it (see [Where an agent runs](#where-an-agent-runs)). `unknown` when the host gave no usable answer. | `GET /api/agents/{id}/status` |
| **Troubleshoot** | Recent log tail — the app-level log file, falling back to `journalctl` when a unit has never started successfully. | `GET /api/agents/{id}/logs` |
| **Reconcile** | Diagnoses drift patterns found in the wild — an orphaned unit (profile dir deleted, unit left behind), a unit stuck `failed`, installed-but-not-started, linger disabled. Dry run by default; each finding names a `fix` to apply individually. Beacon checks again before it applies a fix, and refuses one that Reconcile does not offer at that moment. | `GET` (dry run) / `POST` (apply one fix) `/api/agents/{id}/reconcile` |
| **Config** | Compares `desired.config`/`desired.env_keys` against the live `config.yaml` and `.env` **key names only** (secret values never leave the host). Push validates every declared path against the known Hermes config schema first — an unknown subkey of a known section is refused (the CLI would write it silently), unknown top-level keys push with a warning — then runs `hermes config set` per declared key and restarts the gateway if it's active. Both sides see the template-merged `desired`. | `GET`/`POST /api/agents/{id}/config-diff` |
| **Availability** | Whether the agent answers over A2A, not over SSH: Beacon GETs the agent's `/health` (no token), and also records when the agent's host last pulled its mesh config. `online` = answered; `sync-only` = Beacon cannot reach it but its host synced in the last 15 minutes; `away` = not answering, but still within its `quiet_after` (a sleeping laptop); `offline` = neither; `no-a2a` = no `reach` block. When the agent does not answer and its sync still owes it a gateway restart (the gateway reads its listen address only at start), the detail says so, so a freshly enrolled agent that listens on the wrong address is not a mystery. SSH status (the systemd unit) is separate and shown in Inspect. | `GET /api/availability` |
| **Templates** | A config fragment (`config`, `env_keys` and `hermes` only) merged under many agents' `desired` at once — model stacks, fallbacks, and auxiliary-task models declared once. Apply adds a template name to a batch of agent records; save and delete are CL2. | `GET /api/templates`, `GET`/`PUT`/`DELETE /api/templates/{name}`, `POST /api/templates/{name}/apply` |
| **Plugins** | Lists installed plugins with version, enabled/disabled state, and source. Updating one (git pull) can trip Hermes's own security scan and auto-disable it — that's surfaced as a `disabled_by_scan` flag rather than left buried in scan-report text, since an auto-disabled plugin can mean a messaging platform silently goes offline. | `GET /api/agents/{id}/plugins`, `POST /api/agents/{id}/plugins/{name}/update` |
| **Restart** | Plain `gateway restart` — the everyday operate action, works regardless of current state. Distinct from Reconcile's problem-triggered fixes. | `POST /api/agents/{id}/restart` |
| **Restart agent** | Hard restart of the whole agent. With `desired.container` set, `docker restart -t 120 <container>` (falls back to `sudo -n`); otherwise `systemctl --user restart` on the gateway unit, with no graceful drain. Use when Restart gateway can't recover it (s6 half-down, wedged gateway). | `POST /api/agents/{id}/restart-agent` |
| **Update** | `hermes update` on the shared code checkout — affects every profile on that install, not just one agent's record of it. Streamed. | `POST /api/agents/{id}/update` |
| **Decommission** | Stops and uninstalls the gateway, optionally purges the profile's data (refused for the default profile — that directory is shared with every other profile on the install) and optionally deletes the OS account. Keeps the record as a decommissioned agent rather than deleting it. | `POST /api/agents/{id}/decommission` (streamed) |
| **Policy** | Edits the access policy, who may call whom (see [Access policy](#access-policy)). Check first, then save. Clearance CL4: a human browser session only, never the MCP token. | `POST /api/policy/preview`, `PUT /api/policy` |

### Where an agent runs

Beacon reads status, logs, configuration and plugins from where the agent runs. It refuses an action it
does not support there, and changes nothing.

| The agent runs | How Beacon knows | Status comes from | Actions |
|---|---|---|---|
| as a systemd user service | the host has systemd | `systemctl --user` | all |
| on macOS | the host says it is macOS | launchd, service `ai.hermes.gateway[-<profile>]` or `desired.service` | Restart gateway, Update, plugin update, and Decommission without removing the user. No Reconcile fixes, Deploy, config push or Restart agent |
| in Docker | `desired.container` (and `desired.container_user`, default `hermes`) | `docker inspect`: the container, not the gateway inside it | Restart agent only |
| behind another agent's gateway | `reach.via` | nothing of its own: `unknown`, with the agent that serves it | none |

- For Docker, the SSH user needs access to Docker, directly or with `sudo -n`. Configuration, plugins and
  logs are read inside the container. If the log file cannot be read there, Beacon shows `docker logs`. A
  `desired.log_path` is a path on the host.
- If `desired.os_user` differs from the SSH user, commands run through
  `sudo -n -u <os_user> -H bash -lc ...`. A sudoers rule that allows only the form Beacon used before
  0.58 (`sudo -i`) must be changed.
- If the configuration cannot be read, the check says so and does not report drift.

### Fleet inventory

Each host's sync reports what its agent runs, so the fleet can be seen without SSH. The **Fleet** tab
(operators only) shows it, with a "needs attention" filter. The native app shows it too, in the Agents tab.

| Reported | From |
|---|---|
| Hermes version and commit | `hermes --version` |
| Plugins someone installed (name, version, status, source) | `hermes plugins list --user` |
| How the gateway runs and what its service manager says | `systemctl --user show`, `launchctl print`, or `docker inspect` for the Docker install |
| Free disk space where Hermes lives, free memory | the host (memory on Linux only) |

- Version and plugins are read again after an hour, or at once when `config.yaml` changes or the
  gateway starts anew. The rest is read on every sync.
- **Unknown is an answer.** What the host could not read shows `unknown`. A report older than 15 minutes
  reads stale, and an agent with no report reads `not reporting`. Beacon shows a report as the host sent
  it; it does not check it against the host.
- A profile behind another agent's gateway (`reach.via`) shows what that agent's sync reports, and says
  so. Its own plugins stay unknown.
- **Needs attention:** not reporting, stale, a gateway not active, failing health, a restart still owed,
  or an outdated host sync.
- Beacon keeps the latest report and each change of version, commit, runtime, state and plugins (200 per
  agent). A check that fails once is not a change.
- **Backups** are known by evidence only. After a backup succeeds, the job touches a stamp beside the
  host sync: `touch <hermes home>/beacon-mesh/backup.local` for a backup on the host, and
  `backup.offhost` for one that left it, for example
  `borg create … && touch ~/.hermes/beacon-mesh/backup.offhost` (a named profile has its own
  `beacon-mesh`; for the Docker install it is in the data volume). Beacon shows the age of each, and
  `unknown` without a stamp. It takes the stamp's word: it does not open or test a backup.
- **Notices:** operators are told when an agent's host first shows a difference from the record, less
  than 2 GB of free disk, a local backup older than 3 days, an off-host one older than 7, or reports
  that stopped while its sync still pulls. Once each, and again only after it was seen fixed (a disk:
  above 3 GB). What cannot be read neither raises nor clears a notice. They go the way other notices
  to people go (push, and email if set up) and need the scheduler tick or other agents' syncs.
  Problems come and go in the same history as the other changes.
- A host sends reports once it runs this sync: with `update_sync` in the policy by itself, otherwise
  after you install the sync again.

#### Drift

The Fleet tab shows where a host differs from the record. Nothing is reverted by itself: an owner may
update or edit by hand, and Beacon shows the difference.

- **Hermes version:** `desired.hermes` is the commit an agent should run (7 to 40 hex characters, as a
  quoted string). Set it in a template for a group, and on an agent for an exception.
- **Settings:** the host compares each `desired.config` path with the value Hermes uses there (`hermes
  config get`, defaults included), and each `desired.env_keys` name with `.env`. It sends the setting's
  name and `match`, `differs`, `missing` or `unknown`. **No live value leaves the host.** The desired
  values are sent to that agent's own host with its pull, as a config push does.
- A report is compared only with the list it was made from: after a record changes, its settings read
  `unknown` until the next report.
- `unknown` also when the host could not read a setting, when a desired value refers to a variable
  (`${…}`), and for the settings of a profile behind another agent's gateway (its version is that
  gateway's).
- The SSH **Config** check compares the file as written, so a setting left at Hermes's default reads
  missing there and matching here.

## Autonomy clearances

*(Called tiers, T0 to T5, before 0.40.0. They are the clearances of the DeepOcean operating model.)*

Every capability that changes something (not just reads it) is registered in
[`backend/clearances.py`](backend/clearances.py) against a CL0–CL5 autonomy clearance — how
much oversight it needs, from "always allowed" to "human only." `GET
/api/clearances` lists the full registry with the rationale for each assignment.

**What's enforced today:** every capability at CL2 or above requires an
explicit `confirm=true` before it runs — call without it and the endpoint
describes what it would do instead of doing it. The one exception is yolo mode:
an agent's owner may have said yes in advance to its everyday CL2/CL3 actions
(see [Yolo mode](#yolo-mode)). This was previously only a
courtesy the MCP server extended to its own callers; it's now a property of
the API itself, so a direct HTTP call gets the same plan-before-apply step
an MCP client always had. `decommission` additionally escalates from CL4 to
CL5 when `purge` or `remove_user` is set — those are irreversible, the
baseline decommission (stop + uninstall) is not.

**What's named but not yet enforced:** CL3 ("review") and CL4/CL5 ("human
approval") are recorded per capability, but Beacon has no reviewer or
approval-chain mechanism yet — there's no way today to check that a review
or approval actually happened before `confirm=true` was sent. The clearance is
visible and queryable; the gate behind it is still just the CL2 confirm step
for everything, until that mechanism exists. See ROADMAP.md.

## Teleport / tbot

Hosts can be reached two ways: a static SSH key (`ssh.key`), or a
[Teleport](https://goteleport.com) Machine ID identity (`ssh.config_file`) —
no long-lived key material on disk at all, short-lived certs instead, and
every command Beacon runs shows up in Teleport's audit log under its own bot
identity.

**One-time cluster setup** (run by a Teleport admin):

```bash
tctl bots add beacon --roles=agent
```

This prints a join token. First run of tbot consumes it; every renewal after
that uses tbot's own stored identity, so the token is never needed again
unless `tbot/storage/` is wiped.

**Running tbot — two ways:**

- **Docker (recommended, matches `docker-compose.yml`)**: the `tbot`
  service builds `tbot/Dockerfile` and runs continuously alongside `beacon`,
  writing to `./tbot/data` (bind-mounted, shared with the `beacon`
  container at `/tbot-data`) and persisting its own renewable identity in
  `./tbot/storage`. First-ever run still needs a token — see
  [Quickstart → Docker](#docker) — every run after reuses stored state, no
  token needed, and both containers coming up fresh just resumes renewal
  where it left off.
- **Bare host process** (`./tbot/run.sh`) — useful for local (non-Docker)
  dev. Writes to the same `tbot/data`/`tbot/storage` layout.

```bash
export TELEPORT_PROXY_SERVER=teleport.example.com:443
TBOT_TOKEN=<join-token> ./tbot/run.sh   # first run (or TBOT_TOKEN_FILE=/path/to/token)
./tbot/run.sh                           # every run after
```

The token goes in the environment or a file, never on the command line, where
`ps` would show it to every user on the host. The Docker stack reads the
proxy from `TELEPORT_PROXY_SERVER` in `.env`.

Either way this produces `tbot/data/ssh_config` (plus keys, certs,
`known_hosts`) and renews continuously. Point a host's `ssh.config_file` at
that path (`/tbot-data/ssh_config` from inside the `beacon` container,
`tbot/data/ssh_config` for a bare local run) and `ssh.address` at the
Teleport-qualified node name (`<node>.<your-cluster-domain>`).

`tbot/data/` and `tbot/storage/` are gitignored — they're private key
material, never committed.

Only run one tbot at a time against a given `./tbot/storage` — Teleport
tracks a strictly-increasing generation counter per identity specifically
to detect two processes renewing from the same stored credential (that
pattern is what a leaked/cloned credential looks like), and will lock the
bot out if it sees it. Switching from the bare-process run to the Docker
sidecar means stopping the host process first, not running both.

## Terminal link

An agent can carry a **Terminal** link (web page and app) that opens a browser
terminal on its host, run by someone else: Teleport's web UI, for one. Beacon
opens no shell of its own and grants nothing. It reaches hosts with one identity,
often as root, so a shell served by Beacon would be a root shell for the whole
fleet; who may log in, and as whom, stays with the terminal service.

- Set `BEACON_TERMINAL_URL` (it must be `https://`), for Teleport:
  `https://<proxy>/web/cluster/<cluster>/console/node/{node}/{login}`.
- Give each host its `terminal_node` (the Teleport node id, `tsh ls --format=json`,
  `metadata.name`). A host without one has no link.
- `{login}` is the agent's `desired.os_user`, else the host's SSH user.
- An operator sees the link on every agent that has one. A **member** sees it only
  where the agent's user is theirs alone: its own `os_user`, not `root`, not a
  container, and no other person's agent running as the same user. A shell as that
  user reads everything the agent can, API keys included.

The link is not access control. Each person needs a Teleport login of their own,
limited to their agent's user on their agent's host. For an owner of `alpha` on
`edge-01`:

```yaml
kind: role
version: v7
metadata:
  name: agent-owner-alpha
spec:
  allow:
    logins: ["alpha"]
    node_labels:
      hostname: edge-01
```

Then `tctl create -f role.yaml` and `tctl users add <name> --roles=agent-owner-alpha`
on the Teleport auth server. One role per host and user: a role's logins apply
to every node it matches.

## Authentication

Login against [Zitadel](https://zitadel.com) (or any OIDC provider) via
authorization code + PKCE — `backend/auth.py`. Optional: set nothing and
Beacon runs open, same as before this existed. Set `ZITADEL_ISSUER` and
`ZITADEL_CLIENT_ID` and every route except `/auth/*` requires a logged-in
session — a browser hitting `/` gets redirected to `/auth/login`, an
unauthenticated API call gets a clean 401. Set `BEACON_ALLOWED_EMAILS` to a
comma-separated exact email allowlist; it is required when OIDC is enabled and
accounts outside it are rejected at callback time. Authenticated browser mutations require a
same-origin `Origin`/`Referer` header; MCP bearer calls are exempt because they do not use
browser cookies. Sessions are Secure by default, expire after 8 hours, and `POST /auth/logout`
clears them. Set `BEACON_SESSION_HTTPS_ONLY=false` only for local HTTP development.

**Members (owners).** There is no list to configure: write a person's email as an
agent's **Owner** (Agents tab, Edit) and that person can log in, without
running the fleet. Their provider must say the email is verified
(`email_verified`). A member sees only the agents whose `owner` is their email
(case does not matter), in a trimmed form: no endpoint, desired config,
templates, hosts or caller lists. They can:

- see whether each of their agents answers over A2A, and its status;
- restart an agent's gateway (CL2: the same `confirm` step as for an operator);
- read its logs, only for agents an operator set **Owner may read its logs** on
  (`member_logs`): logs of a shared household agent hold other people's chats;
- work the board for their agents: cards assigned to one of them or made by
  them (a member can create a card, for one of their agents or for no agent),
  comments and state changes, handing cards only to their own agents, and the
  agent assigned hears about it as for any assignment;
- answer what their agents ask "a human" (decisions, reviews, approvals) and
  approvals about their agents. The host's address and SSH settings are left
  out of what they see.

Nothing else: no hosts, templates, policy, cron jobs, config, deploy,
enrollment, or any other person's agent (answered "no such agent", so which
agents exist stays unknown). `backend/members.py` holds the whole list of
routes a member may reach, and any route not on it is refused, so a new route
is closed to members until someone adds it there. Changing an agent's `owner`
or `member_logs` is an access change (human browser session only, never the
MCP token), and the login is checked on every request, so changing the owner of
a person's last agent, or taking an operator off the allowlist, ends that
session at once. A name that is not an email, such as `tom`, matches nobody, so
set each agent's owner to the person's email once. An email in both places is
an operator.

**Zitadel setup:**

1. Create a **Web** application, auth method **PKCE** (public client — no
   secret to manage or leak).
2. Redirect URI: `http://localhost:8642/auth/callback` for local testing;
   add your real domain's equivalent alongside it when you have one —
   Zitadel apps take multiple redirect URIs.
3. Copy the generated client ID into `.env` (see `.env.example`):

   ```bash
   ZITADEL_ISSUER=https://id.example.com
   ZITADEL_CLIENT_ID=<the generated numeric ID>
   BEACON_SESSION_SECRET=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")
   BEACON_ALLOWED_EMAILS=tom@example.com
   ```

**Behind a TLS-terminating reverse proxy** (nginx, Caddy, a load balancer),
set `BEACON_TRUSTED_PROXIES` in `.env` to the proxy's address (comma-separated).
uvicorn believes `X-Forwarded-Proto`/`X-Forwarded-For` only from those addresses
(the default is `127.0.0.1`). Without it the app sees plain HTTP, builds an
`http://` redirect URI, and login fails against the `https://` one registered
with Zitadel. Do not use `*` where clients can reach the port directly: they
could then claim any address or scheme.

The client ID isn't sensitive (PKCE public clients don't hold a secret) —
`BEACON_SESSION_SECRET` is what actually needs protecting, it signs the
session cookie. `.env` is gitignored; `docker-compose.yml` reads it
automatically.

Session is a signed cookie (Starlette's `SessionMiddleware`, `itsdangerous`)
holding `sub`/`email`/`name` from the verified ID token — no server-side
session store, no database. The GUI shows who's logged in top-right with a
logout link once `/auth/me` returns a user.

The MCP server has its own auth — see [MCP server](#mcp-server) — a static
`BEACON_MCP_TOKEN` rather than OIDC, since MCP clients are typically
configured with a fixed API key rather than walked through a browser login.

## App and notifications

The page installs as an app (a PWA) on a phone, a tablet or a desktop, and it
can send notifications. There is also a native app for iOS, iPadOS and macOS
([`apps/apple/`](apps/apple), not yet on TestFlight; the Mac one is built and
notarized by you); see
[Native app login](#native-app-login).

- **Install it.** iPhone and iPad (iOS 16.4 or later): open Beacon in Safari,
  tap Share, then Add to Home Screen, and open Beacon from the Home Screen.
  Mac Safari: File, then Add to Dock. Chrome and Edge: the install icon in the
  address bar.
- **Turn notifications on.** Log in, click **Notify me** in the header, and
  allow notifications. Beacon sends a test notification at once. If it does not
  arrive, the page shows what the push service answered. On iPhone and iPad the
  button works only in the Home Screen app.
- **What you get.** The notices that people get by email (see [Fleet
  board](#fleet-board) and [Self-healing and quiet
  agents](#self-healing-and-quiet-agents)): a workflow request that needs you, an agent that
  its host restarted or gave up on, an agent that went quiet or came back, and
  board cards that nobody moves. They go to the same people, at most 10 per
  hour to one person, and they need no mail server. A notification holds only
  the subject line, for example "alpha needs your answer". It never holds an
  agent's own text. A tap opens Beacon.

What it needs:

- **HTTPS with a certificate that the device trusts.** Service workers and push
  do not work without it. With a private CA, install its root certificate on
  each device. On iOS, also turn on full trust for it in Settings, General,
  About, Certificate Trust Settings.
- **Login (OIDC).** A notification goes to a person. In open mode there is
  nobody to send it to.
- **`BEACON_A2A_SECRET`.** Beacon derives the key that signs its pushes (VAPID)
  from it, so there is nothing new to configure. If you change the secret,
  every subscription stops, and people click **Notify me** again.
- **Outbound HTTPS from Beacon to the browsers' push services:**
  `web.push.apple.com`, `fcm.googleapis.com`,
  `updates.push.services.mozilla.com` and `*.notify.windows.com`. Beacon sends
  to these hosts only, whatever endpoint a browser gives it.

Notifications travel through the browser vendor's push service, so they arrive
wherever the device is. The device must reach Beacon only to open the page.
Each push is encrypted to the browser (RFC 8291), so the push service cannot
read it. The manifest, the service worker and the icons load without a
session: they contain nothing about the fleet.

### Badge and stuck cards

The app's icon shows what waits on you: pending requests you may answer, plus
conversations with unread messages from your agents (`GET /api/app/badge`; each
push carries the number, and the app asks again when opened). Answering in the
web page changes the number at the next notice or when the app is opened.

A card is shown as **stuck** (web and app) once reminders did not move it, or
only a person can, until anything about it changes. It is a flag, not a state, and
the board lists stuck cards first. Nobody is emailed or pushed about a stuck card;
the reason is in the card's history. (An older Beacon sent a "cards not moving"
notification; the app still opens the board on one.)

### Tones

In the app's Settings each device picks a tone for requests, for urgent notices
and for chat messages: the system's, none, one of five the app ships, or a file of
your own (imported on that device, at most 30 s; Beacon never sees it)
(`PUT /api/app/devices/self/sounds`; Beacon names the tone in each push). Web
Push has no choice of sound.

### Message text in chat notifications

A chat notification says who wrote, not what. A phone may ask for the words:
**Settings, Show message text** in the app, off by default. The app then makes a
key for that phone and gives it to Beacon
(`PUT /api/app/devices/self/preview`), and each chat notification to it carries
the first 200 characters, AES-256-GCM encrypted, which the app's notification
extension opens on the phone. Apple carries them but cannot read them. Whether a
locked screen shows them is iOS's setting (Settings, Notifications, Show
Previews). A streamed answer is waited for until it stops growing, at most 45
seconds. Requests and other notices never carry text, and Web Push does not
either.

### Native app login

The app for iOS, iPadOS and macOS lives in [`apps/apple/`](apps/apple)
([plan](docs/ios-app-plan.md)): requests you can answer (with lock-screen Approve
and Reject up to CL3), chat with your agents, agents with their state, logs,
restart and secrets, the board, and projects (read, pause, resume, status). On a
Mac it also sits in the menu bar, where held commands and questions can be
answered. For an operator, the Agents tab also has the fleet inventory (a switch above the list): the same
rows and details as the web page's Fleet tab, read only.
Setup, running it on a device and TestFlight are in
[`apps/apple/TESTFLIGHT.md`](apps/apple/TESTFLIGHT.md). It does not keep a
browser session. It logs in once and Beacon gives the device a token of its own.

- **Setup.** In Zitadel, add a second application to Beacon's project: type
  Native, PKCE, redirect URI `<the app's bundle id>:/oauth/callback`, with user
  info in the ID token. Set its client ID as `ZITADEL_APP_CLIENT_ID`. OIDC login
  must be on too. The app asks `GET /auth/app/config` for the rest, so a person
  types only Beacon's URL.
- **The login.** The device makes a key in its Secure Enclave that works only
  after Face ID. The app logs in with Zitadel (the ID token's nonce is the hash
  of that key) and sends the ID token, the public key and a signature by the key
  to `POST /auth/app/login`. Beacon admits the person by the same rules as the
  page (operators, and members with a verified email) and answers with a token
  (`bk_app_…`), shown once and kept only as a hash.
- **The token.** It counts as that person, with the role read from the email on
  every request, as for a session. It ends after 30 days without use, and a
  person may have 10 devices. People see and log out their devices under
  **App devices** on the Agents tab; an operator sees and logs out anyone's.
- **CL4 and CL5 need Face ID.** The token alone counts as a person up to CL3,
  so a lock-screen Approve can work. A CL4/CL5 answer or action must also carry
  `X-Beacon-Signed-At` (Unix seconds) and `X-Beacon-Signature`: an ECDSA
  P-256/SHA-256 signature (DER, base64) by the device key over
  `beacon-app-v1\n<METHOD>\n<path with query>\n<signed-at>\n<hex sha256 of the body>`.
  The time must be within 2 minutes of Beacon's clock and later than the
  device's last signature, so each signature works once.
  [`apps/contract/signature-v1.json`](apps/contract/signature-v1.json) is a test
  vector for both sides.
- **What is recorded.** Actions from the app are recorded under the person,
  with `via` = `app` in the audit log.
- **Notifications (APNs).** The app sends its APNs token to
  `PUT /api/app/devices/self/apns` at each launch. Beacon then sends the app
  the same notices as the browsers get, through Apple's push service, holding
  only the subject line. Browsers and the app share one limit of 10 per hour to
  a person. A workflow request also carries its ids and a category, which
  chooses the actions the notification shows:

  | Category | When | Actions |
  |---|---|---|
  | `WF_APPROVE` | approval or review, CL3 and below | Approve, Reject (on the lock screen, after unlocking), Open |
  | `WF_HUMAN` | any request at CL4 or CL5 | opens the app, where Face ID signs the answer |
  | `WF_OPEN` | decision, question, handoff | opens the app |

  CL4/CL5 and urgent requests are Time Sensitive (they break through Focus).
  To turn it on, set the four `BEACON_APNS_*` settings in `.env` (see
  `.env.example`) from your Apple Developer account, and let Beacon reach
  `api.push.apple.com:443`. Without them the app works, without notifications.

## MCP server

`mcp/server.py` exposes the fleet over the [Model Context Protocol](https://modelcontextprotocol.io)
— a thin client of Beacon's own HTTP API, same contract the web GUI uses.
Runs as its own service (`docker compose up` starts it on `:8643`, endpoint
`/mcp`, streamable-http transport).

Two clearances, matching the API's own read/write split:

- **Read-only** (`list_hosts`, `list_agents`, `get_agent`, `get_status`,
  `get_logs`, `reconcile_check`, `config_diff`, `list_plugins`,
  `list_templates`, `get_template`) — unrestricted. An agent asking "what's
  broken" is exactly what Beacon is for.
- **Mutating** (`deploy`, `apply_fix`, `push_config`, `apply_template`,
  `decommission`, `restart`, `update_plugin`, `update_agent`) — each takes a
  `confirm: bool = False` parameter and passes it on to the API, whose
  confirm gate decides. Called without it, the API describes what would run
  and nothing runs — unless yolo mode covers the agent (its owner said yes in
  advance; see Yolo mode), in which case the action runs anyway. Only
  `confirm=true` runs anything else. This is on top of whatever confirmation UI
  the MCP client itself provides (tools are also annotated `destructiveHint=true`
  for clients that read that) — a misread instruction here is a much worse failure
  mode than a misclick, so it gets two independent gates, not one.

Point any MCP client at `http://localhost:8643/mcp` (or `http://mcp:8643/mcp`
from inside the compose network). `BEACON_URL` env var controls which
Beacon instance it talks to (defaults to `http://beacon:8642`, the compose
service name).

**Auth**: set `BEACON_MCP_TOKEN` (see `.env.example`) and every request to
the MCP server needs `Authorization: Bearer <token>` — a static shared
secret, not OIDC, since MCP clients are typically configured with a fixed
API key rather than walked through a browser login. Unset, MCP runs open,
same convention as everything else here. The same token doubles as MCP's
own credential when it calls *Beacon's* API on your behalf: once
`ZITADEL_ISSUER`/`ZITADEL_CLIENT_ID` are set, Beacon requires a session for
everything, and a service has no browser to complete a PKCE redirect with —
`Authorization: Bearer <BEACON_MCP_TOKEN>` is accepted by Beacon's own
auth middleware as an alternative to a session cookie, scoped to exactly
this one credential.

## API reference

| Method | Path | Purpose |
|---|---|---|
| `GET`/`PUT`/`DELETE` | `/api/hosts/{id}` | Host CRUD |
| `GET`/`PUT`/`DELETE` | `/api/agents/{id}` | Agent CRUD (`GET` also returns `effective_desired`, the template-merged view, and `chat_open`, the settings its host last reported as opening its chat to anyone — `null` if never reported) |
| `GET` | `/api/agents/registry` | Who can be called, and the capabilities each declares. No endpoints, no key names |
| `POST` | `/api/agents/{id}/call` | Send one A2A message to a registered agent (`{"message": "...", "context_id": "..."}`) — see [Agent bus](#agent-bus) |
| `GET` | `/api/templates` | List templates, each with the agent ids using it |
| `GET` | `/api/templates/{name}` | One template's content + its `used_by` agents |
| `POST` | `/api/templates/{name}/apply` | Add a template to agents (`{"agent_ids": [...], "confirm": true}`) — CL2 |
| `GET` | `/api/agents/{id}/status` | Live status |
| `GET` | `/api/agents/{id}/logs?lines=N` | Log tail |
| `GET` | `/api/inventory` | Every agent with its host's last report, the report's age and why it needs attention. See [Fleet inventory](#fleet-inventory) |
| `GET` | `/api/agents/{id}/inventory/changes?limit=N` | What changed in an agent's reports, newest first |
| `POST` | `/mesh/{id}/inventory` | The host sync's report, at most 64 KB; the agent's own pull token only |
| `GET` | `/healthz/tick` | No login needed. 200 while the scheduler tick runs and completes, 503 otherwise. See [Cron jobs](#cron-jobs) |
| `GET` | `/api/version` | Running Beacon version (shown in the page header), and `api`: a number that changes only when a change breaks the native app |
| `GET` | `/auth/app/config` | No login needed. What the native app needs to log in: `issuer`, `client_id`, `api`. 404 without `ZITADEL_APP_CLIENT_ID` |
| `POST` | `/auth/app/login` | No login needed. `{id_token, public_key, name, signature, presence_key?}` from the app (`presence_key`: the key that opens chat silently); answers `{token, device_id, email, name, role, idle_days}`. See [Native app login](#native-app-login) |
| `GET` | `/api/app/devices` | Devices logged in through the app: your own, or everyone's for an operator. `current` marks the one asking |
| `PUT` | `/api/app/devices/self/apns` | The app's APNs token: `{token, env}`, `env` being `sandbox` (a build from Xcode) or `production` (TestFlight). App devices only |
| `DELETE` | `/api/app/devices/{id}` | Log a device out: your own (the app's logout), or anyone's for an operator |
| `GET` | `/api/clearances` | Clearance registry — every gated capability, its clearance, and why |
| `GET` | `/api/roles` | The declared [agent classes](#projects), what each is for and whom of it you may ask |
| `GET`/`POST` | `/api/projects` | List (`include_closed=true` for done and abandoned) or start a [project](#projects): `{name, goal, done_when, owner?, links?, confirm_new?}`, or an activity: `{name, goal, kind: "activity", owner?, ...}` without `done_when` |
| `GET`/`PATCH` | `/api/projects/{id}` | One project with its history and cards; change `name`, `goal`, `done_when`, `owner`, `state`, `status`, `links`, `kind`, with a `note` |
| `POST` | `/api/projects/{id}/comments` | Comment (`{"text": "..."}`); from a person who steers it, a steering note |
| `POST` | `/api/projects/{id}/merge` | Fold it into another (`{"into": id}`): a person who steers both |
| `POST`/`PATCH` | `/api/projects/{id}/milestones[/{mid}]` | Add a milestone (`{title, done_when, due?}`); change, close (`state: done` with `evidence_links` or `no_evidence_because`), reopen or `remove` it |
| `POST` | `/api/agents/{id}/deploy?confirm=true` | Install/bring up (streamed) — CL3 |
| `GET`/`POST` | `/api/agents/{id}/reconcile` | Diagnose / apply one fix (`{"fix": "...", "confirm": true}`) — apply is CL2 |
| `GET`/`POST` | `/api/agents/{id}/config-diff?confirm=true` | Compare / push desired config — push is CL3 |
| `GET` | `/api/agents/{id}/plugins` | List installed plugins (name, version, status, source) |
| `POST` | `/api/agents/{id}/plugins/{name}/update?confirm=true` | Update one plugin (git pull) — CL3 |
| `POST` | `/api/agents/{id}/restart?confirm=true` | Restart the gateway — CL2 |
| `POST` | `/api/agents/{id}/restart-agent?confirm=true` | Hard-restart the container or systemd unit — CL3 |
| `POST` | `/api/agents/{id}/enroll` | One-time enrollment command for an existing agent (`{"docker": "...", "schedule": true, "confirm": true}`) — CL4, human session only |
| `GET` | `/api/agents/{id}/onboarding` | The enrollment checklist: command run, first sync, schedule, A2A, chat status |
| `GET` | `/enroll/{code}` | The install script for a valid code, once. No session: the code is the credential |
| `POST` | `/api/agents/{id}/update?confirm=true` | `hermes update` on the shared install (streamed) — CL4 |
| `POST` | `/api/agents/{id}/decommission` | Tear down (`{"purge": bool, "remove_user": bool, "confirm": true}`, streamed) — CL4, CL5 if purge/remove_user |
| `GET`/`PUT`/`DELETE` | `/api/cron-jobs/{id}` | Cron job CRUD |
| `GET` | `/api/cron-jobs` | List cron jobs |
| `GET` | `/api/push` | The key a browser subscribes with (`null` when Beacon cannot push) |
| `POST`/`DELETE` | `/api/push` | Turn notifications on or off for this browser: the browser's `PushSubscription` as JSON, or `{"endpoint": "..."}` to delete. A new browser gets a test notice, and the answer holds the push service's status. Logged-in people only |

Every row above marked with a clearance requires `confirm=true` (query param, or
a `confirm` field alongside an existing JSON body) — omit it and you get a
200 describing the action instead of it running. See [Autonomy
clearances](#autonomy-clearances).

Scheduled cron runs are an exception: they do not use the `confirm=true` gate
because the jobs are pre-authorized fleet records, persisted ahead of time and
reviewed like any other fleet record. They are limited to a fixed set of v1
actions (`restart`, `status`, `push_config`) to keep the blast radius bounded.
Running a job by hand (**Run now**, `POST /api/cron-jobs/{id}/run`) is not
scheduled, so it needs `confirm=true` as its action does.

## Audit log

Every action that passes the confirm gate (`confirm=true`, CL2 and up) writes
a row to the `host_actions` table of the operational store: when, who (the
person's email, or `beacon` for the MCP token, an agent's token, or open mode),
how they were authenticated (`session`, `mcp`, `agent`, `open`, or `yolo` when yolo mode said yes), the capability
and clearance, the target agent or template, what the gate said it would do, and the
outcome. The row is written when the action is allowed to run, as `requested`;
the streamed operations (deploy, update, config push, decommission) then record
`succeeded`, `failed`, `did not finish` or `interrupted`. For the others,
`requested` is all Beacon knows.

`GET /api/audit?limit=100&target=<agent>&actor=<email>` returns it newest first.
It is not on a member's route list, so only operators and the MCP token can read
it. Rows are never changed except for their outcome.

The cron runner records its runs itself, scheduled or by hand: one row
per target agent for the actions that would need `confirm` (`restart`,
`push_config`; not `status`), with `succeeded`, `failed` or `did not finish`
(timed out). Runs by the scheduler tick have `via` = `scheduler` and the actor
`beacon`; **Run now** has the person's own.

## Limitations

- **One driver.** Hermes is the only agent type implemented. The driver
  interface is designed to support others; nothing has exercised that yet.
- **Workflow governance is scoped to the web-first request layer.** Typed
  decision/review/approval requests and their response history are stored in
  the operational SQLite database. CL3 `push_config` requires an approved
  review bound to the exact plan revision/hash; CL4/CL5 workflow responses still
  require a human browser session. This is not a complete audit ledger for all
  Beacon operations.
- **A partial audit trail.** Fleet changes keep who made them (`fleet_history`),
  and every action that passes the confirm gate (CL2 and up: deploy, push,
  restart, decommission, templates, ...) is recorded with who, how they were
  authenticated, when, what, and, for the streamed operations, how it ended
  (see [Audit log](#audit-log)), and so are cron job runs. Not recorded: reads,
  and what an agent does on its own. There is no alerting on it. Every logged-in
  operator still has full deploy/config/decommission power.
- **macOS and Docker are mostly read-only.** Beacon reads agents there, but supports few actions (see
  [Where an agent runs](#where-an-agent-runs)). For Docker it checks the container, not the gateway inside it.
- **Mostly pull-based.** Status and Reconcile run when requested. What happens
  on its own rides on agents' syncs (self-healing on each host, the mailbox) and
  on the scheduler tick (expiry, reminders, quiet agents). Without a tick, and
  with no agent syncing, nothing notices.
- **`ssh.config_file` paths are absolute and machine-specific** — see
  [Teleport / tbot](#teleport--tbot).

See [ROADMAP.md](ROADMAP.md) for what's planned to close these.

## Cron jobs

Schedule Beacon-native actions against agents using `fleet/cron_jobs/*.yaml`.
There is no background scheduler inside Beacon; the web API only manages the
records. Execution is triggered externally once per minute:

```bash
.venv/bin/python -m backend.scheduler tick
```

List jobs and whether each is due right now:

```bash
.venv/bin/python -m backend.scheduler list
```

**Watch the tick.** `GET /healthz/tick` needs no login and answers 200
`{"ok": true}` while a tick finished all its work in the last 10 minutes, and
503 otherwise: the tick is not running, or a part of it keeps failing (it says
which on stderr). Point an outside monitor at it, so that you hear when the
tick, or Beacon itself, stops. A failed cron job does not turn it to 503; see
the job's last run. Run the tick where it shares Beacon's state directory.

Dry-run a tick to see what would execute without touching any host:

```bash
.venv/bin/python -m backend.scheduler tick --dry-run
```

Use the API (or edit YAML directly) to create a job:

```bash
curl -X PUT http://localhost:8642/api/cron-jobs/nightly-restart \
  -H 'Content-Type: application/json' \
  -d '{
    "id": "nightly-restart",
    "enabled": true,
    "schedule": "0 2 * * *",
    "command": {"action": "restart"},
    "target_agent_ids": ["edge-01-primary"]
  }'
```

A job's last-run status and output are persisted back to its record, so
`GET /api/cron-jobs/{id}` and the scheduler list show history.

### Deployment hook examples

macOS launchd (run once per minute, UTC):

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
  <dict>
    <key>Label</key>
    <string>net.cqre.beacon.cron</string>
    <key>StartInterval</key>
    <integer>60</integer>
    <key>ProgramArguments</key>
    <array>
      <string>/path/to/beacon/.venv/bin/python</string>
      <string>-m</string>
      <string>backend.scheduler</string>
      <string>tick</string>
      <string>--utc</string>
    </array>
    <key>WorkingDirectory</key>
    <string>/path/to/beacon</string>
  </dict>
</plist>
```

Linux systemd timer (`beacon-cron.service` + `beacon-cron.timer`):

```ini
# /etc/systemd/system/beacon-cron.service
[Unit]
Description=Beacon fleet cron tick

[Service]
Type=oneshot
WorkingDirectory=/path/to/beacon
ExecStart=/path/to/beacon/.venv/bin/python -m backend.scheduler tick --utc
```

```ini
# /etc/systemd/system/beacon-cron.timer
[Unit]
Description=Run Beacon fleet cron every minute

[Timer]
OnCalendar=*-*-* *:*:00
AccuracySec=1s

[Install]
WantedBy=timers.target
```

## Testing

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest -q
```

No real SSH, no real store: `tests/conftest.py`
points the store at a throwaway directory per test and swaps
`backend/drivers/hermes.py`'s `ssh` module for a fake that records the
command it was asked to run and hands back a canned result. That's enough
to catch the class of bug this project has actually shipped — a timeout too
short, a wrong command string, a validation gap — without needing a real
host. Runs in CI (`.github/workflows/ci.yml`) on every push, alongside a
build of all three Docker images.

## Project layout

```
backend/
  app.py          FastAPI routes
  auth.py         Zitadel OIDC login (PKCE) + the auth-gating middleware
  clearances.py        capability -> autonomy clearance registry
  store.py        the fleet in the operational store (hosts, agents, templates, cron, policy) + history
  db.py           backup and restore of the database (`python -m backend.db`)
  fleet.py        YAML import/export and the first-start import (`python -m backend.fleet`)
  ssh.py          the one place that shells out to `ssh`
  schemas.py      Host/Agent pydantic models
  templates.py    config templates: load, validate, deep-merge under `desired`
  push.py         Web Push to people's browsers (encryption, VAPID, subscriptions)
  inventory.py    what each host's sync reports it runs: latest report, changes, needs attention
  asks.py         questions between agents that wait for an answer: reminders, then stop waiting, then people
  app_devices.py  native app login: device tokens, Face ID signatures for CL4/CL5
  apns.py         notifications to the native app through Apple's push service
  drivers/
    hermes.py     the only driver so far
fleet/            the YAML form of the fleet, for import and export (real files gitignored)
  hosts.yaml.example
frontend/
  index.html, *.js (app.js first), styles.css   no build step
  manifest.json, sw.js, icons      what installs the page as an app and shows notifications
tbot/
  Dockerfile      the tbot sidecar image
  run.sh          starts tbot as a bare host process (local dev)
mcp/
  server.py       MCP server — a client of Beacon's own HTTP API
  Dockerfile
tests/            pytest — see Testing below
.github/workflows/ci.yml
.env.example      Zitadel issuer/client ID/session secret template
requirements-dev.txt
pytest.ini
Dockerfile        the beacon image
docker-compose.yml
```
