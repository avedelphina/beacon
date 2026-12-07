# Roadmap

Beacon is a local-first fleet control plane for agent runtimes.

The short version is **“Intune for agents”**: declarative desired state,
fleet inventory, drift detection, controlled remediation, rollout rings, and
evidence. The important qualification is that Beacon is not an enterprise
MDM clone. It must remain useful as a standalone tool for one person running a
small fleet, while also integrating cleanly with an ecosystem such as DEEP,
Gitea, Borg, Teleport, and Hermes.

Beacon is public software. The core must not assume CQRE, OCEAN, Hermes, a
particular identity provider, Borg, or a particular Git forge. Those are
adapters and integrations. The standalone path must work with local YAML,
SSH, ordinary Git, local backups, and a browser. The ecosystem path adds
Gitea, Teleport, Borg, OIDC, Mantis/Paperclip, and fleet-wide policy without
changing the core operating model.

## Operating model

Beacon observes three related states:

1. **Desired state** — what the fleet records declare.
2. **Observed state** — what a host currently reports when Beacon polls it.
3. **Runtime state** — what service, gateway, process, or agent is actually
   running and using.

These states must not be collapsed into one file or one status value.

- The fleet store is the declarative source of truth. Since 0.24.0 it is
  SQLite with a history of every change; YAML import and export give Git
  review, backups, and a way to move a fleet between instances.
- Beacon's operational store records observations, actions, approvals, and
  evidence; it must not rewrite desired records with runtime churn.
- The host remains authoritative for local runtime facts.
- Borg or another backup system remains authoritative for recoverable data.
- Beacon verifies and links evidence from those systems; it does not replace
  them.

The governing loop is:

```text
observe -> compare -> plan -> approve when needed -> snapshot -> apply
-> verify -> record evidence
```

Automation should be deterministic and typed. Agents and operators retain
judgment within their declared authority. Beacon must never become an
arbitrary remote shell with a dashboard attached.

## Priority track — the management plane

**Goal:** routine fleet work needs no SSH session. Beacon began as a management plane, and the
releases up to 0.57 were mostly about communication and coordination. This track finishes the
management plane. Then Beacon runs for a month with fixes only, and what that month shows decides
what comes next, 1.0 included. Agreed 2026-12-01.

**Principles**

- **Observe first.** New actions on hosts wait until Beacon shows the whole fleet (the gate after
  0.60). An action on a fleet you cannot see is a guess.
- **Unknown is an answer.** Beacon reports what it checked. A check that could not run, or is too
  old, reads `unknown` or `stale`, never healthy, stopped or not installed.
- **Refuse rather than guess.** Where Beacon does not support an action, it refuses before it
  changes anything, and says what to use instead.
- **One approval for the whole change.** A person approves one exact change to one exact list of
  agents, not each agent in turn. If either changes, the approval no longer counts.
- **Drift is shown, not reverted.** An automatic revert during an incident destroys evidence.

### Observation

**0.58 — correct readings** (released as 0.58.0 and 0.58.1)

- Status, logs, Reconcile, config and plugins are read from where the agent runs: a systemd user
  service, launchd on a Mac, or a Docker container.
- A profile served by another agent's gateway (`reach.via`) has no service of its own. Beacon says
  so, and never offers to start a second gateway for it.
- If the service manager gives no answer, the state is `unknown`.
- Actions Beacon does not support on Docker, macOS or served profiles are refused. A Reconcile fix
  runs only if Reconcile offers it at that moment.
- The quiet-agent check also runs on the scheduler tick, so it works when no agent syncs. An outside
  monitor can watch the tick. A Beacon outage must not make every agent look quiet.
- The scheduler's own runs are in the audit log.
- Not done in Beacon: keeping chat and A2A up when Hermes refuses the restart after a chat plugin
  update. The refused restart turned out not to be the cause. A Hermes bug stops platforms that are
  set only in `.env` when `config.yaml` or `.env` changes
  ([hermes-agent#162458](https://github.com/NousResearch/hermes-agent/issues/162458)). A gateway
  restart brings them back.

**0.59 — fleet inventory** (released as 0.59.0)

- Each host's sync reports to Beacon: Hermes version and commit, how the agent runs, service state,
  plugins, free disk space and memory. This works without SSH.
- Beacon keeps the latest report with its age, and every change. Reports have a size limit.
- A profile behind a shared gateway is reported through the sync of the agent that serves it. An
  agent with no reporter is listed as not reporting.
- A fleet page shows every agent, with a "needs attention" view.

**0.60 — drift, history and alerts** (released as 0.60.0)

- **Hermes version:** the fleet record sets the version (a commit) for each agent, usually through a
  template, with exceptions per agent. An owner may still update by hand; Beacon shows the difference.
- **Configuration:** the host compares its own configuration with the desired one. It sends setting
  names and whether each matches, never live values.
- **Backups:** the age of the last local and off-host backup. Without evidence, the age is unknown.
- Each agent has a history of changes. Operators are told about drift, stale reports, low disk space
  and old backups, once per change.
- Backup and restore commands for Beacon's own database, with a schema version, so that an older
  Beacon refuses a database it does not support. They change no agent host, so they need not wait
  for the gate.

**Gate before any new action:** for a week, every agent has a current report or a stated reason why
not. Every difference found by hand between Beacon and a host is explained or fixed. A stopped sync
shows as stale.

### Actions

The numbers below name the steps of this plan, in order. They are not promised release numbers:
0.61.0 was released for app and chat work while the gate runs, and fixes and app work may take
other versions between these steps. Each step is released under the next free version, and the
changelog says which step it is.

**0.61 — jobs and agent backups**

- A long operation is a job on the host. It survives a closed page and a Beacon restart, and Beacon
  finds out how it ended.
- Snapshot and restore with Hermes's own backup commands, with a restore that has been tested.
  Snapshots hold secrets, so they never pass through Beacon. Off-host copies stay with Borg, restic
  or another backup system.
- Purge needs a recent off-host backup, or an explicit override by a person.

**0.62 — safe changes to one agent**

- Deploy and update install the version in the record, in one standard layout. Where Beacon manages
  Docker or macOS agents, they get the same steps.
- Every update and config push follows the same steps: check, snapshot, apply, restart, verify. It
  succeeds only when the running agent reports the expected version or configuration.
- A failed update restores code and data together. Beacon does this by itself only if the agent has
  taken no new work since the snapshot. Otherwise a person decides, because a restore would lose
  that work.
- A change to a shared install lists every agent it affects before it is approved.

**0.63 — fleet rollouts**

- Roll out a version or a configuration by tag or selection: a test agent, then small batches. The
  rollout stops at the first failure, and Beacon keeps the result for each agent.

**Acceptance:** one approval rolls out a new Hermes version, and Beacon shows it running on every
agent in the list. A failed update on a test agent stops the rollout, and that agent returns to its
earlier version with its data.

### Incus (under evaluation)

Incus containers are being evaluated as a way to deploy agents. Nothing is decided, and Beacon gets
no Incus driver before that.

- **A system container is a host.** It runs its own systemd, so it should work as an ordinary Linux
  host: its own host record, SSH into the instance or no SSH, and the sync inside it. This has not
  been tested. Incus application (OCI) containers do not normally run systemd, and are a separate
  case.
- **To check:** whether a systemd user service and lingering work in an unprivileged container;
  whether A2A and the sync get through its network; whether memory and disk readings show the
  instance's limits or those of the machine; and how instances are created, updated and backed up.
- **Snapshots** could replace part of the snapshot and rollback steps in 0.61 and 0.62. First check
  that a restored snapshot leaves a working agent, and what happens to messages received since.
  Snapshots in the same storage pool are not off-host backups.
- **Access:** full access to the Incus API is equivalent to root on the machine. Beacon does not get
  it. If Beacon ever needs instance state, the choice is between a restricted project and a report
  from the machine, as narrow as possible. Creating instances stays outside Beacon until then.

**Evaluation result:** one disposable agent in an Incus system container, observed by 0.58 to 0.60
with no Incus code in Beacon, and a written list of what that cannot show.

### The month

It starts when 0.63 is deployed. Only fixes are released, for chat, the board and the apps too.

- **Use it:** roll out one Hermes update and one configuration change across the fleet. Deploy, back
  up, restore and decommission a disposable agent.
- **Break it, on that agent:** a failed update with rollback, an interrupted job, drift, and a
  stopped sync. Beacon must report each one correctly.
- **Log every SSH session for fleet work, and why it was needed.** Each is a gap in Beacon or a
  deliberate exception.

A serious fix to how Beacon updates or restores agents restarts the month, and the affected tests
are repeated.

### Left out

Probe packs, event collectors, a new role system, ownership rules for each setting, maintenance
windows, automatic drift fixes and a second driver. One is added only if the month shows that it is
needed. These were the bulk of the earlier "Horizons" in this file; their text is in its Git history.

## Agent communication (delivered)

**Goal:** agents across the fleet talk to each other: ad hoc, in long
threads, and around shared tasks. They use an open standard, not a Beacon
protocol, and Beacon does not become a single point of failure for them.

Principles:

- **A2A v1.0 is the wire format.** Hermes is the first agent type, not the
  only one. Any A2A agent can join. MCP clients, such as Claude, reach
  agents through Beacon.
- **Tailscale-style coordination.** Beacon decides who peers with whom and
  hands out tokens. Agents on one declared network call each other
  directly. Beacon is never a required hop between agents that can reach
  each other. If Beacon is down, every agent keeps its last config.
- **Resilience before compliance.** Direct traffic is not logged centrally.
  Anything that needs a central record, such as the relay or the board, is
  added on top of the direct path and never replaces it.
- **No network or identity dependency in the core.** Endpoints are URLs,
  and networks are labels. Tailscale, Teleport, and step-ca are deployment
  choices, not requirements.

Delivered in 0.10.0:

- The agent bus: `POST /api/agents/{id}/call` and the MCP tool
  `call_agent`, with threads through `context_id`.
- The A2A mesh: pairwise derived tokens, and pull distribution through
  `GET /mesh/{agent}` and a host-side sync. Only inbound changes cause a
  gateway restart, and that restart waits for running turns.
- Agents in Docker: `reach.bind`, `install --docker`, and a container
  restart instead of a gateway restart.

Delivered in 0.11.0:

- The operational store, SQLite at `state/beacon.db`.
- The mailbox at `/a2a/{agent}`: relay within one network, and
  store-and-forward (C2). Delivery happens on the recipient's next config
  pull. The reply returns to the sender as a new message.
- A movable Beacon: agents follow the URL that Beacon announces.

Delivered in 0.12.0:

- The fleet board (C3): cards with history, the Board tab, `/board/mcp`
  for agents (opt-in per agent), and assignment notices through the
  mailbox.

Delivered in 0.13.0:

- Access policy (C4): `reach.callers`, enforced on direct calls, the
  mailbox, and board assignments.

Delivered in 0.14.0:

- Relay across networks (C1) and pull delivery: agents that Beacon cannot
  reach still get held messages and late replies.
- Restart requests survive Hermes 0.22's refusal while sessions are live.

Delivered in 0.22.0, which completes this track:

- Chat exposure (C4): the host sync reports a chat open to anyone, and
  Beacon withholds the board from that agent on its own.
- TLS beyond an overlay network (C5), and hosts without SSH for agents that
  Beacon only talks to.

The items, in the order they were built:

### C1 — Relay through Beacon (delivered)

Some agents cannot reach each other directly: an agent on another network,
behind NAT, or on a laptop away from the tailnet. For them, Beacon serves
one A2A endpoint per agent (`/a2a/{agent}`) and forwards each call to the
target. A peer outside the target's network gets the relay URL in its peer
list instead of the direct URL.

Delivered:

- Every agent accepts callers from every network, subject to
  `reach.callers`.
- An agent on another network, or on none, gets a plain-name peer entry
  that points at the relay.

- Pull delivery: an agent's own sync delivers its held messages locally,
  so agents that Beacon cannot reach still get voicemail and late replies.

**Acceptance:** an agent on a second network calls a tailnet agent by name.
With Beacon down, pairs on the tailnet are not affected.

### C2 — Store-and-forward (delivered)

When the target is offline, the relay accepts the task, stores it in the
operational store, and delivers it when the target is back. Retries are
bounded, and each task has an explicit expiry. The caller gets a task ID.
Hermes's A2A tools cannot poll a task, so instead of polling or push
notifications, the reply returns to the caller as a new message.

**Acceptance:** a message to a stopped agent is delivered after the agent
restarts, or it expires and the expiry is visible.

### C3 — Fleet board (delivered)

Hermes Kanban stops at the host boundary. A2A also caps one thread at 20
turns (5 by default). Long-running work therefore needs a durable card with
a title, an assignee, a state, a project, and the A2A `contextId`s worked
under it. Agents read and update cards through MCP or A2A. People see a
board view in the UI. Mantis stays the place for documentation, not for
day-to-day coordination.

**Acceptance:** a task that one agent hands to an agent on another host is
visible with its state and thread history, without reading any agent's
logs.

### C4 — Access policy (delivered)

Today every agent on a network may call every other agent on it.

- Add who-may-call-whom, as an allowlist per agent or per group, to the
  peer config that Beacon distributes.
- Give agents scoped Beacon credentials instead of the shared MCP bearer
  (status below).
- Treat chat-platform exposure as policy. Turn on the `a2a` toolset on a
  chat platform only where that platform accepts known users only.
  Otherwise an open chat bot becomes a way around another agent's
  allowlist.

**Acceptance:** the target refuses an agent that is not on its allowlist,
and the refusal is visible.

Status:

- **Who-may-call-whom: delivered**, as a per-agent allowlist
  (`reach.callers`). It applies to direct calls, the mailbox, and board
  assignments.
- **Groups: delivered as tags.** `fleet/policy.yaml` holds Tailscale-style
  rules over agent ids and tags, with deny rules, wildcards, and a
  Beacon-only default.
- **Scoped credentials: in effect.** Agents hold only their own derived
  tokens for `/mesh`, `/a2a`, and `/board`, never the shared MCP bearer.
  The bearer remains the operators' credential.
- **Chat exposure: delivered.** Board tools stay opt-in (`reach.board`).
  In addition, the host sync reports the settings that open the agent's
  chat to anyone, and Beacon withholds the board while any is on. The
  `a2a` toolset on an open chat platform is still the operator's call:
  Beacon does not see per-platform toolsets yet.

### C5 — Transport security beyond an overlay network (delivered)

Hermes A2A has no native TLS. On a network that does not encrypt traffic,
terminate TLS on each host and use `https://` endpoints. Any CA works;
step-ca is a good fit. Mutual TLS waits until Hermes supports client
certificates.

**Acceptance:** two agents on a plain LAN talk over TLS, with certificates
from the operator's CA.

Delivered as a recipe, not as code on the agents' hosts: a terminator per
host, `https://` endpoints, the CA in each host's trust store (Hermes
verifies with the platform store), and `BEACON_CA_FILE` for Beacon's own
calls. Beacon does not install or manage terminators.

Related work:

- Replace the expired Teleport machine identity with plain SSH or with
  step-ca SSH certificates. This is an operator step: OpenSSH loads
  `<key>-cert.pub` and `@cert-authority` known-hosts lines with no Beacon
  change.
- Allow hosts without SSH settings, for agents that Beacon only talks to
  (delivered in 0.22.0).

## App track

1. **PWA with notifications (delivered in 0.29.0).** The page installs as an
   app, and the notices that people get by email also come as Web Push.
2. **Native iOS, iPadOS and macOS app.** *(Built, not yet on TestFlight:
   `apps/apple/`.)* It adds actions on the notification
   itself (Approve on the lock screen, which Safari's Web Push cannot do) and
   Face ID before an approval. Prerequisites:
   - an Apple Developer Program membership, for APNs and TestFlight;
   - login without a browser cookie: a Zitadel native client (PKCE through
     `ASWebAuthenticationSession`) whose ID token Beacon exchanges once for a
     device token of its own, with the role read on every request as for
     sessions, and CL4/CL5 signed by a Face ID-gated device key *(delivered:
     `backend/app_devices.py`)*;
   - the app's login counts as a human, as a browser session does (decided
     2026-11-07): it answers workflow requests, CL4/CL5 ones included, and runs
     CL4/CL5 actions directly (policy, access, enrollment, decommission).
     `_workflow_human` and `_require_human_session` must accept that login
     and never the MCP token or an agent's token *(delivered)*;
   - an APNs sender (HTTP/2 with token auth) next to `backend/push.py`;
   - a stable API contract that the app can check with `/api/version`
     *(delivered: its `api` number)*.

   The plan, with the decisions taken: [docs/ios-app-plan.md](docs/ios-app-plan.md).

## Board and workflow — blocked work and asking for help

**Goal:** a card that is blocked says why, and someone is working on the reason.
Agents try to resolve their own blockers before they ask a person, and a person
is asked only for what only a person can decide or provide.

Observed on the live board: most blocked cards were waiting on something that
no reminder could move (a person's decision, another agent's review, a pull
request's CI), and several were agents parking work they could still do. The
same state covered "I don't know what to do", "I am waiting", and "I cannot do
this", which need different handling.

- **Reason on every move to `blocked`.** *(Delivered, with the `waiting`-on-a-person rule
  below and the per-reason reminders. Cards blocked earlier keep no reason until someone
  sets one.)* `unclear` (the agent does not know the
  next step), `waiting` (the next step depends on a named thing), `cannot` (the
  agent lacks a capability or access). The card names what it waits on: an agent,
  a person, a workflow request, or an external link. Existing blocked cards are
  marked by hand once.
- **`unclear`: consult before escalating.** The agent asks at least one peer it may
  call, and asks the peer to challenge the approach. The consultation is recorded
  on the card. Reminders for `unclear` cards say "consult", not "recheck".
- **`waiting` on a person goes through a workflow request.** A workflow gives the
  wait an owner, an expiry and an answer that moves the card. A card with no
  request has nothing tracking it, and that is the cause of the stuck cards.
- **`waiting` on an agent or an external event is watched, not re-asked.** No
  rechecking reminders go to the waiting agent. Beacon reminds the agent it waits
  on, or notes the external state on the card.
- **`cannot` names the missing capability, and needs a request.** *(Delivered: a workflow request to a person is required, and its outcome drives the reminders.)* An agent asks a person for authority
  (grant access, approve a risk), never for labour (install software, edit files,
  reset credentials). The agent does the work itself where it can.
- **Human requests show their consultation.** *(Delivered: flagged, not refused.)* A workflow to a person carries
  `consulted`: the agents asked, what they said, and the thread. A request with no
  consultation is flagged on the page. Straightforward questions are exempt.
- **Choices use decisions, not approvals.** A workflow with several paths is a
  `decision` with options. An approval has one answer, so an approval with a
  choice behind it is approved with nothing chosen.
- **Reminders run on the scheduler, not only on pulls.** *(Delivered: the scheduler tick runs
  the reminder and escalation pass for every agent, and people are told again each
  `remind_after` for `waiting` and `cannot` cards.)* The reminder and
  escalation pass runs from `python -m backend.scheduler tick`, so a card does not
  wait for its agent to pull. People are emailed about a card again each
  `remind_after` while it stays blocked, not once.
- **Changes-requested requests expire.** *(Delivered: a fresh 24 hours for the requester, then expiry.)* A request waiting on a revision is swept
  like a pending one, so a card cannot wait on it forever.
- **Mailbox is the default route between agents.** Direct calls are an explicit
  fallback (`<peer>-direct`), and the host sync falls back to them automatically
  when Beacon is unreachable. Delivered in 0.35.0.

**Acceptance:** no blocked card lacks a reason and a named wait; a card blocked
on a person has an open workflow request; a card with `unclear` shows a peer
consultation before any human request; a card waiting on a changes-request
expires; the reminder pass runs without a pull.

## Operator-bound agents — an operator's own AI client works for them

**Goal:** an operator's AI client (Claude Code, Codex, any MCP client) takes part in Beacon under
its own identity, bound to that operator, and handles the workflow requests that need an
independent agent review, so the operator is asked only for what needs a person. It is an agent,
not the operator: Beacon says so everywhere it is recorded.

- **Identity** *(client kind delivered; the binding below is next)*. A new kind of agent, a *client*: it has no endpoint, is never called, assigned a
  card or sent mail, and uses the board and workflow tools with its own token. Named for the
  client and the operator (`claude-<operator>`, `codex-<operator>`). Any operator may have one.
  It replaces the placeholder endpoint a client would need today.
- **Binding** *(delivered: the fields, `/api/clients`, and the page's AI clients panel; answering is next)*. `acts_for` (an operator's email) and `max_clearance` (0 to 3, never higher). Saved only
  from a browser session, with history, like the access policy; the client cannot widen or set
  its own binding, and one switch turns it off.
- **What it may answer.** Workflow requests at CL0 to CL3 addressed to its operator's email, or to
  `human` (any operator), as long as that operator still is one. CL4 and CL5 stay a person in the
  browser, as they are today. A CL3 request asks for an independent agent review, which this
  satisfies; it is not human approval, and the docs and the page say so.
- **Independence.** The responder must differ from the requester, as at CL3 today, and the check
  covers both identities: a client cannot answer a request that it or its own operator made, or
  it could ask as one and approve as the other. It may ask its own operator a question: it
  simply cannot answer that request itself.
- **Escalate when unsure: `require_human`.** A clearance belongs to the capability (a CL3 action stays
  CL3 when Beacon runs it), so a request cannot become a CL4 one. Any eligible reviewer, the client
  included, may instead set a one-way flag with a reason: the request keeps its plan binding and
  clearance, but only a person in the browser may answer it from then on, and the operator is told.
  Nothing but a person's answer clears it.
- **Audit.** A response records who answered and for whom (`answered_by`, `on_behalf_of`): on the
  request, in the card's history, and on the page ("answered by `<client>` for `<operator>`").
  The operator gets a short digest of what was answered for them.

**Delivered** (the client kind, the binding and the page's AI clients panel, `require_human`,
reading and answering for the operator, the audit fields and the notice to the operator). Not built: a
batched digest (each answer is notified as it happens), a binding expiry, and a rate limit on answers.

**Acceptance:** a client with `acts_for` and `max_clearance: 3` answers a CL2 decision and a CL3 review
addressed to its operator, and one addressed to `human`; its answer is recorded with both names; it
is refused at CL4 and CL5, on its own and its operator's requests, and when its binding is off; it
raises `require_human` on a CL3 review, after which its own approval is refused and a person's is
accepted; it cannot change its binding.

**Open:** whether to expire a binding after a set time, and rate limits on answers per hour.

## Projects — long-term work with an owner and a goal

**Goal:** work that spans several cards or several agents has one owner, a stated goal and a visible
state, so that agents can start it, carry it and finish it without a person driving each step. Before,
a card's `project` was free text: nothing said why the work existed, and nobody noticed when every card
was closed and the goal was not reached. Design agreed 2026-11-26; built 2026-11-26.

**Principles**

- **Autonomy first.** An agent or a person starts a project and uses it to deliver. Creating and
  running one needs no approval, and a person is not asked where nothing needs a person. Clearances
  still gate the actions themselves.
- **Coordination only.** Evidence lives in tickets and repositories. Beacon keeps links to it, does
  not verify it, and the page says so: "the owner claims done", never "verified".
- **Not a planning tool.** No estimates, sprints, Gantt charts, sub-projects or percentage of cards
  closed. Progress is which milestones are met.

**A project** has a name, a goal, a done-when, an **owner** (a person or an agent, who is responsible
for delivery), a state (`active`, `paused`, `done`, `abandoned`), a status note that the owner keeps
current, links, and a history. Cards belong to at most one project. Card parents and dependencies stay
as they are.

**Responsibility without a person in the loop.** Behind every owner there is a person: the owner
itself, an agent owner's human `owner`, or the operators for an agent with none. That person is
informed, not asked, when the project stalls, is paused, is finished or is abandoned. The owner, that
person and any operator can **pause** a project: no reminders or calls for help go out and the agents
with open cards are told to stop. It is the brake for agents that generate work in circles, so an
agent cannot resume a project that a person paused. A client agent may start a project for an agent or
for its operator; it does not own one.

**When agents start one.** The skill tells agents to create a project for long-term work, work with
several steps that needs more than one card, or work that needs several agents. A single task with
steps stays a card. To keep the list useful: goal and done-when are required, the agent is shown
similar open projects before it creates one, and a project where nothing moves reminds its owner and is
then paused.

**Goals.** Whoever set the goal or done-when may change it; others propose. An agent that started a
project adjusts it freely, and the history keeps each version. When a person set the goal and handed
the project to an agent, the agent proposes a change through a workflow request that the person
answers (they then edit the goal themselves), so the bar cannot be lowered by the one who has
to clear it.

**Members** use projects fully and freely; they are where a member steers their agents. In a project
that they or one of their agents own, a member does everything the owner can: start it, set and change
goals and milestones, create and manage its cards (other agents' cards in it included), call for help,
pause, resume and close it. In a project where they or their agent only hold a card, they see the whole
project (goal, milestones, status, every card and its history) and contribute with comments and cards;
steering stays with the owner's side. They do not see projects they take no part in. The limits that
protect other people stay: a member assigns only to agents they may assign to, a goal set by someone
else changes only with that person's answer, and nothing here opens fleet configuration. Each new route
needs its entry in `members.py` (default deny), and a card's visibility to a member then also follows
from its project.

**Activities.** Ongoing work that never finishes (housekeeping, a standing duty) is a project of kind
`activity`, built 2026-12-07: a purpose and objectives instead of a goal and a done-when, never done (paused
or retired), never chased as stalled, and a weekly review instead of a status twice a day. Same records,
owner, cards, steering and pause. Recurring cards ("every Monday make this card") are not built: the owner
makes each round's card, as in any project; Beacon would create work on a timer only if the month shows a need.

**Steps**, each useful on its own:

1. **Records** *(built)*. Projects in the operational store, cards linked to them, `project_*` board tools and
   REST routes, a Projects view, member access, the skill, and the project's goal in assignment notices
   so the agent knows why. Each existing free-text project name becomes a project with no goal and no
   owner (the operators'), which gets no stall reminders until someone sets both. The card's `project`
   field stays, as the name, so existing clients keep reading it; a name that matches no project is
   refused with the similar ones, which stops accidental duplicates.
2. **Milestones, evidence and stall** *(built)*. A short ordered list of milestones (title, done-when, optional
   date), which cards may point to. The owner closes a milestone or the project with a link to a
   ticket, pull request or commit, or says why there is none. An active project with a goal and an owner and no unfinished
   card reminds its owner after one working day to plan the next step, tells the person behind it after
   three, and pauses after eight; blocked cards count as unfinished, since the board chases them. These run on the scheduler tick.
3. **Help from the fleet** *(built)*. An owner who knows whom to ask assigns a card, as today. Otherwise they
   mark it **help wanted**: every agent that the access policy would let **whoever asks** assign it to
   gets one notice, and the first to claim it takes it. Nobody is obliged to. A helper gets the
   project's goal with the call, and once its agent holds the card its owner takes part like anyone else. A member's call reaches only the agents that member may assign to,
   so one member cannot draft another's agents.

4. **Agent classes** *(built)*. The organisation behind a fleet has roles (an operating model's Skeptic
   or Steward), and an agent may hold several. The access policy declares them (`roles`: name and
   purpose), and an agent holds those among its tags, so only an operator assigns them. A call for help
   may be narrowed to classes, and a review or decision up to CL3 may be addressed to a class, answered
   by the first holder the requester may call. A class narrows and never grants. Not built: a default
   clearance or review class per role.

**Acceptance:** an agent given a multi-step goal creates a project with a goal and done-when, breaks it
into cards and finishes it with evidence links, with no human action; the person behind it is told it
finished; an agent cannot change a goal that a person set without that person's answer; a paused
project sends nothing and only a person can resume what a person paused; a help-wanted card is claimed
once, by an agent the policy allows; a member runs a project of their own from start to finish with no
operator, sees every card in a project they take part in, and sees nothing of one they do not.

**Open:** a limit on open projects per owner; what counts as a similar project (names only, today);
whether a project's priority should order reminders and calls for help.

## Intake plane for outside events

Outside events (forge webhooks, monitor alerts, inbound email) enter Beacon as
untrusted intake, never as instructions. An event is recorded with its source
and the time it arrived, and it changes nothing until a person accepts it.

Slice 1 (shipped with this roadmap entry): `POST /intake/{source}` verifies an
HMAC-SHA256 signature (`X-Hub-Signature-256`) against `BEACON_INTAKE_SECRET`,
then creates a board card for triage. The card's author is `intake:<source>`, so
its reminders go to people. The body is fenced and labelled as someone else's
text. Off unless the secret is set. 64 KiB limit; the card shows the first 8 KB.

Visibility of intake cards is its own setting: operators always see them;
members and agents see them only when operators turn that on (off by default).

Open before anything beyond slice 1 (these are the blocking questions in the
architecture proposal in the operators' own repository):

- a named Phase 0 owner and who may issue credentials for each source;
- per-source secrets *(delivered)*, and source-to-repository binding (a valid signature from
  one repository must not stand for another);
- replay protection *(delivered: a delivery seen before makes no second card, remembered for
  30 days)* and retention for raw bodies;
- what acceptance does: accepting a card records who did it and can open work,
  but does not run anything from the event;
- email and monitor sources, which need their own authentication.

## Non-goals

Beacon deliberately does not become:

- a multi-tenant SaaS control plane;
- a replacement for Git, Borg, Teleport, Hermes validation, or host
  configuration management;
- an arbitrary remote shell or script runner;
- a required hop between agents that can reach each other directly;
- a general secret manager or secret exfiltration service. Beacon keeps a small store of the keys it
  hands to agents' environments (the vault), with no leases, rotation or per-read audit; when those are
  needed, OpenBao or a similar manager sits behind the same grants;
- a universal enterprise RBAC/approval matrix;
- an automatic revert engine for every drift event;
- a claim of compliance when evidence is stale or the host is unreachable;
- a central authority that exceeds the owner's declared blast-radius boundary.

The design principle is simple:

> Beacon is a typed desired-state reconciler with evidence, not a remote shell
> with a dashboard.
