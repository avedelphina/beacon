# Changelog

## [Unreleased]

### Added

- **App 0.9.0 (build 18): Edit on an agent, and a Hosts list**, for an operator, on iPhone, iPad and Mac. Edit… changes an
  agent's host, profile, endpoint, network, listening address, owner, tags, templates, notes, log access
  and desired config: what the web page's form does, so a moved agent no longer needs a browser. What
  the form does not show is sent back as read. Beacon asks for Face ID or Touch ID only when who may
  reach the agent changes. Hosts (beside Agents, Fleet and Schedules) lists the hosts with their agents,
  and adds, edits and deletes one, with its SSH login.

### Changed

- **App 0.9.0 (build 17)**, the app side of Beacon 0.73.0: Models… on an agent's screen and Model in a
  conversation, on iPhone, iPad and Mac.

## [0.73.0] — 2026-12-24

An agent's owner picks its models, and a model for one conversation.

### Upgrading

1. No database change: no backup step and no schema version. An older Beacon reads this database.
2. `git fetch --tags && git checkout v0.73.0 && docker compose up -d --build`. The beacon image changes.

Chat plugin 1.12.0 reaches hosts through their sync, as any plugin change, and restarts each chat agent's gateway
once. A gateway busy with a turn can refuse that restart; the sync retries it, and its Beacon chat and A2A may be off
until it succeeds. Until an agent runs 1.12.0, its Models button stays hidden and the API answers 409. The app side
comes with the app's next build. **To go back to 0.72.0**, check out `v0.72.0` and rebuild; agents keep the newer
plugin until their next sync, and it works with the older Beacon.

### Added

- **An agent's owner picks its models.** The provider and default model, and each auxiliary task's
  (vision, compression, title generation, … and delegation), from a Models button in a conversation and in
  the chat list, and in the app (iPhone, iPad and Mac) on the agent's screen and in the conversation's
  toolbar. Beacon asks the agent's chat plugin, which answers from Hermes's own pickers (only the providers
  the profile has a key or a login for) and saves a choice the way `/model --global` and `hermes model` do,
  so a provider's old endpoint and key go with it. Nothing is stored in Beacon. New capability `set_model`
  (CL2), owner only, never an AI client; `GET`/`PUT /api/chat/agents/{agent}/models`. Needs chat plugin
  1.12.0 (the host sync updates it); `GET /api/chat/agents` says so per agent (`models`).
- **A model for one conversation.** In a Beacon conversation the owner can pick a model for that
  conversation only, or go back to the default: `/model <model> --provider <provider> --session` and
  `/model reset` are now let through, in exactly that form (never `--global`), by Beacon and the plugin.

## [0.72.0] — 2026-12-24

Restart works with Hermes 1.0, and the code is split into smaller modules.

### Upgrading

1. No database change: no backup step and no schema version. An older Beacon reads this database.
2. `git fetch --tags && git checkout v0.72.0 && docker compose up -d --build`. The beacon and mcp images change.

No host change, no gateway restart, no agent skill change. The host sync is as before. If your agents moved to Hermes 1.0,
read the first two entries under Changed. The app 0.9.0 entries (builds 12, 14 and 15) are the app's own and come with its
builds.

### Changed

- **Restart shows Hermes's refusal and offers to override it.** Hermes 1.0 refuses `gateway restart`
  while sessions are live when it has no terminal to ask on, which is how Beacon calls it. The
  Restart button now shows what Hermes said, with the live work named, and a "Restart anyway (drops
  live sessions)" button that asks again with `--yes`. That second step is its own capability,
  `restart_interrupt` (CL3, `POST /api/agents/{id}/restart/interrupt`): members can't reach it, and
  the MCP `restart` tool takes `interrupt=true` for it. The answer carries `refused: true` so a
  client can tell this from a failure. The host sync is unchanged: it still waits for an idle moment.
- **The Hermes config-key snapshot is regenerated for Hermes 1.0.8.** Keys Hermes dropped (`honcho`,
  `browser.backend`, `security.tirith_*` and others) are no longer accepted in `desired.config`; new
  ones (`worktrees`, `webapp`, `hosted_rooms` and more) are.
- **The code is split into smaller modules, with no change in what it does.** `backend/app.py` is now `backend/routes/`
  (one router per area; the app, its middleware and the static files stay in `app.py`), and the page's `app.js` is `app.js`
  plus one script per area, loaded in order by `index.html`. A few long functions (`reconcile`, `workflow.create`,
  `board.update_card`, `projects.update`, the board's MCP tool list) are cut into steps; their inputs and answers are the
  same. If you keep your own copy of the page or patch `backend/app.py`, expect the code to have moved.
- **App 0.9.0 (build 12)**, the app side of Beacon 0.71.0: the new look and icon, Schedules, Elsewhere in Chats, and the
  chat key named at login.
- **An answer that needs Touch ID or Face ID is asked once.** Approve, reject, decline, send an answer and accept a handoff
  at CL4 and above go straight to the system's prompt, which is the confirmation, instead of a dialog first and the prompt
  after. Answers that need no Touch ID or Face ID keep their dialog. App 0.9.0 (build 15).
- **The Mac has the lighthouse too.** The Dock and Finder icon is drawn in macOS's rounded shape, with a margin and a
  shadow (it was a full-bleed square), and the menu bar shows a one-colour lighthouse that macOS tints for light and
  dark, in place of a generic system symbol. The drawings and `docs/icon/render.sh` are in `docs/icon/`. App 0.9.0 (build 16).

### Fixed

- **Chat in the app has no Face ID or Touch ID button, and no button at all**: a chat Beacon has closed opens again
  by itself ("Opening chat…"), with the device's quiet key. Face ID stays for confirmations. A device logged in
  before that key existed, and so has none, is told to log in again instead of being asked for Face ID.
  App 0.9.0 (build 14).
- **The Mac app gets its notifications again when it is a development build.** It told Beacon its push token was a
  production one whatever it was signed for, and Apple refused every notice as `BadDeviceToken`. A Mac build now reads
  its own push entitlement and says `sandbox` or `production` accordingly.

## [0.71.0] — 2026-12-23

A new look on the web page and in the apps, Schedules, and the conversations an agent has elsewhere.

### Upgrading

1. No database change: no backup step and no schema version. An older Beacon reads this database.
2. `git fetch --tags && git checkout v0.71.0 && docker compose up -d --build`. Only the beacon image changes.

No host change, no gateway restart, no agent skill change. Elsewhere asks each agent's chat plugin for the list
it already gives the app. A Beacon installed on an iPhone's home screen keeps its old icon until it is added again:
iOS keeps the icon it took when it was added. The app's new look, Schedules, Elsewhere, the chat key named at
login and the icon come with a new build of the app; an older app keeps working and asks for Face ID once, as
before, the first time it opens chat.

### Added

- **Elsewhere, in Chats** (web page and app): under Beacon's own conversations, every own agent's other
  conversations at once, grouped by where they were said (Terminal, Telegram, Delta Chat…), as the Hermes
  desktop app lists them. Opening one reads it; **Continue here** makes a copy, as Continue already did from
  one agent. Agents that are away are named. Beacon asks the agents when the list is opened and keeps
  nothing (`GET /api/chat/elsewhere`, in the app's contract). The web page could not continue other
  conversations before at all.

- **Light, dark or system**, picked beside the account on the web page (kept in the browser) and in the
  Apple app's Settings. The web page reads it before it draws, so it never flashes the other one.
- **A status bar on the web page**: requests waiting for you, agents offline or with an outdated sync (each
  opens its tab), and Beacon's version. When a newer Beacon is deployed it offers to reload ("v… is ready ·
  Refresh"), or not until the next one.
- **A command palette (⌘K, Ctrl+K elsewhere)** that opens any tab, agent, project or card by name; `#12`
  opens card 12 and `!12` request 12.
- **Schedules** (was Cron jobs) lists jobs as rows grouped into needs attention, scheduled and paused, with the
  schedule in words, when it last ran and how, an on/off switch, Run now, and Retry on a failed run. **The
  Apple app has it too**, for an operator, beside Agents and Fleet: pause, resume, run now and the last
  output; adding or changing a schedule stays on the web page. `GET /api/cron-jobs` is now part of the
  app's contract (`apps/contract/cron-jobs.json`).

### Changed

- **A new icon: a lighthouse at night**, in the app's navy and signal orange, for the web page (now also as the browser tab icon), the installed app, and the iOS and Mac apps. The drawing is in `docs/icon/`; `docs/icon/render.sh` renders every size from it.

- **Chat in the app never asks for Face ID or Touch ID to open**, the first time included: the app names the
  key that opens chat in its login, which Face ID confirms anyway, instead of asking once more on first use.
  `POST /auth/app/login` takes an optional `presence_key`. A device logged in by an older app, or to an older
  Beacon, still asks once. Held commands, "Let the operator help", who may chat with an agent, and yolo still
  ask each time.
- **Questions and notices on the web page are its own.** Confirmations, short answers and errors are an
  in-page dialog and small notices at the window's foot instead of the browser's boxes; a destructive question
  opens on Cancel, so Enter does not do it by mistake.
- **On a wide window, details open as a panel from the right** (a card, a request, a project, an agent's
  inspection, a fleet row, a schedule) so the list stays in view beside them.
- **People are no longer emailed or pushed about stuck cards.** A card reminders do not move is still marked
  stuck and listed first, on the board and in the app; nobody is told.
- **The Apple app takes the same look**: Beacon's orange as its accent, Oswald for titles (bundled, with its
  licence), and dark mode in the web page's navy instead of the system's black and grey.
- **The web app takes its look from the Hermes desktop redesign.** On a wide window (1024px and up) the tabs
  are a column of icons and names on the window's canvas, with the signed-in person, notifications and Log
  out at its foot, and the views sit in one rounded frame beside it, so all ten destinations fit without
  scrolling a row; narrower windows and phones keep the bar. Beacon's version moved from beside the name to
  a status chip at the window's floor. Dark mode is a navy family with depth from ink steps instead of
  shadows; Beacon's orange stays the one brand colour (the main button, badges, links, the focus ring, the
  open chat), while the selected tab is neutral. Titles use Oswald, served by Beacon itself
  (`frontend/fonts/`, SIL OFL), so the page still fetches nothing from another site. Column and section
  labels are quiet sentence-case text and a status is a dot and a word; corners are small and set by role;
  switching views no longer animates, and a dialog's backdrop dims without a blur. In Chat, an agent's
  replies are plain text and only your own messages are bubbles, and the composer is one card with a
  spectrum edge that brightens while you type.

### Fixed

- **Log out no longer shows when sign-in is off**: the account block's own layout overrode its `hidden`.

## [0.70.0] — 2026-12-10

Yolo mode covers the confirm gate.

### Upgrading

1. No database change: no backup step and no schema version. An older Beacon reads this database.
2. `git fetch --tags && git checkout v0.70.0 && docker compose up -d --build`. The MCP service is rebuilt too, since
   its mutating tools changed.

No host change, no gateway restart, no agent skill change. Yolo mode switched on before the upgrade starts covering
the everyday actions as soon as Beacon restarts. MCP callers that used to read "Would restart ..." now get the API's
answer, a JSON object with `would_run: true` and a `detail` line, when confirm is not given.

**To go back to 0.69.0,** check out v0.69.0 and rebuild. Nothing to restore.

### Changed

- **Yolo mode now covers the confirm gate.** While an agent's owner has yolo mode on, its everyday actions at CL2
  and CL3 run without `confirm=true`: `restart`, `apply_fix`, `restart_agent`, `deploy`, `update_plugin` and
  `push_config`. Before, an agent in a long job was asked again at each step. CL4 and up, secrets, tokens,
  clients and templates still wait, and `push_config` still needs its approved workflow request. The audit row
  says `yolo` and names who asked. The MCP server's mutating tools now pass `confirm` through to the API instead
  of answering "would run" themselves, so the API's gate is the one place that decides.

## [0.69.0] — 2026-12-07

Activities: ongoing work that never finishes.

### Upgrading

1. **Back up the database:** `docker compose exec beacon python -m backend.db backup`. The database gets schema
   version 4 on the first start, so an older Beacon will refuse it afterwards.
2. `git fetch --tags && git checkout v0.69.0 && docker compose up -d --build`
3. **Reload open web pages.** **Update the Apple app** for the activity labels; an older app keeps working and
   shows an activity as a project.

No host change and no gateway restart. Agents get the new skill (1.33.0) with their next sync.

**To go back to 0.68.0,** stop Beacon, restore the backup from step 1 (`python -m backend.db restore <file>`),
check out v0.68.0 and rebuild.

### Added

- **Activities:** ongoing work that never finishes (housekeeping, watching something, a standing duty) is a
  kind of project. It has a purpose and objectives (milestones) but no done-when, it is never done (paused or
  retired instead), it is never chased as stalled, and its owner is asked for a **weekly review** on Monday
  instead of a status twice a day. Same list, number (`%12`), owner, cards, steering notes and pause as a
  project. `project_create(kind="activity")`, `project_update(kind=...)` to change between the two; the web
  Projects tab has a filter, **+ New activity** and the matching labels. Agent skill 1.33.0. The database
  gets schema version 4 (a new column on `projects`; an older Beacon refuses it).

### Changed

- **The Beacon image runs the versions the tests run on.** `requirements.lock` had stayed behind the other two
  lock files: the image shipped Starlette 0.49.3 while every test ran on 1.6.0 (and older anyio, click,
  websockets and a few more). The three lock files now pin the same version of every package they share, and a
  test fails when they drift apart again. The MCP service moves six packages up to the image's versions.

## [0.68.0] — 2026-12-06

A secret vault, and secrets between agents that have no SSH.

### Upgrading

1. `python -m backend.db backup` (the database gets new tables, so an older Beacon will refuse it afterwards).
2. `git fetch --tags && git checkout v0.68.0 && docker compose up -d --build`
3. **Reload open web pages** for the Vault panel in Inspect.
4. To use the vault, set `BEACON_SECRETS_KEY` in `.env` (see `.env.example`) and restart Beacon. Keep the key
   with your other secrets, apart from the database and its backups: without it the stored secrets are lost.
5. **Hosts:** the host sync is now version 9. Agents the policy lets `update_sync` fetch it on their own;
   enrol the others again. Vault secrets need version 8, files between agents version 9. The upgrade itself
   restarts no gateway; one restarts only when a vault value for it changes.

The database gets schema version 3 on the first start. **To go back to 0.67.0,** stop Beacon, restore the
backup from step 1 (`python -m backend.db restore <file>`), check out v0.67.0 and rebuild.

### Added

- **Secret vault.** Beacon keeps secrets (AES-256-GCM, key `BEACON_SECRETS_KEY`) and a person gives them to
  agents as environment variables; the agent's host sync writes them into `.env` and restarts the gateway
  when one changes. Unlike secret transfer it needs no SSH, so agents Beacon only talks to over A2A get
  their keys too. People store and grant in Inspect, **Vault** (CL4, browser or Face ID); the list shows
  names and whether the host has the current value, never a value. The host sync is version 8: older ones
  are sent nothing until they update. New tables, so the database is schema 3 (an older Beacon refuses it).
  See README, "Secret vault".
- **`secret_send` between agents that have no SSH.** When either agent's host has no SSH settings, the file
  travels on the two host syncs (sync version 9): the sender's sync uploads `outbox/<name>`, Beacon holds it
  encrypted for at most a day, and the recipient's sync writes it into its inbox and reports it. The
  recipient is told when it has arrived and the sender if it never does. Needs `BEACON_SECRETS_KEY`.

## [0.67.0] — 2026-12-06

Claude Desktop connects with one file.

### Upgrading

1. `git fetch --tags && git checkout v0.67.0 && docker compose up -d --build`
2. **Reload open web pages** for the new download link and the **Copy token only** button.

No database change (to go back to 0.66.0, check it out and rebuild), no host change and no gateway restart.

### Added

- **Claude Desktop connects with one file:** the dialog that shows a client's token offers a Beacon
  extension (`beacon.mcpb`, also at `/api/clients/desktop.mcpb`). Open it in Claude Desktop and paste the
  token; no Node install and no config file to edit. Desktop's connector screen has no field for the
  bearer header Beacon uses, which is why it did not work before.
- **Copy token only** button in the token dialog, next to **Copy all**.

## [0.66.0] — 2026-12-04

The list of workflow requests loads much sooner, and chats can be searched.

### Upgrading

1. `git fetch --tags && git checkout v0.66.0 && docker compose up -d --build`
2. **Reload open web pages** for the search box over the conversations.
3. **Update the Apple app** to search chats. An older app keeps working, and gains the speed without an update.

No database change (to go back to 0.65.0, check it out and rebuild), no host change and no gateway restart.

### Fixed

- **The list of workflow requests is fast again:** Beacon looked up who was asking once for every request in
  the list, which was nearly all of its time and grew with each new one. The Requests list in the app and the
  Workflows page load much sooner.
- **Fetched answers are compressed** (gzip), so long lists are a fraction of the size on a phone. Streamed
  operations such as deploy and restart are not touched.

### Added

- **Search in chats**, on the web page and in the Apple app: it looks in conversation names and in what was
  said, ignoring case and diacritics, only in conversations you can open, and shows the words around the hit.
  Tool activity is not searched, and Beacon keeps 30 days of chat. `GET /api/chat/search?q=` serves it.

## [0.65.0] — 2026-12-02

An agent can check another agent's approval in Beacon itself, and the Apple app's request list marks only what
needs action.

### Upgrading

1. `git fetch --tags && git checkout v0.65.0 && docker compose up -d --build`
2. **Update the Apple app** for the calmer Requests list. An older app keeps working.

No database change (to go back to 0.64.0, check it out and rebuild), no host change and no gateway restart.
Agents get the new skill with their next sync.

### Changed

- **Agents may read every workflow request:** `workflow_get` opens any of them for a fleet agent, and
  `workflow_list(all_requests=true)` lists the open ones in short form (or by card or state), because a plan
  often covers steps of several agents. Reading only: answering, changing, reporting and executing are as
  before, and requests on cards kept from agents stay hidden. The agent skill says so (1.32.0).
- **Apple app, Requests list:** only requests someone has to act on (pending, changes requested) have a bold title. A failed request shows its state in red; finished ones are plain.

## [0.64.0] — 2026-12-02

Beacon's web page can hand what it shows to the Apple app.

### Upgrading

1. `git fetch --tags && git checkout v0.64.0 && docker compose up -d --build`
2. **Reload open web pages.**
3. **Update the Apple app.** An older app keeps working, but the new button does nothing there.

No database change (to go back to 0.63.0, check it out and rebuild), no host change and no gateway restart.

### Added

- **Open in app:** on a Mac, iPhone or iPad the card, request, project, agent and fleet dialogs have a button that
  opens the same item in the Apple app, through links of its own: `beacon://card/12`, `request/12`, `project/12`,
  `agent/<id>`, `fleet/<id>`. They work with any Beacon, with no domain built into the app. Needs the updated app;
  without the app the button does nothing. A link names no server, so it opens in the Beacon the app is logged in to.

## [0.63.0] — 2026-12-02

Beacon's cards, requests, projects and agents can be linked from outside, and projects have a number sign of
their own.

### Upgrading

1. **Back up the database:** `docker compose exec beacon python -m backend.db backup`.
2. `git fetch --tags && git checkout v0.63.0 && docker compose up -d --build`
3. **Check `BEACON_PUBLIC_URL`:** notices and agents now link to items under it. It has to be an address people
   can open, and one your identity provider accepts for login.
4. **Reload open web pages.** **Update the Apple app** to have `%12` open projects; an older app keeps working.

No database change (to go back to 0.62.0, check it out and rebuild), no host change and no gateway restart.
Agents get the new skill with their next sync.

### Added

- **Links into Beacon from outside:** `<beacon>/go/card/12`, `/go/request/12`, `/go/project/12`,
  `/go/agent/<id>`, `/go/fleet/<id>` and `/go/<view>`. Someone logged out is brought there after logging in. The
  dialogs have **Copy link**, notices link to the item itself, and `board_card`, `workflow_get` and
  `project_get` return a `url` for agents.

### Changed

- **Projects have a number sign of their own: `%12`.** Cards stay `#12` and requests `!12`. The web page and the
  app link all three; text such as `project #3` from before stays text. A number after `Mantis`,
  `ticket` or `bug` is no longer taken for a card.
- **Discuss says the number is Beacon's:** `About Beacon card #12:`, `About Beacon project %12:`,
  `About your Beacon request !12 on card #3:`. The agent skill says how to write and read the three, and to
  name another tracker with its numbers. Agents get it with their next sync; update the app for its links.

## [0.62.0] — 2026-12-02

Agents that wait are chased, projects get a status twice a day, an approval no longer expires, the web app has a
new look, and the Apple app shows the fleet.

### Upgrading

1. **Back up the database** and move the copy off the host: `docker compose exec beacon python -m backend.db backup`
   (the copy is in `state/backups/`).
2. `git fetch --tags && git checkout v0.62.0 && docker compose up -d --build`
3. **Update the Apple app** to see the Fleet switch in the Agents tab. An older app keeps working.
4. **Reload open web pages** to get the new look.
5. Optional: set `BEACON_STATUS_TIMES` (default `08:00,16:00`) to change when project owners are asked for a status.

A table and two columns are added on the first start, and the database gets schema version 2. **To go back to 0.61.0,
restore the backup from step 1** (`python -m backend.db restore`): 0.61.0 refuses a database with a newer version.
No host change (the sync is as in 0.60.0) and no gateway restart; agents get the new skill with their next sync.
After the upgrade, the owner of every active project is asked for a status at the first tick, because none has
answered a check-in yet.

### Added

- **Project status check-ins.** At `08:00` and `16:00` (set `BEACON_STATUS_TIMES`; working days, in the
  time zone of `BEACON_WORK_HOURS`) Beacon asks the owner of each active project for its status: an
  agent by notice, a person by push or email. The same text again, or **Still true** on the web page,
  confirms it. After four check-ins in a row without one, the person behind the owner is told.
- **Open asks: a question between agents is chased until it is answered.** The agent asked is reminded
  twice (30 minutes apart), then the agent that waits is told to stop waiting and ask someone else, then
  people are told once. Agents open one with `ask_open` and close it with `ask_close`; Beacon opens one
  for a relayed message that was not answered at once, and closes it when the answer comes. A card
  blocked on an agent now also tells the waiting agent to stop waiting after the board's reminders.
- **The fleet inventory in the native apps.** For an operator, the Agents tab has a switch to Fleet: every
  agent as its host last reported it, what needs attention, drift from the record, backups, plugins and
  changes. Read only, as on the web. It needs no new Beacon route.

### Changed

- **An approved workflow request no longer expires.** `expires_at` is the time to answer, not a change
  window: an approved request past it stays `approved`, and its requester can still act and report. Agents
  had read the expiry as a closed window and refused approved work. The agent skill, the MCP tool texts and
  the notices say so ("Answer by" instead of "Expires"). Requests that expired after approval before this
  stay `expired`: ask again with `replaces`.
- **A newer look for the web app:** system fonts, a lighter palette in light and dark, rounded tables,
  cards and dialogs, softer status marks, and the field notes under their fields. No page changes what
  it does.
- **The web app no longer loads fonts from Google.** The page makes no request to another site, and the
  content security policy names no outside host.

## [0.61.0] — 2026-12-02

An operator's guest conversations are in the app, and the web app can discuss a project with its agent.

### Upgrading

1. **Back up the database** (stop `beacon` and `mcp`, copy `state/` outside the repository).
2. `git fetch --tags && git checkout v0.61.0 && docker compose up -d --build`
3. **Update the apps** to see guest conversations. An older app keeps working and never sees them.
4. **Reload open web pages** to see Discuss on a project.

No database change, no host change (the sync is as in 0.60.0) and no gateway restart. To go back to
0.60.0, check it out and rebuild.

### Added

- **Guest conversations in the app** (phase 2 of [docs/guest-help.md](docs/guest-help.md)): an operator's
  conversations with someone else's agent, and the owner's view of them, with the switch **Let the
  operator help** (1, 4 or 24 hours; Face ID or Touch ID to switch it on, none to stop it). The owner reads
  a guest conversation and has no field to write in. `GET /api/chat/agents` and `/api/chat/threads` take
  `guests=true` for this; without it an app sees only its own, as before. Needs the app of this release.
- **Discuss with an agent from a project in the web app**, as in the app: the owner's agent you chat with
  opens a new conversation with the project in the message box.

## [0.60.0] — 2026-12-01

Beacon shows where a host differs from its record, tells operators about it once, and can back up its own
database.

### Upgrading

1. **Back up the database** (stop `beacon` and `mcp`, copy `state/` outside the repository).
2. `git fetch --tags && git checkout v0.60.0 && docker compose up -d --build`
3. **Get the new host sync to the hosts** (version 7). With `update_sync` in the policy a host takes it by
   itself; otherwise install the sync again.
4. **Let each backup job report success**, or the backup age stays `unknown`: add the `touch` of
   `backup.local` or `backup.offhost` shown in [Fleet inventory](README.md#fleet-inventory).
5. **Reload open web pages** to see the new columns.

One table is added on the first start, and the database gets schema version 1. The first check after the
upgrade sends operators one notice with every problem that is already there. No gateway restarts and no
app update. To go back to 0.59.0, first remove `hermes` from any template (0.59.0 refuses such a
template), then check 0.59.0 out and rebuild.

### Added

- **Backup and restore for Beacon's database:** `python -m backend.db backup|restore`. The database
  now records a schema version, and Beacon refuses one newer than it supports.
- **Fleet notices and history.** Operators are told once when an agent drifts from its record, runs
  low on disk, has an old backup, or stops reporting while it still syncs; the history shows when each
  came and went.
- **Backup ages in the Fleet tab,** from a stamp file the backup job touches (see the README). Without
  one the age is unknown. Needs the new host sync.
- **Drift in the Fleet tab.** `desired.hermes`, in an agent record or a template, says which Hermes
  commit an agent should run. Each host also compares its settings and `.env` key names with the record
  and sends only their names and whether each matches, never live values. Differences show as "needs
  attention"; nothing is reverted. The desired settings now go to the agent's own host with its pull.
  Needs the new host sync.

## [0.59.0] — 2026-12-01

The fleet can be seen without SSH: each host reports what it runs, shown in a new Fleet tab.

### Upgrading

1. **Back up the database** (stop `beacon` and `mcp`, copy `state/` outside the repository).
2. `git fetch --tags && git checkout v0.59.0 && docker compose up -d --build`
3. **Get the new host sync to the hosts.** With `update_sync` in the policy a host takes it by itself;
   otherwise install the sync again.
4. **Reload open web pages** to see the Fleet tab.

Two tables are added on the first start. No gateway restarts and no app update. To go back to 0.58.1, check
it out and rebuild.

### Added

- **Fleet inventory.** Each host's sync reports the Hermes version and commit, installed plugins, how the
  gateway runs and its state, free disk space and memory. No SSH. See
  [Fleet inventory](README.md#fleet-inventory).
- **A Fleet tab** for operators: every agent, the age of its report, why it needs attention, and what
  changed. `GET /api/inventory` and `GET /api/agents/{id}/inventory/changes` give the same.

Hosts report once they run the new sync (version 5). Until then they read `not reporting`.

## [0.58.1] — 2026-12-01

The quiet-agent check no longer depends on agents syncing; cron runs are audited and "Run now" is gated.

### Upgrading

1. **A script that runs cron jobs by hand** (`POST /api/cron-jobs/{id}/run`) must add `?confirm=true`.
2. **Back up the database** (stop `beacon` and `mcp`, copy `state/` outside the repository).
3. `git fetch --tags && git checkout v0.58.1 && docker compose up -d --build`
4. **Reload open web pages**, or **Run now** does nothing in them.
5. **Check that the [scheduler tick](README.md#cron-jobs) is scheduled**, then point an outside monitor at
   `/healthz/tick`.

A table is added on the first start. Nobody is reported quiet for the first 15 minutes. No host changes
and no app update. To go back to 0.58.0, check it out and rebuild.

### Added

- **The scheduler tick tells about quiet agents**, so it works when no agent syncs any more.
- **`GET /healthz/tick`** (no login) for an outside monitor: 200 while the tick runs and completes its
  work, 503 otherwise.
- **Cron job runs are in the audit log**: one row per agent for `restart` and `push_config`, with how it
  ended; the tick's own have `via` = `scheduler`.

### Changed

- **Running a cron job by hand needs `confirm=true`** (`POST /api/cron-jobs/{id}/run`) when its action
  does, as other actions do; without it you get what would run. The web page sends it. Scheduled runs
  are as before. A script that calls this route must add `?confirm=true`.

### Fixed

- **An outage of Beacon no longer reads as quiet agents.** After Beacon was away for more than 3 minutes,
  nobody is reported quiet for 15 minutes. This also covers the check on agents' pulls.

## [0.58.0] — 2026-12-01

Projects can be steered, edited and merged; the app stays current and asks for Face ID only to confirm;
agents are read where they run.

### Upgrading

1. **Check sudo** for agents with their own `os_user`: `sudo -n -u <user> -H bash -lc true` must work for
   the login user.
2. **Back up the database** (stop `beacon` and `mcp`, copy `state/` outside the repository).
3. `git fetch --tags && git checkout v0.58.0 && docker compose up -d --build`

Columns are added on the first start. The agent-mesh skill (1.31.0) reaches hosts through their sync; no
gateway restarts. The app changes need a new app build; the first time it opens chat it asks once for
Face ID or Touch ID. **To go back to 0.57.0**, check out `v0.57.0` and rebuild, then log out of the app
and in again, or it cannot open chat.

### Added

- **The app no longer asks for Face ID or Touch ID to open chat.** The device's lock screen guards it, and
  a second key in the Secure Enclave opens chat silently; the first time, one confirmation registers it.
  Confirmations (CL4 and CL5, held commands, secrets, yolo, chat settings) still ask each time. Anyone
  holding your unlocked device can read chats and write to your agents.
- **Steering notes on projects:** a comment from a person who steers a project is a steering note. Its
  owner and the agents with open cards are told, and a card's notice says there are notes to read.
- **Merge projects** (web page and app): cards, milestones and links move to the one that stays, the other
  is closed with its history, and its old name leads there. For a person who steers both.
- **Edit and rename projects** in the app (name, goal, done-when, owner, status); a name field on the web.
- Card and request numbers in project text open them, on the web page and in the app.
- **"Discuss" on a project** in the app: a conversation with its owner agent, if it is one you chat
  with. Needs a new app build; no server change.
- **Status says what runs the agent** (`runtime`): systemd, launchd, Docker, or another agent's gateway.
  Macs are read from launchd. For agents in Docker, status comes from Docker, and logs, configuration and
  plugins are read inside the container, never from the host's own Hermes (README, "Where an agent runs").

### Changed

- **Actions that Beacon does not support where an agent runs are refused before they change anything.** In
  Docker only Restart agent is supported. A profile behind another agent's gateway (`reach.via`) has none.
  Without systemd, Deploy, config push, Restart agent and removing a user are refused.
- **A Reconcile fix runs only if Reconcile offers it at that moment.**
- **Commands for an agent with its own `os_user` run through `sudo -n -u <user> -H bash -lc`**, not `sudo -i`.
  If a sudoers rule allows only the old form, change it.

### Fixed

- **Agents with their own `os_user` are read correctly.** `sudo -i` dropped the line breaks of longer scripts,
  so Reconcile and the configuration check did not run as written and could report a missing agent or
  drift. Config push, Update and Decommission used the same path.
- **Reconcile no longer offers to install and start a gateway that may already run**: on a Mac, for a profile
  behind another agent's gateway, or when systemd does not answer. That could start a second gateway.
- **No answer is `unknown`, not `inactive`**, and a configuration that cannot be read is an error, not drift.
- The app keeps what is on screen current: it reloads when you come back to it, requests every 15 seconds,
  the board and projects every 30, agents every 60, and the chat list every 10. Before, most
  screens loaded only when opened. Needs a new app build.
- Mac app: lists showed only the first line of each row (a project's owner, card counts and status, and
  the same in other lists, were cut off). Needs a new app build.

## [0.57.0] — 2026-12-01

Chat titles follow the conversation.

### Upgrading

1. **Back up the database** (stop `beacon` and `mcp`, copy `state/` outside the repository).
2. `git fetch --tags && git checkout v0.57.0 && docker compose up -d --build`

A column is added on the first start. Chat plugin 1.11.0 reaches hosts through their sync, as any plugin
change, and restarts each chat agent's gateway once. A gateway busy with a turn can refuse that restart;
the sync retries it, and its Beacon chat and A2A may be off until it succeeds. **To go back to 0.56.0**,
check out `v0.56.0` and rebuild; agents keep the newer plugin until their next sync.

### Added

- **Chat titles follow the conversation**: after the first answer, and then every ten messages, the
  agent's own model writes a title of a few words (one small model call each time). A name you gave is
  never replaced. Needs chat plugin 1.11.0, which reaches hosts through their sync and restarts each
  chat agent's gateway once.

## [0.56.0] — 2026-12-01

Chat: paste and drop, pin and rename, clearer unread.

### Upgrading

1. **Back up the database** (stop `beacon` and `mcp`, copy `state/` outside the repository).
2. `git fetch --tags && git checkout v0.56.0 && docker compose up -d --build`

Two columns are added on the first start. No plugin change; agents' gateways are not restarted. Pinning,
renaming, pasting and dropping in the app need a new app build. **To go back to 0.55.0**, check out
`v0.55.0` and rebuild; it ignores the added columns.

### Added

- **Pin and rename chats**, on the web page and in the app. Pinned ones stay on top. Unread chats stand
  out (bold, with a count); read ones are quieter. Two columns are added on the first start. Pinned
  chats still expire after 30 days like others.
- **Paste or drop a picture or file into chat.** Web: ⌘V / Ctrl+V in the message field, or drag onto the
  conversation. Mac: ⌘V, drag, or "Paste" in the + menu. iPhone and iPad: "Paste" in the + menu, or drag.
  It is attached as a picked file is, and goes only with Send.

## [0.55.0] — 2026-12-01

Workflow requests are written `!12`, and numbers open what they name.

### Upgrading

1. **Back up the database** (stop `beacon` and `mcp`, copy `state/` outside the repository).
2. `git fetch --tags && git checkout v0.55.0 && docker compose up -d --build`

No database or plugin change; agents' gateways are not restarted. The links in the app need a new app
build. **To go back to 0.54.0**, check out `v0.54.0` and rebuild.

### Added

- **Numbers open what they name** in chat, request plans and card text, on the web page and in the app.
  "request #12" in older text opens the request; "project #3" and "PR #15" are left as text.

### Fixed

- The page header no longer covers the top of popups in the web page.

### Changed

- **A workflow request is written `!12`, a card `#12`.** They are numbered apart, so a request written
  `#5` opened card 5 in the app. Beacon's notices, card history, request lists and agent instructions now
  use `!12`; ids and the API are unchanged. The agent-mesh skill (1.30.0) reaches hosts through their sync.

## [0.54.0] — 2026-11-30

Yolo mode, and a Mac app that updates itself.

### Upgrading

1. **Back up the database** (stop `beacon` and `mcp`, copy `state/` outside the repository).
2. `git fetch --tags && git checkout v0.54.0 && docker compose up -d --build`

A table is added on the first start. No plugin change; agents' gateways are not restarted. **To go back to
0.53.1**, check out `v0.53.1` and rebuild; it ignores the added table, and yolo mode ends with it. The yolo
switch in the app needs a new app build. Mac releases need the one-time setup in `apps/apple/TESTFLIGHT.md`.

### Added

- **Yolo mode**: an agent's owner switches it on for 1, 4 or 24 hours, and Beacon answers for them the
  commands that agent's Hermes holds and its approval requests up to CL4 that they could answer. Never CL5,
  requests to others, decisions, questions or enrollments. Each answer is marked and audited as yolo.
  In the agent's dialog on the web page and in the app. A table is added on the first start.
- **The Mac app updates itself** (Sparkle): it checks daily and on "Check for Updates…", and installs only
  what is signed with the publisher's update key. A build made without a feed and that key never checks.
- **Mac releases from a tag:** `app-vX.Y.Z` on `main` tests, signs, notarizes and publishes the app
  (`apps/apple/TESTFLIGHT.md` lists what to set up first).

## [0.53.1] — 2026-11-30

Wider project and card dialogs in the web page.

### Upgrading

1. **Back up the database** (stop `beacon` and `mcp`, copy `state/` outside the repository).
2. `git fetch --tags && git checkout v0.53.1 && docker compose up -d --build`

No database or plugin change; agents' gateways are not restarted. **To go back to 0.53.0**, check out
`v0.53.0` and rebuild.

### Changed

- The project and card dialogs of the web page are wider (880px instead of 460px and 640px), so long goals,
  statuses and history are easier to read. Narrow screens look as before.

## [0.53.0] — 2026-11-30

The operator can talk with an agent as a guest.

### Upgrading

1. **Back up the database** (stop `beacon` and `mcp`, copy `state/` outside the repository).
2. `git fetch --tags && git checkout v0.53.0 && docker compose up -d --build`

A column and a table are added on the first start. Chat plugin 1.10.0 reaches hosts through their sync,
as any plugin change, and restarts their gateway once. Guest conversations need Hermes 0.23. **To go back
to 0.52.0**, restore the backup, check out `v0.52.0` and rebuild.

### Added

- **The operator as a guest** ([docs/guest-help.md](docs/guest-help.md)): in the web page an operator can
  talk with another person's agent. It uses no tool for them unless its owner switches **Let the operator
  help** on for 1, 4 or 24 hours; the owner reads the conversation and is told when one starts. Approving a
  command stays the owner's.

### Fixed

- **Rename leaves tags alone.** It renamed a tag in the policy's `tags` list when the tag was spelled
  as the agent's id.
- **The Mac app keeps the width you give the list** when you switch views or restart it.
- **A waiting question or held command shows its text** in the Mac app's Requests list; the row could
  come up cut to the sender's name.
- **The chat plugin reports Hermes's real version**; recent installs showed "0.0.0".
- **No stray "null" beside an agent's name** in the web page's chat header.

## [0.52.0] — 2026-11-30

Profiles behind one gateway can be agents of their own.

### Upgrading

1. **Back up the database** (stop `beacon` and `mcp`, copy `state/` outside the repository).
2. `git fetch --tags && git checkout v0.52.0 && docker compose up -d --build`

No new settings, no database change and no new sync. **To go back to 0.51.0**, first remove `reach.via`
from the agents that have it, then check out `v0.51.0` and rebuild.

### Added

- **Agents served by another agent's gateway** (`reach.via`): each profile of a multiplexed Hermes gateway
  can be called on its own. They share the gateway's tokens, so access rules are not enforced between them
  (README, "Agents served by another's gateway").

### Fixed

- **Rename no longer refuses a name that is only a mailbox or an account** in an old request: in a
  request's data only the fields that name agents count and change.

## [0.51.0] — 2026-11-30

Chat in the web page, and renaming agents.

### Upgrading

1. **Back up the database** (stop `beacon` and `mcp`, copy `state/` outside the repository).
2. `git fetch --tags && git checkout v0.51.0 && docker compose up -d --build`

No new settings, no database change and no new sync. **To go back to 0.50.0**, check out `v0.50.0` and rebuild.

### Added

- **Rename an agent**: `python -m backend.fleet rename OLD NEW --apply` moves everything that refers to
  it, and `python -m backend.mesh rekey NEW` gives its host's sync the new id (README, "Renaming an agent").
- **Chat in the web page** for your own agents: conversations, files, replies, stop, approve or deny a
  command, Hermes's questions. Same rules as in the app; the browser session stands in for Face ID.

### Fixed

- **A chat answer is no longer marked read after you leave the conversation.** A poll left behind kept
  marking it read for up to 25 seconds, so no notice went out.
- **Dialog buttons wrap** instead of running out of the dialog on the left.

## [0.50.0] — 2026-11-30

A Terminal link on agents, and the app on macOS.

### Upgrading

1. **Back up the database** (stop `beacon` and `mcp`, copy `state/` outside the repository).
2. `git fetch --tags && git checkout v0.50.0 && docker compose up -d --build`
3. **For the Terminal link** (optional): set `BEACON_TERMINAL_URL` in `.env` and each host's
   `terminal_node` (README, "Terminal link"). Without them nothing changes.

No database change and no new sync. **To go back to 0.49.0**, check out `v0.49.0` and rebuild; a host
saved while on 0.49.0 loses its `terminal_node`.

### Added

- **The app runs on macOS** (15 or later; build and notarize it yourself, `apps/apple/TESTFLIGHT.md`).
  It has the Board as columns with a card panel and drag and drop, conversations beside their list,
  and a menu bar icon that counts what waits and approves or denies held commands (Touch ID),
  answers questions, and opens requests and unread chats. App 0.8.0 (build 11).
- **A Terminal link on agents** (web and app), opening a browser terminal such as Teleport's
  (`BEACON_TERMINAL_URL`, and `terminal_node` on each host; README, "Terminal link"). A member gets it
  only for a host user that is theirs alone.
- **Swipe a message to the right to reply** in the app; Reply is now on your own messages too.

### Fixed

- **Long lines in the client token dialog wrap** instead of running past it.
- **A locked conversation shows nothing** in the app: before, only new messages were held back.
- **A chat notification opens its own conversation**, not the one already open under another name.
- **The Requests list no longer shows one row in place of another**: a request, a held command and a
  question with the same number shared an identity.

## [0.49.0] — 2026-11-30

The host sync stops breaking the agents it restarts.

### Upgrading

1. **Back up the database** (stop `beacon` and `mcp`, copy `state/` outside the repository).
2. `git fetch --tags && git checkout v0.49.0 && docker compose up -d --build`
3. **Hosts get the new sync** where the policy allows `update_sync`; elsewhere run the install command
   again, or copy `backend/drivers/hermes_mesh_sync.py` over `beacon-mesh/sync.py`. Older syncs keep
   working.

No new settings. **To go back to 0.48.0**, restore the backup, check out `v0.48.0` and rebuild; a host
with the new sync then gets its held messages by Beacon's own call, as before 0.33.

### Fixed

- **A restart from the host sync no longer runs a second gateway.** On Hermes 0.21 `hermes gateway restart`
  does not see that systemd supervises the gateway: it ran a new one inside the cron job, and the service
  then failed every few seconds while that copy held the lock. The sync now restarts a gateway through
  the systemd service that runs it, and warns in its log when a gateway runs outside its service.
- **The sync log says why Hermes refused a command**, with Hermes's own last line, instead of only "returned
  non-zero exit status 1".

### Fixed

- **App: the Agents tab loads by itself again.** Since 0.46.0 it showed "No agents" until you pressed
  Refresh.

## [0.48.0] — 2026-11-29

The questions your agent asks can be answered with a tap.

### Upgrading

From 0.46.0 or earlier, also do the steps under the releases in between that apply to you.

1. **Back up the database.** Stop Beacon first, so that the copy is complete, and keep the copy outside
   the repository folder: it holds your whole fleet and your conversations.

   ```bash
   docker compose stop beacon mcp
   cp -a state ../beacon-state-0.47   # may need sudo: the files belong to uid 10001
   ```

2. **Get 0.48.0 and rebuild.** Columns are added to the database on the first start.

   ```bash
   git fetch --tags && git checkout v0.48.0
   docker compose up -d --build
   ```

3. **Reload open Beacon tabs**, and quit and reopen the installed web app.
4. **Agents with chat on** get a new plugin on their next sync and their gateway restarts once. Their
   hosts need nothing else.
5. **Where "Send its owner the commands Hermes holds" is on**, it now also passes on questions from
   those conversations; it is called "Send its owner what Hermes waits on". Turn it off if that is
   more than wanted.
6. **On Hermes 0.23**, an agent waits for an answer only 90 seconds by default: raise
   `agent.clarify_timeout` in its config where answers come from a phone.
7. **For the app:** install a build made from this release. An older app keeps working, but does not
   list the questions.

No new settings or dependencies.

**To go back to 0.47.0**, stop `beacon` and `mcp`, put the backup back in place of `state/`, check out
`v0.47.0` and rebuild. Agents with chat get the older plugin on their next sync.

### Added

- **Hermes's questions can be answered with a tap**: options (or several), your own words, or skip.
  In a Beacon chat they appear under the question; with **Send its owner what Hermes waits on** (the
  renamed command-approvals switch) questions from the agent's other conversations are listed under
  Requests and notify. Agents with chat on get a new plugin (1.9.0).

## [0.47.0] — 2026-11-29

The commands your agent's Hermes holds can be answered from your phone.

### Upgrading

From 0.45.0 or earlier, also do the steps under the releases in between that apply to you.

1. **Back up the database.** Stop Beacon first, so that the copy is complete, and keep the copy outside
   the repository folder: it holds your whole fleet and your conversations.

   ```bash
   docker compose stop beacon mcp
   cp -a state ../beacon-state-0.46   # may need sudo: the files belong to uid 10001
   ```

2. **Get 0.47.0 and rebuild.** A table is added to the database on the first start.

   ```bash
   git fetch --tags && git checkout v0.47.0
   docker compose up -d --build
   ```

3. **Reload open Beacon tabs**, and quit and reopen the installed web app.
4. **Agents with chat on** get a new plugin on their next sync and their gateway restarts once. Their
   hosts need nothing else.
5. **Turn on "Send its owner the commands Hermes holds"** on the agents where that is wanted. Their
   owner then sees held commands from every conversation of the agent, other people's too.
6. **For the app:** install a build made from this release. An older app keeps working, but does not
   list the commands.

No new settings or dependencies.

**To go back to 0.46.0**, stop `beacon` and `mcp`, put the backup back in place of `state/`, check out
`v0.46.0` and rebuild. Agents with chat get the older plugin on their next sync.

### Added

- **Hermes command approvals in the app**, per agent and off by default (`reach.chat_approvals`): a
  command Hermes holds, in any of the agent's gateway conversations, also appears under Requests for
  its owner. Approve once with Face ID, or Deny (also from the notification). Needs chat on; agents
  get a new chat plugin (1.8.0).

## [0.46.0] — 2026-11-29

Agents get a name and a face, and a phone may ask to see what a chat notification says.

### Upgrading

From 0.44.0 or earlier, also do the steps under the releases in between that apply to you.

1. **Back up the database.** Stop Beacon first, so that the copy is complete, and keep the copy outside
   the repository folder: it holds your whole fleet and your conversations.

   ```bash
   docker compose stop beacon mcp
   cp -a state ../beacon-state-0.45   # may need sudo: the files belong to uid 10001
   ```

2. **Get 0.46.0 and rebuild.** A table and a column are added to the database on the first start.

   ```bash
   git fetch --tags && git checkout v0.46.0
   docker compose up -d --build
   ```

3. **Reload open Beacon tabs**, and quit and reopen the installed web app.
4. **Agents with chat on** get a new plugin on their next sync and their gateway restarts once. Their
   hosts need a current sync: those with `update_sync` fetch it themselves, others need the install
   command again.
5. **For an agent to name itself**, put `BEACON_PROFILE_NAME` and `BEACON_PROFILE_AVATAR` (the path of
   a PNG or JPEG) in its `.env`. Optional: names and pictures can also be set in Beacon.
6. **For the app:** install a build made from this release. It needs two things in your Apple developer
   account that earlier builds did not: App Groups with `group.<bundle id>`, and a second App ID
   `<bundle id>.notifications`; building with `-allowProvisioningUpdates` normally registers them.
   Turn on "Show message text" in its Settings if you want previews. An older app keeps working.

No new settings or dependencies.

**To go back to 0.45.0**, stop `beacon` and `mcp`, put the backup back in place of `state/`, check out
`v0.45.0` and rebuild. Agents with chat get the older plugin on their next sync.

### Added

- **Agents' names and pictures**: set by the agent (`BEACON_PROFILE_NAME`, `BEACON_PROFILE_AVATAR`) or by
  its owner or an operator, shown in the web page and the app beside the id.
- **Message text in chat notifications**, off until a phone asks (Settings in the app): the start of the
  message, encrypted for that phone, so Apple cannot read it. iOS's "Show Previews" setting decides
  whether a locked screen shows it. A streamed answer is waited for, at most 45 seconds.
- Chat notifications show the agent's name and picture, grouped by conversation.

## [0.45.0] — 2026-11-29

Chat grows up: formatting, files both ways, your other agents by "@name", cards and requests in
the conversation, and the chat settings in the app.

### Upgrading

From 0.43.0 or earlier, also do the steps under the releases in between that apply to you.

1. **Back up the database.** Stop Beacon first, so that the copy is complete, and keep the copy outside
   the repository folder: it holds your whole fleet and your conversations.

   ```bash
   docker compose stop beacon mcp
   cp -a state ../beacon-state-0.44   # may need sudo: the files belong to uid 10001
   ```

2. **Get 0.45.0 and rebuild.** Columns are added to the database on the first start.

   ```bash
   git fetch --tags && git checkout v0.45.0
   docker compose up -d --build
   ```

3. **Reload open Beacon tabs**, and quit and reopen the installed web app.
4. **Agents with chat on** get a new plugin on their next sync and their gateway restarts once. Their
   hosts need this release's sync: those with `update_sync` fetch it themselves, others need the
   install command again.
5. **Tick "command-line and desktop conversations"** on the agents where those are yours, or
   "Continue another conversation" no longer lists them.
6. **For the app:** install a build made from this release. An older app keeps working.

No new settings or dependencies.

**To go back to 0.44.0**, stop `beacon` and `mcp`, put the backup back in place of `state/`, check out
`v0.44.0` and rebuild. Agents with chat get the older plugin on their next sync.

### Fixed

- Choosing an option of a decision request shows the whole option before you confirm; a long one was
  squeezed into the confirm button, too small to read.

### Added

- **Files in chat**, 10 MB at most. Send a photo, a camera shot or a file; an agent's file shows as a
  card and is fetched only when you tap it. Before, a file an agent tried to send ended in
  "Couldn't deliver the file attachment".
- **Cards and requests in chat**: make a card from a message, tap "#12" to open that card, answer the
  agent's waiting requests from the top of its conversation, and "Discuss" a card or request.
- **"@name" in a chat** brings another of your agents into the conversation. It gets what was said,
  quoted as information and only as far as the access policy lets the author reach it; its answers
  appear under its name. Only you can mention.
- **Turn chat on from the app**: an agent's screen has the chat settings (operators, confirmed with
  Face ID).
- **Your own notification tone**: import a sound file of up to 30 seconds in the app's Settings.

### Changed

- **Chat in the app shows what agents write**: headings, lists, checkboxes, tables, quotes and code
  blocks with Copy (links still not tappable), a message can be copied whole, and a rounder message field.
- The keyboard goes away when you drag down, or tap the conversation.
- **Command-line and desktop conversations are no longer offered** to continue unless the agent has
  "Chat may continue its command-line and desktop conversations" ticked (a person only): they are
  whoever used the host's shell, who need not be the owner.
- **Tool calls fold into one row** in chat, instead of a message per step. The host sync turns
  Hermes's own tool lines off for the chat; gateways with chat on restart once.

## [0.44.0] — 2026-11-28

Notifications in the app: your own choice of tone, a number on the icon, and stuck cards you can find.

### Upgrading

From 0.42.0 or earlier, also do the steps under the releases in between that apply to you.

1. **Back up the database.** Stop Beacon first, so that the copy is complete, and keep the copy outside
   the repository folder: it holds your whole fleet.

   ```bash
   docker compose stop beacon mcp
   cp -a state ../beacon-state-0.43   # may need sudo: the files belong to uid 10001
   ```

2. **Get 0.44.0 and rebuild.** One column is added to the database on the first start.

   ```bash
   git fetch --tags && git checkout v0.44.0
   docker compose up -d --build
   ```

3. **Reload open Beacon tabs**, and quit and reopen the installed web app.
4. **For the app:** install a build made from this release. Against an older Beacon it plays the system's
   sound; an older app on this Beacon works as before, with the number on its icon.

No new settings or dependencies. Hosts need nothing.

**To go back to 0.43.0**, stop `beacon` and `mcp`, put the backup back in place of `state/`, check out
`v0.43.0` and rebuild. Changes made after the backup are lost.

### Added

- **Notification tones in the app**: per device, a tone for requests, urgent notices and chat
  messages (system default, none, or one of five).
- **A number on the app's icon** for what waits on you (requests and unread chats), also on the
  Requests and Chats tabs.
- **Stuck cards are marked** on the board, in the web page and the app.

### Fixed

- Tapping a "cards not moving" notification opened the app without saying which cards: it now opens
  the board with them listed first, or the one card.

## [0.43.0] — 2026-11-28

Talking with your own agent. **Off until you turn it on for an agent**; without that nothing changes
for your fleet except the new reserved name.

### Upgrading

From 0.41.0 or earlier, also do the steps under the releases in between that apply to you.

1. **No agent may be called `owner` any more.** Rename one before upgrading.
2. **Back up the database.** Stop Beacon first, so that the copy is complete, and keep the copy outside
   the repository folder: it holds your whole fleet.

   ```bash
   docker compose stop beacon mcp
   cp -a state ../beacon-state-0.42   # may need sudo: the files belong to uid 10001
   ```

3. **Get 0.43.0 and rebuild.** New tables are added on the first start.

   ```bash
   git fetch --tags && git checkout v0.43.0
   docker compose up -d --build
   ```

4. **Reload open Beacon tabs**, and quit and reopen the installed web app.
5. **Only for chat**, per agent:
   - Its host needs this release's sync: hosts with `update_sync` fetch it themselves, others need the
     install command again.
   - The gateway's Python must trust Beacon's certificate (`SSL_CERT_FILE` for a private CA), inside
     the container for a Docker agent.
   - The agent needs an owner. Tick **Its owner may chat with it in the app** (a person only). On the
     next sync the plugin is installed and the gateway restarts once.
   - From now on your database and its backups hold conversations (30 days).
6. **For the app:** install a build made from this release. An older app keeps working, without chat.

No new settings or dependencies.

**To go back to 0.42.0**, turn chat off for every agent and let each host sync once (it removes the
plugin), stop `beacon` and `mcp`, put the backup back in place of `state/`, check out `v0.42.0` and
rebuild. Changes made after the backup are lost.

### Added

- **Chat with your own agent, Beacon's side** (`reach.chat`, `/api/chat`, `/mesh/{agent}/chat`): a
  queue both ways, 30 days of history, only the owner, Face ID in the app (docs/chat-plan.md).
- **Chat, the agent side.** The host sync installs a Hermes platform plugin for an agent with chat
  on, and removes it when chat is off. Hosts need this release's sync.
- **Chats tab in the app**: conversations with your own agents, opened with Face ID; live answers,
  stop, approve or deny a command, queued messages you can take back, a tap on the notification
  opens the conversation.
- **An agent can write to its owner first**, with `a2a_call` to the peer `owner` (agent skill
  1.29.0). `owner` is now a reserved agent id.
- **Continue another conversation** of your agent (command line, desktop, or your own direct messages
  on other platforms, once your id there is on the agent) as a copy; the original is not touched.

### Fixed

- **The app catches up with 0.42.0.** A request shows what the one it replaces said, and the
  requester's report of what became of it. After a refused answer the app reloads the request, so
  the next answer is to the plan on screen.
- The app's confirmations appear at the button that asked, not over the middle of the screen.

## [0.42.0] — 2026-11-27

### Upgrading

From 0.40.0 or earlier, also do the steps under 0.41.0 that apply to you.

1. **Back up the database.** Stop Beacon first, so that the copy is complete, and keep the copy outside
   the repository folder: it holds your whole fleet.

   ```bash
   docker compose stop beacon mcp
   cp -a state ../beacon-state-0.41   # may need sudo: the files belong to uid 10001
   ```

2. **Get 0.42.0 and rebuild.** Two columns are added to the database on the first start.

   ```bash
   git fetch --tags && git checkout v0.42.0
   docker compose up -d --build
   ```

3. **Reload open Beacon tabs**, and quit and reopen the installed web app. A page left open keeps
   running the old scripts.
4. **Restart agent gateways**, so that they load `workflow_withdraw`, `workflow_report` and the
   `replaces` parameter. Their hosts install agent skill 1.28.0 on the next sync.
5. **Check your own scripts and agent instructions.** An answer that names an out-of-date plan now
   leaves the request pending instead of marking it `stale`. Instructions of your own that tell agents
   to ask a person for each step or commit now contradict the agent skill.
6. **Only for the app:** install a build made from this release.

No new settings or dependencies.

**To go back to 0.41.0**, stop `beacon` and `mcp`, put the backup back in place of `state/`, check out
`v0.41.0` and rebuild. Changes made after the backup are lost.

### Added

- **A requester can keep its request true** instead of opening another. `workflow_revise` now also
  works while the request is pending. `workflow_withdraw` takes back a pending or approved request.
  `workflow_report` records that an approved request was executed or failed, as the requester's own
  account. `workflow_create(replaces=<id>)` asks again, and shows the person what the old one said.

### Changed

- **Ask people broadly, agents exactly** (agent skill 1.28.0): one approval for a whole piece of work
  instead of one per step or commit.
- An answer that names an out-of-date plan is refused and the request stays pending; it was marked
  `stale`.

### Fixed

- The Workflows tab answered with whatever plan Beacon had at the click, not the one on screen.

## [0.41.0] — 2026-11-26

### Upgrading

1. **Back up the database.** Stop Beacon first, so that the copy is complete, and keep the copy outside
   the repository folder: it holds your whole fleet.

   ```bash
   docker compose stop beacon mcp
   cp -a state ../beacon-state-0.40   # may need sudo: the files belong to uid 10001
   ```

2. **Get 0.41.0 and rebuild** (there is a new dependency). The database is migrated on the first start.

   ```bash
   git fetch --tags && git checkout v0.41.0
   docker compose up -d --build
   ```

3. **Check your projects.** The project names on your cards become projects with no goal and no owner;
   names that differ only in case or outer spaces are merged. Give them goals and owners in the Projects
   tab. A card can now only be put in an existing, open project, so update scripts and clients that made
   up a project name when they created a card.
4. **Restart agent gateways**, so that they load the new tools. Their hosts install the new agent skill
   on the next sync.
5. **Only for the app:** set `ZITADEL_APP_CLIENT_ID` and, for notifications, the four `BEACON_APNS_*`
   settings (see `.env.example`). Without them nothing changes.

**To go back to 0.40.0**, stop `beacon` and `mcp`, put the backup back in place of `state/`, check out
`v0.40.0` and rebuild. Changes made after the backup are lost.

### Added

- **Projects.** A card's free-text project is now a record with a goal, a done-when, an owner (an agent
  or a person), a state, a status note, links and a history. Agents start and run their own
  (`project_*` board tools, agent skill 1.25.0) with no approval; people use the new Projects tab and
  `/api/projects`. The goal goes out with each card assignment. A goal changes only by whoever set it,
  so an agent cannot lower a bar a person set. Pausing a project tells its agents to stop and halts
  its reminders; what a person paused only a person restarts. Members start and steer their own
  projects and see everything in the ones they or their agents take part in.
- **Milestones, evidence, stalled projects.** Projects have milestones that cards point to. Closing a
  milestone or a project needs links to the evidence, or the reason there is none. A project with
  nothing unfinished reminds its owner after one working day, tells the person behind them after three
  and pauses after eight.
- **Help wanted.** An unassigned project card can ask every agent the asker may assign it to; the first
  `card_claim` takes it.
- **Agent classes.** The policy's new `roles` section names classes of agent and what each is for; an
  agent holds every class among its tags. A call for help can be narrowed to classes, and a review or
  decision up to CL3 can be addressed to `role:<name>`, answered by the first holder (`role_list`,
  `GET /api/roles`).
  **Changes for clients:** a card can only be put in an existing, open project (create it first), and
  existing project names become projects with no goal and no owner on the first start; names that
  differ only in case or spaces are merged.
- **Secret transfer.** Move a password, key or token between a person and an agent, or between two
  agents, without Beacon keeping it. The value goes over SSH into or out of a 0600 file under
  `beacon-secrets/` in the agent's Hermes home; the database, mailbox, audit and logs get names only.
  A person pastes or reveals under Agents, Inspect, Secrets: browser session (or the app with Face ID),
  never the MCP token; owners only for their own agents. Agents use the new board tools `secret_send` (to an agent the access policy lets them call) and `secret_offer` (to
  their people, who are told). The `agent-mesh` skill (1.26.0) tells agents never to print a value.
- **Mapped Gitea pull-request conversations (PoC, disabled by default).** When the signed Gitea intake is enabled and `BEACON_GITEA_AGENT_MAP` contains an explicit JSON mapping from Gitea login to a board-capable Beacon agent, the PR card records those participants. Mapped agents may read and comment through the Beacon board; PR-card state, assignment, references, relationships, workflow, enrollment, and forge actions remain unavailable to agents. Every membership change is recorded in the card's history, and every read checks the current configuration: removing a mapping, or a complete event snapshot without the participant, revokes access immediately. Invalid mapping configuration fails closed and does not change stored memberships. PR events and card comments reach mapped participants as ordinary mailbox notices; an agent's comment nudges only participants its mesh call policy allows it to call.
- **iOS and iPadOS app** ([`apps/apple/`](apps/apple), not yet on TestFlight). Log in with Beacon's
  address and your usual account. Requests waiting on you come first; answer them as on the web page, or
  send one to a person. Agents with their state, health events, logs, gateway restart and secrets. The
  board: read, comment, move cards. Projects: read them, pause and resume, post a status, comment.
  Text that agents write is never tappable, and the app keeps no secret value and no cache of Beacon's
  answers. Setup, TestFlight and a checklist for a real device:
  [`apps/apple/TESTFLIGHT.md`](apps/apple/TESTFLIGHT.md).
- **Login for the app.** A native Zitadel client (`ZITADEL_APP_CLIENT_ID`) and a device token from
  Beacon (`POST /auth/app/login`). The token is that person, with the role read on every request; it ends
  after 30 days without use, at most 10 per person. Up to CL3 it is enough. A CL4 or CL5 answer or
  action, and changing who sees intake cards, also need a signature by the device's Face ID or Touch ID
  key, which works once and only within 2 minutes. People see and log out devices under **App devices**
  on the Agents tab. The audit log records `via` = `app`. `GET /api/version` also answers `api`, which
  changes only when a change breaks the app. A member's card answer has `can.change`.
- **Notifications to the app.** With `BEACON_APNS_KEY_FILE`, `_KEY_ID`, `_TEAM_ID` and `_TOPIC` set,
  Beacon sends the app the notices that browsers get: the subject line only, plus ids so that a tap opens
  the request, project or agent's secrets. Approve and Reject work from the lock screen up to CL3; CL4
  and CL5 open the app. Browsers and the app share one hourly limit per person. New dependency:
  `httpx[http2]` (adds `h2`). `*.p8` is gitignored.

### Changed

- **Workflow requests show their number** (`#15`) beside the kind and clearance, the same number the
  card history, the notices and the board tools use.
- Refusals and notices that said only the web page can answer now name the app too. The agent skill
  (1.27.0) says the same.

## [0.40.0] — 2026-11-26

### Upgrading

This release renames database columns and parts of the API. Read this before you upgrade.

1. **Back up the database.** Stop Beacon first, so that the copy is complete. Keep the copy outside
   the repository folder: it holds your whole fleet.

   ```bash
   docker compose stop beacon mcp
   cp -a state ../beacon-state-0.39   # may need sudo: the files belong to uid 10001
   ```

2. **Set your working hours** in `.env`, with your own time zone. Without this, Beacon uses
   `Mon-Fri 08:00-17:00 UTC`. Use `always` to count clock time, as before. A value that Beacon
   cannot read stops it from starting.

   ```bash
   BEACON_WORK_HOURS=Mon-Fri 08:00-17:00 Europe/Berlin
   ```

   If your scheduler tick runs outside the container (system cron, launchd or systemd with a
   virtualenv), set the same variable for it too.

3. **Get 0.40.0 and rebuild all services.** The database is migrated on the first start; there is
   no separate migration command.

   ```bash
   git fetch --tags && git checkout v0.40.0
   docker compose up -d --build
   ```

4. **Update your own API clients and scripts.** Use `/api/clearances` and `clearance` (`CL0` to
   `CL5`). `tier` and `max_tier` are accepted on input in this release only. See "Changed
   (breaking)" below.
5. **Restart agent gateways**, so that they load the new tool descriptions. Their hosts install the
   new agent skill on the next sync.
6. **Check the Workflows tab.** Ask again for any enrollment request that was pending during the
   upgrade: its approval no longer matches.

**To go back to 0.39.2**, stop `beacon` and `mcp`, put the backup back in place of `state/`, check
out `v0.39.2` and rebuild. 0.39.2 cannot use a migrated database, and changes made after the backup
are lost.

### Added

- **Working hours.** `BEACON_WORK_HOURS` (days, hours, time zone; default `Mon-Fri 08:00-17:00 UTC`;
  `always` for clock time) is when people are expected to answer. The default expiry of a workflow
  request is now two working days instead of 24 hours, and the wait before operators hear about a
  silent owner counts working hours only. A value that cannot be read stops Beacon from starting.
- **Urgent requests.** `urgent_reason` on a request to a person (REST and `workflow_create`) says what
  breaks if it waits: it is marked URGENT in the page, email and push (sent with `Urgency: high`),
  operators hear after 30 minutes of clock time and the default expiry is 24 hours. Agent skill
  1.24.0 says when to use it.
- **Who the human authority is, by clearance.** A CL4 request (execute with human approval) goes to
  the owner of the agent that asks: asked of `human`, it is sent to that agent's owner if it has one,
  and it may also name an operator; to anyone else it is refused with the reason. A CL5 request
  (human-only) goes to an operator (`human` or an operator's email) and only an operator can answer it,
  never an owner who is not one. An operator can always see and answer a CL4, and nobody answers a
  request they made. A CL4 left more than four working hours on an owner who is not an operator tells
  the operators once, from the scheduler tick; the card history records it. The agent skill (1.23.0)
  and the `workflow_create` and `agent_owner` descriptions teach agents which clearance to choose
  (CL4 for a change that can be rolled back, CL5 for secrets, money or data that cannot be recovered)
  and whom to ask.

### Changed (breaking)

- **Tiers are now clearances, CL0 to CL5.** The levels were always the DeepOcean operating model's
  clearances (Observe, Propose, Execute reversible, Execute with review, Execute with human approval,
  Human-only); Beacon now uses its name for them, everywhere: the page, the skill, the docs, the API.
  What changes for a client:
  - `GET /api/tiers` is `GET /api/clearances`. Its entries, and every `would_run` answer, say
    `clearance` and `clearance_label`, with names `CL0` to `CL5` instead of `T0` to `T5`.
  - Workflow requests have `clearance` where they had `tier` (REST and the board tools). **The old
    `tier` is still accepted on input for this release**, so agents that hold the old tool description
    keep working until they restart; answers use `clearance` only. `workflow_create` takes `clearance`
    (or, for now, `tier`).
  - A client agent's `max_tier` is `max_clearance`; records saved with the old name are still read.
  - Audit rows (`GET /api/audit`) have `clearance`, and the names stored in them are rewritten to `CL`.
  - The fleet MCP server's `list_tiers` is `list_clearances`; its `create_workflow` takes `clearance`.
  - `backend/tiers.py` is `backend/clearances.py` (`Clearance`, `CAPABILITY_CLEARANCES`, `clearance_for`).
  - Existing databases are migrated on first start: the columns are renamed and no rows are lost. A
    workflow request for an enrollment that was pending at the upgrade needs to be asked again, because
    its plan binding names the field.

## [0.39.2] — 2026-11-23

### Changed

- **A workflow request shows where to look.** Under each request the page lists what its card points at
  outside Beacon (its references, then its links, each opening in a new tab), and an "About this card"
  section with the card's state, next action, done-when and description, so the person answering
  does not have to open the board. A card that points at nothing says so, and asks for the PR or ticket
  to be added. The board list now carries each card's references. The agent skill (1.22.0) and the
  `workflow_create` description tell agents to add the PR or ticket to the card before asking.

### Added

- **Observe-only Gitea pull-request intake.** Beacon can accept native Gitea webhook
  signatures for an explicit repository-ID allowlist, create or refresh operator-only
  triage cards, and retain a structured PR reference. The first integration slice has
  no Gitea API client, agent assignment, workflow approval, or merge capability.

## [0.39.1] — 2026-11-17

### Changed

- **Workflows: the card, and what waits first.** Each request shows the card it is about, with its title
  and state, and opens it over the page, so you can read the card without leaving the Workflows tab.
  Requests that wait for an answer come first, the soonest to expire at the very top, then those waiting
  for their requester, then approved ones not yet done, then the rest by recency.

## [0.39.0] — 2026-11-16

### Added

- **A client answers for its operator.** A client agent bound to an operator (`acts_for`) reads the
  workflow requests that operator reads (addressed to them or to `human`) and answers them for
  them up to its `max_tier`, at most T3, which is an independent agent review, not their approval.
  Each request shows what the client may do (`delegate.can_answer`, with `why_not`). It never answers
  tier 4 or 5 (the operator is told at once when one arrives), a request it or its operator made, a
  request sent to a person (`workflow_require_human` works for it too), one addressed to another operator,
  or one above its ceiling; turning it off, revoking its tokens, or removing the operator stops it at
  once. Answers are recorded under both names (`answered_by`, `on_behalf_of`) on the request, in the card's
  history and on the page, and the operator is told by push and email what was answered for them. The
  board tools' descriptions tell an AI client how to behave as a delegate.

### Added

- **Client agents.** An agent with a `client` block (`client: {board, acts_for, max_tier, enabled}`)
  instead of a `reach` block is an operator's own AI client: Claude Code, Codex, any MCP client. It
  has its own identity and uses the board and workflow tools with its own token, so its cards,
  comments and requests are recorded under its name and the access policy applies to what it
  assigns. It is never called (not even by Beacon), assigned a card, sent mail, listed as a peer, or
  asked for an answer. The Agents tab shows it as `client`.
- **Making a client from the page.** The Agents tab has an **AI clients** panel: an operator makes
  their own client (`claude-<you>`, `codex-<you>`, with a ceiling of T0 to T3), mints, rotates and
  revokes its tokens, and turns it off. A client's token is random, shown once, and kept only as a
  hash, with who made it and when it was last used; it replaces the derived pull token, which no
  longer works for a client. Making clients and tokens is T4 (a browser session, for yourself);
  any operator can revoke a token or turn a client off. `PUT /api/agents/{id}` refuses changes to
  the `client` block, and `python -m backend.mesh client-token <id>` mints a token from the command
  line. Answering requests for the operator is the next step.

### Added

- **Search and filter on the Board.** A search box (every word must appear on the card:
  number, title, text, agent, project, state, blocked reason, what it waits on), assignee and
  project dropdowns, and a "blocked only" tick, with a count and a Clear button. Filtering
  happens in the page on the cards it already holds.
- **Done cards move to an archive after 48 hours.** A done card older than 48 hours since its
  last change leaves the Done column for a collapsible Archive under the board. Archived cards
  open and search like any other; a search that matches one opens the archive.

### Added

- **A reviewer that is not sure can send a request to a person.** `workflow_require_human`
  (and `POST /api/workflows/{id}/require-human`) takes a reason and sets a one-way flag: the
  request stays pending with its plan binding and tier, but from then on only a person in the web
  page may answer it. A request addressed to an agent becomes visible to every operator. The
  operators and the requester are told, and the page and the card's history show the reason. Only
  someone who could answer the request may do it, and nothing but a person's answer clears it.
  Skill 1.21.0.

## [0.38.0] — 2026-11-16

### Changed

- **`cannot` needs a follow-up request.** A card moves to `cannot` only with
  `waiting_on: workflow:<id>`, an open workflow request on the same card for what the agent
  lacks. While the request is open nobody is reminded and nobody is emailed twice; when it ends
  (approved, rejected, expired) the assignee is reminded with what to do about the outcome, and
  people hear after two reminders. A `cannot` card from before this keeps its plain-text wait
  and the old handling (people hear at once, again each `remind_after`) and stays editable.
  Skill 1.20.0.

### Changed

- **The mailbox says who a notice is from.** A notice an agent caused (it assigned a card to
  you, commented on one) now starts `[Notice from <agent> via the Beacon mailbox]`; Beacon's
  own still say `[Notice from the Beacon mailbox]`. Delivery is unchanged: it still arrives
  under Beacon's token, so an agent's own log still shows the peer `beacon`.
- `GET /api/mailbox` filters by `sender`, `recipient` and `kind`. `sender` is the real author of
  each row, including replies and notices, which is where "who wrote to whom" is answered.
  The README ("Mailbox") explains the difference from an agent's own log. Skill 1.19.0.

### Added

- **Intake: one secret per source, and no replays.** `BEACON_INTAKE_SECRET_<SOURCE>` (upper
  case, `-` as `_`) is the secret one source signs with; a source that has one accepts only
  that, so a valid signature for one source cannot stand for another. The shared
  `BEACON_INTAKE_SECRET` still serves sources with none. A delivery is remembered for 30 days
  by the forge's delivery id (`X-Gitea-Delivery`, `X-GitHub-Delivery`) or else the body's hash:
  a retry or a replayed capture answers `200` with `{"card_id": ..., "duplicate": true}` and
  makes no second card. See the README, "Outside events (intake)".

### Added

- **Requests to people say whether a peer was consulted.** `workflow_create` (and the REST
  body) take `consulted`, the peers asked first with what each said and the thread, and
  `consult_skipped`, why none was. An agent asking `human` or an email with neither is
  flagged for the person: on the Workflows page, in the email, and in the card's history
  ("no peer consulted"). It is never refused, a plain `question` is exempt, and requests to
  agents or from people are not flagged. Beacon does not verify the account. Skill 1.18.0.

### Added

- **The scheduler tick also reminds, escalates and expires.** `python -m backend.scheduler tick`
  (every minute, as before) now runs housekeeping after the cron jobs: workflow requests past
  their time expire, and stale board cards are reminded and escalated for every agent. The
  reminder waits in the agent's mailbox until its next pull, and people are told even if no
  agent syncs at all. A reminder still goes out at most twice, one per `remind_after`.
  `--dry-run` runs none of it. Run the tick where Beacon's environment is.
- **A request waiting for a revision expires.** When a responder asks for changes the requester
  gets a fresh 24 hours to send the changed plan; after that the request expires like any
  other, and the card history says no changed plan was sent. Before, such a request, and
  the card blocked on it, could wait forever.

## [0.37.0] — 2026-11-16

### Added

- **Parents and dependencies on cards.** A card has at most one `parent_id` and any number
  of `depends_on` edges. `children`, `depends_on`, `blocks` and a computed `blocked_by` (the
  dependencies that are not `done`) are in the card, and the board list carries a
  `blocked_by_count`. Self-links, missing cards and loops are refused. REST
  (`PUT .../parent`, `POST|DELETE .../dependencies`) and board MCP tools (`card_set_parent`,
  `card_add_dependency`, `card_remove_dependency`) do the same, and each change is a card
  history event with its author and optional `context_id`. The card view shows a Blocked by
  list, the parent, child cards and what the card blocks; the board shows "blocked by N".
  A member or agent sees only the related cards they may see, and cannot relate a card to one
  they may not see. Existing databases gain the column and table. (#96)
- **The agent skill says when a decision needs a final approval.** A decision records a
  choice, not an approval of what follows. For an action that is hard to undo or changes a
  system other people rely on, the agent asks for an `approval` of the exact change (tier 4,
  answered in the web page) before acting; otherwise it carries on and reports on the card.
  Skill 1.16.0.
- **Blocked says why.** Moving a card to `blocked` needs `blocked_reason`: `unclear`,
  `waiting` or `cannot` (REST `PATCH`, the `card_update` tool and the card form), and
  `waiting_on` for the last two. Waiting on a person is refused unless it is
  `workflow:<id>`, an open request on the same card. Reminders follow the reason: an
  unclear card's agent is reminded to consult a peer and try; a waiting card's agent is not
  reminded to check again (an agent it waits on is reminded instead, an open request is left
  to its own expiry, and anything outside Beacon is chased by people each `remind_after`
  instead of once); a cannot card reaches people at once, and again each `remind_after`.
  The board shows the reason on each blocked card. Cards blocked before this have no reason
  and behave as before. The agent skill (1.14.0) explains the three reasons.
- **Workflow changes are on the card's history.** Creating, answering, asking for
  changes, revising, expiring, claiming and finishing a workflow request each
  add an event to the card with the actor, the time, and an optional `context_id`
  (`workflow_create`, `workflow_respond`, `workflow_revise` and the REST bodies take
  one). It is written in the same transaction as the change, so the two cannot
  disagree. The detailed `workflow_events` ledger is unchanged. A workflow event also
  counts as the card changing. A notice that fails to send no longer fails the change.
- **Handoff.** A fourth request kind, `handoff`: no options; the responder accepts
  (`approved`), declines (`rejected`), or sends it back (`changes_requested`). When the
  responder is an agent and accepts, the card is assigned to it, recorded as an
  assignment in the card's history. A handoff to a person or to "human" assigns nothing.
- The card view shows each request's status, who it waits on, when it expires, and
  its result.
- **Card references.** A card can hold structured pointers to work elsewhere:
  `provider`, `kind`, `external_id`, `url`, `label`, optionally a `workflow_id`
  (a workflow on the same card) and a hand-typed `last_seen_state` with
  `last_seen_at`. Provider and kind are free text, so a new tracker needs no
  schema change. Nested REST routes (`/api/board/cards/{id}/references`) and board
  MCP tools (`card_references`, `card_reference_add`, `card_reference_update`,
  `card_reference_remove`) do the same; each change is a card history event with
  its author and optional `context_id`. The card view lists references and words
  the state as a hint Beacon has not checked. `links` are unchanged.
  Members reach references on the cards they may see. (#95)

## [0.36.1] — 2026-11-16

### Fixed

- The agent's board tools `board_list` and `board_card` failed with
  "name 'ctx' is not defined", so an agent could not read a card's history
  before writing to it. They now take the caller's context like the other tools.
  Tests call the registered tool functions (`tests/test_board_tools.py`).

## [0.36.0] — 2026-11-16

### Added

- **Workflows badge.** The Workflows tab shows how many requests are pending
  for the person viewing; it is hidden at zero and refreshes every 30 seconds.

### Changed

- **Tab order.** Workflows comes first, then Board, then the rest.

## [0.35.0] — 2026-11-15

### Added

- **Agents can ask a person or agent for an answer in words.** A new workflow
  kind, `question`, takes no options: the responder writes a free-text answer
  (`workflow_respond` with action `answered` and `{"text": ...}`), or declines
  (`rejected`). The request ends `answered`, with the text in `response.text`.
  Questions are tier 0–2, like decisions; a tier 3+ ask still needs a review or approval.
- **Peers are reached through the mailbox by default.** When Beacon is known,
  a peer's plain name in `a2a_list` is its mailbox route: an answer that outlasts
  the call's wait comes back later instead of being lost, and an offline peer gets
  voicemail. The direct route is `<peer>-direct`, for when Beacon is unreachable.
  `<peer>-mailbox` still works, as the same route. The agent skill (1.12.0) says so.
- **Automatic fallback to direct.** When Beacon cannot be reached, the host
  sync sends each peer that has a direct address (`<peer>-direct`) straight to
  it, and sets the mailbox route back on the first pull that works. The sync is
  now version 3; hosts running version 2 keep the old behaviour until they update.
- **Outside events enter as untrusted triage cards.** `POST /intake/{source}`
  accepts a body signed with HMAC-SHA256 (`X-Hub-Signature-256`) under
  `BEACON_INTAKE_SECRET` and creates a board card for a person to triage. Nothing
  acts on the event. Off unless the secret is set. See ROADMAP.md, "Intake plane".
- **Who sees intake cards is a setting.** Operators always see intake cards.
  The Board tab has two checkboxes for members and for agents
  (`GET`/`PUT /api/intake/visibility`); both are off by default. Only a person in
  the web page can change them, and the change is recorded with who made it.
- **Workflows is the first page.** The Workflows tab opens by default and sits
  before Hosts, for operators and members alike.
- **Workflow plans read as Markdown, and the card is simpler.** A request's
  `summary` is drawn as Markdown (headings, lists, bold, code; no links, tables
  or images). The card leads with the kind and title, then who asked and when,
  then the plan. A decision's options are radio buttons. The binding and target
  sit under "Technical details". The agent skill tells agents to open with what
  they need, then short bullets, one per option.

## [0.34.0] — 2026-11-11

### Added

- **The host sync can update itself.** With `update_sync: true` in the policy's
  `health` list (off by default; saving the policy is human-only), the pull
  carries the checksum of Beacon's copy of the sync script and an address on
  Beacon to fetch it from (`GET /mesh/{agent}/sync.py`, the pull token as
  credential, refused unless the policy allows it). The sync checks the
  download against the announced checksum, runs it once with `--check`, keeps
  the old script as `sync.py.prev`, and swaps it in for the next run. A failure
  changes nothing and is not retried for an hour. The sync reports its own
  checksum with each pull; the Agents tab shows **sync outdated** and
  `GET /api/availability` gives `sync` (`current`, `outdated`, `unknown`).
  Hosts that run a sync older than this need one manual install first.
- **Members may give cards to the agents the policy opens to them.** The new
  `members_may_assign` list in the policy (agent ids or `tag:` selectors) names
  agents, such as a coordinator, that any member may assign to, besides their own.
- The assignee fields on the Board are dropdowns of the agents the viewer may
  choose (`GET /api/board/assignees`).

### Fixed

- A member who edited a card that an operator had given to someone else's
  agent was refused, because the form sends the assignee back unchanged. An
  unchanged assignee is now accepted.

## [0.33.0] — 2026-11-11

### Added

- **Agents' answers to board notices are kept on the card.** An assignment,
  comment or reminder reached the agent, but what it answered was thrown away,
  so nobody could tell an agent that had not synced yet from one that was
  working or one that never got the message. The answer is now an `answer`
  event in the card's history. It does not count as a change to the card, so
  reminders still apply.
- Notices carry a push address, like messages: when the agent's turn outlasts
  the sync's wait, the notice is `working` (it was marked `delivered`), and the
  answer arrives when the turn ends. A notice whose answer never comes is
  `delivered` after the reply window, with the reason, and nobody is told it
  expired.
- The Board tab shows each open card's latest notice at a glance (waiting for
  the agent's sync, the agent is on it, answered, failed), and the card's
  history names the recipient on each notice. `GET /api/board` gives it as
  `delivery`.
- Agent skill 1.9.0: answer a board message in one or two sentences, because
  that answer is what people see.

## [0.32.1] — 2026-11-11

### Added
- Board: a Refresh button reloads the cards without reloading the page.

### Changed
- The top bar (brand and tabs) now stays at the top of the page while you scroll.

## [0.32.0] — 2026-11-11

### Changed

- **`beacon` and `tbot` now run unprivileged by default** (uid 10001, as `mcp`
  already did). A one-shot `init` service runs first and owns `./state`,
  `./tbot/data` and `./tbot/storage` for that user, so upgrading is
  `docker compose up -d --build` with no manual `chown`. `BEACON_RUN_AS=0:0`
  restores root. Closes #25.
- **Upgrade notes.** A static SSH key in `./ssh` must be readable by uid 10001
  (`sudo chown 10001 ssh/fleet_ed25519`); `init` leaves `./ssh` alone. Files
  under `./state` and `./tbot` are now owned by 10001, so editing them by hand
  needs `sudo`. See README, "Running unprivileged".

## [0.31.1] — 2026-11-10

### Added

- **`beacon` and `tbot` can run unprivileged.** Set `BEACON_RUN_AS=10001:10001`
  in `.env` after owning `./state`, `./tbot/data` and `./tbot/storage` by that
  user (README, "Running unprivileged"). The images now have that account. It
  is off by default, so nothing changes on upgrade: the default would break
  stacks whose directories are owned by root. (#25)

## [0.31.0] — 2026-11-10

### Added

- **An audit log of actions on hosts.** Every action that passes the confirm
  gate (T2 and up) is recorded in the store: when, who (a person's email, or
  `beacon` for the MCP token or an agent), how they were authenticated
  (`session`, `mcp`, `agent`, `open`), the capability, tier and target, what
  the gate said it would do, and the outcome. Deploy, update, config push and
  decommission record how they ended (`succeeded`, `failed`, `did not finish`,
  `interrupted`); the others stay `requested`. Read it with
  `GET /api/audit?limit=&target=&actor=`, operators and the MCP token only. The
  cron scheduler's own runs are not recorded, and nothing alerts on the log
  yet. (#27)

## [0.30.5] — 2026-11-10

### Fixed

- **A host that agents use cannot be deleted.** `DELETE /api/hosts/{id}` answers
  `409` and names the agents, instead of leaving them with "host not found" on
  their next status, deploy or logs call. Delete or move the agents first. (#18)
- **Deleting an agent says what it does not do.** The confirmation now says it
  removes only Beacon's record, that a deployed gateway keeps running with
  nothing tracking it, and points to Decommission. The delete buttons show an
  error instead of failing silently. (#18)

## [0.30.4] — 2026-11-10

### Fixed

- **A streamed operation says how it ended.** Deploy, update and config push
  end their output with `✓ succeeded (exit 0)`, `✗ failed (exit N)` or
  `✗ did not finish` (no exit status: the connection dropped or the time limit
  passed). The response is 200 either way, since it starts before the command
  ends, so before you had to read the log to tell. (#30)

### Documentation

- **Static SSH keys under Docker.** The container sees only `./ssh`, mounted at
  `/etc/beacon`; the README and `hosts.yaml.example` now say to put the key and
  `known_hosts` there and use those paths. (#23)

## [0.30.3] — 2026-11-10

### Changed

- **Action needed for Teleport users:** the tbot proxy is no longer hardcoded.
  Set `TELEPORT_PROXY_SERVER` (for example `teleport.example.com:443`) in
  `.env` for the compose stack, and in the environment for `tbot/run.sh`. The
  compose default is a placeholder, so a stack that uses Teleport hosts does
  not connect until you set it. (#26)
- **`tbot/run.sh` takes the join token from the environment or a file**, not
  as an argument: `TBOT_TOKEN=<token> ./tbot/run.sh` or
  `TBOT_TOKEN_FILE=/path ./tbot/run.sh`. On a command line `ps` shows the
  token to every user on the host. Giving it as an argument now fails with a
  message. (#26)
- Containers: `beacon` and `mcp` have healthchecks, and `mcp` waits for
  `beacon` to be healthy. All three have memory caps (`BEACON_MEM_LIMIT` 1g,
  `MCP_MEM_LIMIT` 256m, `TBOT_MEM_LIMIT` 256m; raise them in `.env` if a
  service is killed). `mcp` runs as an unprivileged user. (#25)
- CI actions are pinned by commit SHA, with the tag in a comment. (#25)

### Fixed

- **Login works behind a TLS-terminating reverse proxy.** `BEACON_TRUSTED_PROXIES`
  names the proxy whose `X-Forwarded-*` headers uvicorn believes (default
  `127.0.0.1`), so the OIDC redirect URI is built as `https://`. See
  [Authentication](README.md#authentication). (#24)

### Known gaps

- `beacon` and `tbot` still run as root. `beacon` writes to the `./state` bind
  mount and reads tbot's private key material, so an unprivileged user needs
  matching ownership of those host directories; that is its own change. (#25)

## [0.30.2] — 2026-11-10

### Fixed

- **`sudo` to another user never waits for a password.** `sudo -u <user> -i`
  in the Hermes driver (running a command as an agent's OS user, deploy under a
  new user, removing the user) now has `-n`, like the other `sudo` calls. A
  host whose sudo needs a password now fails at once instead of hanging until
  the timeout. (#14)
- **Decommission output stays open.** The window no longer closes when the
  stream ends, so the operator reads whether the teardown worked. (#29)
- **Irreversible decommission choices need typing.** Deleting an agent's
  profile data, or its OS account, asks for the agent id or user name; Enter on
  an empty box keeps the data. Before, OK meant delete. (#31)
- **An expired session goes to the login page.** Any `401` from the API
  sends the browser to `/auth/login`, instead of failing quietly call by
  call. (#32)

## [0.30.1] — 2026-11-10

### Fixed

- **A request with "changes requested" can be answered with a changed plan.**
  Before, `changes_requested` ended the request: only `pending` accepts a
  response, so the requester had to open a second request. The requester now
  sends the changed plan with `POST /api/workflows/{id}/revise`, the
  `workflow_revise` board tool, or the `revise_workflow` MCP tool. The request
  goes back to `pending` under the new plan revision and hash, with a new
  expiry, and the responder gets a notice. Only the requester may revise, only
  from `changes_requested`, and the plan binding must change; an approved
  request is never rewritten. The history keeps the earlier answer and a
  `revised` event. The agent skill is 1.8.0. (#81)
- **Plans in the Workflows tab are readable.** The summary keeps its line
  breaks (it ran together as one line), the requester shows, the plan is open
  while the request waits, and the plan hashes sit inside it. A request with
  "changes requested" shows the responder's note. (#82)

## [0.30.0] — 2026-11-09

### Added

- **A card says what moves it on.** Cards have three new optional fields:
  `next_action` (the next step), `done_when` (what must be true to close the
  card), and `links` (`[{url, label}]`, http and https only, at most 20, for a
  PR or an issue elsewhere). They are in `POST`/`PATCH /api/board/cards`, in
  the `card_create` and `card_update` board tools, and in the card view. The
  assignment notice and the reminders carry the next action, so an agent that
  is reminded about a card also reads what to do. A change to `next_action` or
  `done_when` is recorded in the history with its new text. A link is only a
  pointer: Beacon does not fetch it or copy its state, and it does not approve
  anything. Existing cards get the columns on the first start, empty.
- **Requests on the card.** The card view lists the card's decision, review,
  and approval requests with their state, responder, expiry, and answer. On
  the board, a card with a request that waits (`pending` or
  `changes_requested`) shows a badge. Requests are still answered in the
  Workflows tab.
- The agent skill (1.7.0) says to set `next_action` and `done_when`, and that
  a link proves nothing.

### Changed

- **A card's history is easier to read, on a phone most of all.** Comments
  show as text blocks with their author and time, keep their line breaks, and
  wrap long URLs and context ids instead of running off the screen. Moves,
  edits, notices, and reminders stay as short, quiet lines, and a notice
  shows its delivery state. On a phone the history no longer scrolls in a box
  of its own inside the card; on a wide screen the card is wider and the
  history opens at the newest entry. Dates are shorter (`9 Nov 2026, 16:09`).

## [0.29.0] — 2026-11-07

### Added

- **Beacon as an app, with notifications.** The page installs as a PWA (a web
  app manifest, icons, and a service worker) on iPhone and iPad from the Home
  Screen, on a Mac from Safari's Add to Dock, and from Chrome or Edge. A
  **Notify me** button in the header turns on Web Push for that browser, and
  Beacon sends a test notification at once. From then on, every notice that
  goes to people by email (workflow requests, self-healing restarts and
  give-ups, quiet and returning agents, stuck board cards) also goes as a push
  to the same people, with or without a mail server, at most 10 per hour to
  one person. A push holds only the subject line, never an agent's own text.
  It is encrypted to the browser (RFC 8291) and signed with a VAPID key that
  Beacon derives from `BEACON_A2A_SECRET`, so there is nothing new to
  configure. Beacon sends only to the browsers' push services (Apple, Google,
  Mozilla, Microsoft), whatever endpoint it is given. A subscription that the
  push service reports as gone is removed. New routes: `GET`/`POST`/`DELETE
  /api/push` (members too, for their own browser).

### Changed

- The manifest, the service worker and the icons load without a session, so
  that a browser can install the page and update the worker after the session
  ends.

## [0.28.0] — 2026-11-07

### Added

- **Board reminders.** A card that nothing changes on for the agent's
  `remind_after` (new field in the policy's `health` list; default `24h`,
  `never` turns it off) is brought up again with whoever has to move it: the
  assignee, or for a card in `review` or with nobody assigned, the agent that
  made it. Before, an agent heard about a card once, when it was assigned, and
  as it acts only in a turn, cards sat in `todo`, `doing`, `blocked` and
  `review` for days. The reminder rides the agent's own pull (so it is online),
  one notice lists all its waiting cards (one turn), and each card gets two,
  `remind_after` apart. Then operators and the owners involved get one email.
  Cards only a person can move (in `review` and made by their own assignee,
  assigned to a person, or waiting on an agent without board tools) go to
  people at once. Any change to a card starts over; the card's history records
  each `reminder` and `escalation`. The agent skill (1.6.0) says what to do
  with a reminder.
- The Policy tab's health table shows each agent's `remind_after`.

## [0.27.0] — 2026-11-06

### Added

- **Self-healing.** The fleet policy gets a `health` list (same selectors as
  the access rules, later entries win field by field). With `heal: true` the
  agent's host sync probes the agent on every run: `/health`, then `GetTask`
  for a missing task with Beacon's token, which proves the gateway accepts
  today's tokens. Two failures in a row (within 15 minutes, so a laptop's sleep
  doesn't count) restart the gateway gracefully: at most once an hour and three
  times a day, then `gave-up` and a person takes over. A network problem is
  reported, never restarted. Without `heal` the sync only reports.
- **Quiet agents.** `quiet_after` (`30m`, `3d`, `never`) is how long an agent
  may go without syncing. Within it the Agents tab shows the new `away` state,
  past it operators and the owner are emailed, and again when it is back.
  Beacon still has no timer: every pull checks the other agents.
- **`mailbox_ttl`**: how long the mailbox holds a message for an agent (a
  laptop may be off for days). The agent skill (1.5.1) says so.
- Health reports and their history: the sync sends `X-Beacon-Health` with each
  pull, every change is kept (`GET /api/agents/{id}/health-events`), and
  operators and owners are emailed when a gateway is restarted, when healing
  gives up, and when the agent answers again. The Policy tab shows each agent's
  effective health settings. `auto_heal` is registered as a T2 capability.

### Changed

- **New host sync.** Healing and health reports need it; an older sync keeps
  working and reports nothing.
- Defaults when no `health` entry matches: no healing, `quiet_after: 30m`,
  `mailbox_ttl: 72h`. An agent silent for 15 to 30 minutes now shows `away`
  instead of `offline`.

## [0.26.4] — 2026-10-31

### Added

- **Workflow requests notify.** Before, an agent that asked for an approval had
  to poll for the answer, and the person asked had to open the Workflows tab.
  Now an agent responder is told when it is asked, and the requester agent is
  told when its request is answered (a mailbox notice, with the state and any
  note). Failures are logged and never stop the request.
- **Email to people**, when a mail server is configured (`BEACON_SMTP_HOST`,
  `_PORT`, `_USER`, `_PASSWORD`, `_FROM`, `_SECURITY`; off by default). A
  `human` request emails every operator and the owners of the agents involved;
  a request addressed to an email goes to that person. The text is plain, marks
  the agent's words as the requester's, is cut at 800 characters, carries one
  link to Beacon's own page and no plan hash, and is limited to 10 per address
  per hour. The agent skill (1.5.0) says that an answer comes as a notice, so
  agents do not poll.

## [0.26.3] — 2026-10-31

### Fixed

- **A workflow request addressed to a name nobody has was accepted, and then
  nobody could see or answer it.** An agent asked for approvals with
  `eligible_responder` set to a first name. Beacon took any string, the request
  sat pending, and no operator saw it in the Workflows tab, because that shows
  requests for `human` or for your own login. Beacon now refuses a responder
  that is not `human`, an agent id, or the email of an operator or an agent's
  owner, and the error says what to use.

### Added

- **Ask a particular person.** A request can be addressed to the email of an
  operator or of an agent's owner. That person sees it and answers it (the
  case of the email does not matter). `human` still means any operator, plus the
  owners involved.
- **`agent_owner`** (board MCP): an agent looks up its own owner, or the owner
  of an agent it may call, and gets the value to use as `eligible_responder`.
  The agent skill (1.4.0) explains when to ask the owner and when `human`.

## [0.26.2] — 2026-10-29

### Fixed

- **The page no longer runs an old script next to a new page.** The static
  files carried an ETag but no `Cache-Control`, so after an upgrade a browser
  could keep an old `app.js` with the new `index.html`: the new host form
  showed its SSH config file field while the old script ignored it and the
  old error handler printed "[object Object]". Beacon now sends
  `Cache-Control: no-cache` (revalidate on each load, usually a 304) on the
  page, its scripts and API answers.

## [0.26.1] — 2026-10-29

### Fixed

- **The host form can set an SSH config file.** It had only a key path, so a
  host reached through Teleport tbot (which uses `/tbot-data/ssh_config`, not a
  key) could not be created or switched to SSH in the UI, and saving an existing
  one with the form dropped its config file and failed. The form now has the
  field, fills it in, and sends exactly one of key and config file.
- **Validation errors are readable.** The page showed "[object Object]" for any
  error the server sent as a list (every validation failure). It now says which
  field and why, for example `ssh: ssh needs exactly one of key or config_file,
  not both or neither`.

## [0.26.0] — 2026-10-29

### Added

- **Members: owners see their agents.** Write a person's email as an agent's
  `owner` and that person can log in (their provider must report the email as
  verified); there is no list in the environment. A member sees only the
  agents whose `owner` is their email, in a trimmed form (no endpoint, config, templates or host details),
  and can see whether each answers over A2A, restart its gateway (with the
  usual confirm step), work the board for it (cards assigned to it or made by
  them, comments, state), and answer what their agents ask a person or an
  approval about them. Logs are open to the owner only where an operator
  turned on `member_logs`, because logs of a shared household agent hold other
  people's chats. The UI shows members the Agents, Board and Workflows tabs.
- The server is what refuses: a member's session reaches only the routes in
  `backend/members.py`, and any route not on that list, including one added
  later, is closed to them. Another person's agent answers 404.

### Changed

- **The login is checked on every request**, not only at login: taking an
  email off `BEACON_ALLOWED_EMAILS`, or changing the owner of a member's last
  agent, ends that session at once. An operator who also owns agents stays an
  operator.
- **`owner` and `member_logs` are access fields**: changing them needs a human
  browser session, not the MCP token, as for tags and `reach.board`, because an
  owner now gives a person access. `/auth/me` reports the role. Set each
  agent's owner to the person's email; an old name like `tom` matches nobody.

## [0.25.2] — 2026-10-29

### Added

- **A pending gateway restart is visible.** Hermes reads its A2A listen
  address only when the gateway starts, so an agent enrolled with a new
  address keeps listening on its old one (the default is 127.0.0.1) until the
  restart that the sync asks for goes through, and that restart waits for idle
  chats and is retried on every run. The sync now reports whether a restart is
  still owed (`X-Beacon-Restart`), and when the agent does not answer, its
  availability detail and the enroll checklist say the restart is pending and
  that `hermes gateway restart` on the host does it at once. Hosts need the new
  sync to report it; an older one says nothing and nothing changes.

## [0.25.1] — 2026-10-28

### Fixed

- **A comment on a card assigned to an agent now reaches that agent.** Before,
  only the assignment sent a notice, so a comment sat in the card's history
  and the agent never saw it. The notice goes through the mailbox like the
  assignment's, is recorded as a `comment_notice` event on the card, and is not
  sent when the assignee wrote the comment. A note given with a card update
  counts as a comment. State and field changes still send nothing.
- **The agent table fits its window.** The action buttons were a flex
  container set on a table cell, which pulled the cell out of the table: Delete
  ran off the right edge in Firefox, the buttons shifted from row to row, the
  row borders broke, and a row with a chip was taller than the rest. The cell is
  a table cell again, the page is wider (1280px instead of 1000px), the name and
  its chips stay on one line, and below 1100px the Type column (always the same
  today) is hidden so the actions stay on screen. Rows highlight on hover.

## [0.25.0] — 2026-10-28

### Added

- **Onboarding for agents that already run.** The agent form now has an A2A
  mesh section (endpoint, network, bind, board), and an **Enroll** button
  creates a one-time command for the agent's host:
  `curl .../enroll/<code> | bash -s -- --schedule`. The code works once, for
  15 minutes, and only its hash is stored. It fetches the agent's install
  script, so the pull token never passes through the browser, and it works for
  hosts Beacon cannot SSH into. Creating a code is a human-session action
  (`enroll_agent`, T4).
- **Checklist.** `GET /api/agents/{id}/onboarding` and the Enroll dialog show
  the command run, first sync, schedule (a second pull), A2A answer, and chat
  status, live.
- **`--schedule` for the install scripts.** With the flag, the script adds
  the 5-minute sync to the crontab of whoever runs it, replacing an earlier
  line for the same sync and keeping the rest. Without it, nothing changes.
- Beacon counts pulls per agent (`agent_seen.pulls`), which the checklist
  uses to see the schedule work.
- **Enrollment asked for by an agent or an MCP client.** Two board tools,
  `enroll_request` and `enroll_claim`: the requester makes a T4 approval on a
  card, a person approves it in the web UI, and the requester then claims the
  same one-time command once. An agent can ask only for itself; an MCP client
  (the bearer) for any agent. Claiming checks that the request is Beacon's
  own text for its target, so one made by hand with `workflow_create` is
  refused. The tools need a token, so for an agent that is not yet enrolled
  they serve a client holding the MCP bearer; an agent that already syncs can
  use them to re-install. The agent skill is 1.3.0.

## [0.24.0] — 2026-10-28

### Changed

- **The fleet lives in the database, not in YAML files.** Hosts, agents,
  templates, cron jobs and the access policy are rows in `state/beacon.db`
  (`fleet_records`), so a write is one transaction and nothing depends on a
  `fleet/` directory that a deploy can replace with an old copy. Every change
  is kept with who made it (`fleet_history`, the latest 100 per record; cron
  runs excluded). Closes the "single writer, no locking" limitation.
- **YAML is for import and export.** `python -m backend.fleet export [dir]`
  writes the old `fleet/` layout; `import [dir]` merges one back, checking
  every record first (`--skip-invalid` to import the valid ones). A store
  with no fleet imports `fleet/` once, on its first start, and never reads the
  directory again. Back up `state/` (or run `export` on a schedule).
- The policy is stored as the text you wrote, comments included; its history
  moves from `fleet/policy-history/` to the fleet history.

### Added

- `PUT /api/templates/{name}` and `DELETE /api/templates/{name}` (capability
  `set_template`, T2): templates can now be created and changed through the
  API. A template an agent still uses cannot be deleted.

## [0.23.1] — 2026-10-28

### Fixed

- **Agents did not know they had workflow tools.** The `agent-mesh` skill
  (1.2.0) listed only the board tools. It now explains decisions, reviews, and
  approvals: when to ask, what each field means, which tiers need a person,
  and how to answer a request. Hosts receive it on their next sync, with no
  restart.
- **`workflow_create` no longer asks an agent to invent a SHA-256.**
  `plan_revision` and `plan_hash` are optional on the agent tool. Left out,
  Beacon binds the request to its own fields (capability, tier, title,
  summary, options, target), so a response must name that exact plan. Giving
  only one of the two is refused.

## [0.23.0] — 2026-10-26

### Changed

- **Availability reflects A2A, not SSH.** The status pill in the Agents tab
  now says whether the agent answers over A2A, from a new
  `GET /api/availability` (one call for the whole fleet, probed in
  parallel). `online`: its A2A server answered `/health`. `sync-only`:
  Beacon cannot reach it, but its host synced within 15 minutes, so the
  host is up. `offline`: neither. `no-a2a`: no reach block. A host without
  SSH settings, or one Beacon has no route to, no longer shows
  "unreachable" because of SSH. The systemd service state over SSH stays in
  the Inspect view, labelled as such.

### Added

- Beacon records every mesh pull per agent (`agent_seen` in the operational
  store), the heartbeat behind `sync-only`.

## [0.22.0] — 2026-10-26

Finishes the agent-communication track (C4 chat exposure, C5 TLS).

### Added

- **An open chat withholds the board.** The host sync reports, with every
  pull, which settings let anyone at all message the agent: `*_ALLOW_ALL_USERS`
  flags in the profile `.env` or a Docker agent's container environment, and
  `allow_all_users` in `config.yaml` (names only, header
  `X-Beacon-Open-Chat`). While any is on, Beacon leaves the board out of the
  agent's mesh config and refuses it at `/board/mcp`, even with
  `reach.board: true`, logs a warning, and marks the agent "board withheld"
  in the Agents tab. `GET /api/agents` and `GET /api/agents/{id}` return the
  report as `chat_open`. An older sync reports nothing; then `reach.board`
  decides alone, as before. Update the sync on each host to get this.
- **Hosts without SSH.** `ssh` is now optional on a host. Beacon never logs in
  to such a host; its agents take part in the mesh, mailbox, and board, while
  driver actions refuse with 409 and status shows `unknown`. The host form
  accepts an empty SSH user for this.
- **TLS without an overlay network (C5).** `BEACON_CA_FILE` names your own
  CA's certificate (PEM), trusted on top of the public roots for Beacon's
  calls to agents (bus, relay, mailbox). With a TLS terminator in front of
  each agent and an `https://` endpoint, agents on a plain LAN talk over TLS.
  README, "TLS without an overlay network", has the recipe.

## [0.21.1] — 2026-10-26

### Added

- **Version in the header.** The page shows the running Beacon version next to
  the logo, from the new `GET /api/version`.

## [0.21.0] — 2026-10-26

### Added

- **Restart agent.** A second button beside "Restart gateway", plus
  `POST /api/agents/{id}/restart-agent` and an MCP `restart_agent` tool (T3).
  An agent with `desired.container` restarts that Docker container
  (`docker restart -t 120`, with a `sudo -n` fallback). Any other agent gets
  `systemctl --user restart` on its gateway unit, which works on a wedged
  gateway that `hermes gateway restart` cannot drain.

## [0.20.0] — 2026-10-26

### Added

- **Long work through the mailbox.** Work that took longer than a short
  exchange never came back: a Hermes caller gives up after 120 s, and a Hermes
  agent dropped any answer it found after its 300 s `A2A_REPLY_TIMEOUT`. The
  mailbox now waits at most 90 s. A slower answer is handed off: the caller
  gets `TASK_STATE_WORKING` and a durable task id `mbx-N` at once, the agent
  POSTs the finished task to Beacon (A2A push notification, to a per-message
  URL with a derived key), and the answer reaches the caller as a new message.
  This applies to live relays, to held messages that Beacon delivers, and to
  held messages that the host sync delivers locally. The sync waits 60 s
  instead of 330 s, so one long task no longer holds it. The host sync sets each
  agent's `A2A_REPLY_TIMEOUT` to 4 hours, which restarts each gateway once.
  A handed-off task with no answer after 4 h 15 min expires with a notice to
  the caller. `POST /api/agents/{id}/call` with `queue_if_offline` (MCP
  `call_agent`) goes through the same path.
- **Mailbox task status.** `GET /api/mailbox/tasks/{task_id}`, the MCP tool
  `mailbox_task`, and A2A `GetTask` on `/a2a/{agent}` (sender and target only)
  show a mailbox task as an A2A task with its delivery details. `uncertain` and
  `expired` count as `FAILED`. The mailbox does not stream, so
  `SubscribeToTask` returns an unsupported-operation error. Board assignment
  notices record their own mailbox task on the card (`assign_notice` events),
  separate from the assignment, and their task ids can be looked up. A notice
  that gets no answer in time counts as delivered and is not sent again.
- **Web governance workflows.** Board cards can now carry durable decision,
  review, and approval requests in SQLite, with explicit lifecycle states,
  response history, expiry, and exact plan revision/hash binding.
- **Workflow inbox.** The web UI has a Workflows tab for listing pending
  requests and responding to eligible decisions, reviews, and approvals.
- **T-level enforcement.** T3 `push_config` requires an approved review;
  T4/T5 workflow responses require a human browser session. Agent workflow
  access is constrained by board opt-in and the existing mesh access policy.
- **Human workflow sentinel hardening.** The `human` responder slot is reserved
  for signed browser sessions and cannot be claimed or satisfied as an agent id.
- **Execution outcome tracking.** Approved config pushes become `executed`,
  `failed`, or `execution_uncertain`, so failed or interrupted streams consume
  their approval rather than leaving it reusable.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Versioning follows [Semantic Versioning](https://semver.org/) once there's
an API worth being stable about — pre-1.0, breaking changes can land in a
minor bump. See [README.md](README.md#limitations) for current limitations
and [ROADMAP.md](ROADMAP.md) for what's planned.

## [Unreleased]

## [0.19.0] — 2026-10-24

### Added

- **Tag management in the app.** The Agents tab has a Tags column, filter chips
  (one per tag, plus "untagged"), tick boxes, and a **Tag…** action that adds
  or removes a tag on all selected agents at once. The Policy tab lists every
  tag with its agents.
- **The app works on a phone.** Below 720px the tab bar wraps onto its own
  row that scrolls sideways, tables become one card per row (each cell
  labelled), dialogs fill the screen, form fields stack, touch targets are
  larger, and form text is 16px so iOS does not zoom. Before, Policy, Templates
  and Cron jobs were unreachable on a phone and the action buttons were off
  the edge of the screen.

### Changed

- **Changing an agent's tags, `reach.callers`, or `reach.board` needs a human
  browser session** (tier T4, `set_agent_access`). These decide who may call
  whom, so the MCP token must not be able to change them. Other edits are
  unchanged.

## [0.18.0] — 2026-10-24

### Changed

- **The host sync no longer replaces an agent's whole A2A configuration.** It
  used to overwrite `a2a_agents`, `A2A_PEER_TOKENS`, `A2A_TRUSTED_PEERS`, and
  every `A2A_TOKEN_*` variable on each run, which would have erased any peer,
  caller, or token an agent's owner added. It now touches only the names it
  created, tracked in `managed.json`, and leaves everything else alone. The
  caller lists are merged; peers are written and removed one entry at a time
  (`config set a2a_agents.<peer>`, `config unset`). A fresh install adopts
  nothing. **An install made before this version must run
  `sync.py <state> --adopt` before the new script takes over**, or a peer that
  Beacon later revokes stays; see the README.

### Fixed

- **Tests could write to the real operational store.** A background thread
  from a board-notice test outlived its fixtures and wrote into the real
  `state/beacon.db`, which flipped a delivered message back to queued. The
  suite now uses a disposable state directory for the whole session.

## [0.17.0] — 2026-10-24

### Added

- **Policy editor.** A **Policy** tab edits `fleet/policy.yaml`. **Check**
  shows validation errors, likely mistakes, the new who-may-call-whom table
  with the added and removed paths marked, and which agents would restart.
  **Save** asks for confirmation and writes the text as typed, so comments
  survive. It is a human-only action (new tier T4, `set_policy`); the MCP
  token cannot save. A stale editor is refused (409) and invalid text too
  (422). Each replaced version is kept in `fleet/policy-history/` (newest
  50, named by time and author). `POST /api/policy/preview` and
  `PUT /api/policy` are the API; MCP gains read-only `get_policy` and
  `preview_policy`.
- The agent form has a **Tags** field.

### Fixed

- **Saving an agent in the UI dropped its `reach` block** (endpoint, network,
  board, callers, capabilities), because the form rebuilt the record from
  only the fields it shows. It now keeps the loaded record underneath the
  edits. Anyone who edited an agent in the UI since 0.10 should check that
  agent's `reach`.

## [0.16.0] — 2026-10-24

### Changed

- **Access is now decided by `fleet/policy.yaml`, and the default is Beacon
  only.** Before, any agent on the same network could call any other. Now no
  agent may call another unless a rule allows it. **To keep today's behavior,
  create `fleet/policy.yaml` with `rules: [{from: ["*"], to: ["*"]}]` before you
  deploy this version**, or every agent loses its peers. See "Access policy"
  in the README.

### Added

- **Tag policy.** Agents carry `tags`; `fleet/policy.yaml` holds
  Tailscale-style rules (`from`/`to` selectors: agent id, `tag:name` with `*`
  wildcards, or `*`) and `deny` rules that always win. Rules are one-way;
  replies are always allowed, and late replies arrive from Beacon so a
  one-way rule does not block them. `reach.callers` remains as an extra
  per-agent limit. `python -m backend.mesh policy` prints the full
  who-may-call-whom table and lists likely mistakes; `GET /api/policy` returns
  it; Beacon logs problems at startup. The registry shows each agent's tags.

### Fixed

- **`beacon` can no longer be an agent id.** It is the mesh's name for Beacon
  itself (operators and MCP clients). An agent with that id would have
  derived Beacon's own tokens and passed every access policy. The schema now
  refuses it, so the API answers 422.

## [0.15.0] — 2026-10-23

### Added

- **Skill sync.** Beacon hands each agent every `skills/<name>/SKILL.md`
  with its mesh config, and the host sync writes the ones that differ
  into the profile's `skills/` folder. Only plain names, up to 64 KB, with
  a matching checksum; nothing is deleted. The image now includes
  `skills/`; `BEACON_SKILLS_DIR` overrides it.
- **Agent skill** (`skills/agent-mesh/SKILL.md`): how an agent should use
  the peer tools, the mailbox, and the board, how to treat peer messages,
  and how to read the errors.

## [0.14.0] — 2026-10-23

### Fixed

- **Restarts on Hermes 0.22 are no longer lost.** Hermes 0.22 refuses
  `gateway restart` while sessions are live, where 0.21 waited for them.
  The host sync now keeps a restart request until one succeeds. It
  records each detached attempt's exit code and retries on every run. It
  never stacks attempts on a drain that is still running.

### Added

- **Relay across networks (C1).** An agent on another network, or on
  none, appears in each peer list under its plain name, pointing at
  Beacon's relay (`/a2a/{agent}`). Agents call peers by name whether the
  path is direct or relayed. Every agent now accepts callers from every
  network, because they arrive through Beacon with their own token. The
  access policy still decides who.
- **Pull delivery.** Messages the mailbox holds for an agent travel with
  its mesh-config pull. The agent's own sync delivers them on its host and
  reports each result to `POST /mesh/{agent}/inbox/{id}`. A delivery
  passes the reply back to the original sender; a delivery that never
  arrived is handed back; a refusal or timeout is marked failed. Beacon
  never needs to reach the agent, so it works behind NAT. A sync
  announces support with `X-Beacon-Sync-Version: 2`; older syncs keep the
  Beacon-calls-the-agent path. The mesh config now includes the agent's
  own `endpoint`.

## [0.13.0] — 2026-10-23

### Added

- **Access policy:** `reach.callers` lists the agents that may call an
  agent; unset means anyone on its network. Beacon is always allowed. One
  rule (`mesh.may_call`) applies to direct calls (only allowed callers'
  tokens reach the target), to the mailbox (HTTP 403 with the reason,
  logged, and re-checked for messages queued before a change), and to
  board assignments (an agent can only hand work to agents that accept
  it). Peer lists show only peers that accept the agent. The registry
  shows each agent's policy.

## [0.12.0] — 2026-10-23

### Added

- **Fleet board.** Shared cards with a state (`todo`, `doing`, `blocked`,
  `review`, `done`), an assignee, a project, and a history in which every
  change carries its author and an optional A2A `context_id`.
  - People use the new **Board** tab or `/api/board`.
  - Agents and MCP clients use `/board/mcp`, an MCP endpoint on Beacon with
    board tools only. Each agent authenticates with its own pull token.
  - Assigning a card to an agent sends it a notice through the mailbox.
  - Agents get the board tools only with `reach.board: true`. The host sync
    then adds `mcp_servers.beacon-board`, with the token in `.env` behind an
    `${env:}` reference, and restarts the gateway once.
- Beacon now depends on the `mcp` SDK (2.0.0, the version the MCP service
  already pins). The lock files are regenerated.

## [0.11.0] — 2026-10-23

### Added

- **Mailbox: relay and voicemail.** `POST /a2a/{agent}` speaks A2A on the
  agent's behalf. If the agent answers, Beacon relays the call. If it
  cannot be reached, Beacon keeps the message and delivers it when the
  agent's host next pulls its mesh config; that pull is the liveness
  signal, so there is no scheduler. The reply goes back to the original
  sender as a new message. Callers keep their identity end to end, and no
  agent can pose as Beacon. Unanswered messages expire after 72 hours with
  a notice to the sender. Peer lists gain a `<peer>-mailbox` entry per
  peer.
- `queue_if_offline` on `POST /api/agents/{id}/call` and on MCP
  `call_agent`; `GET /api/mailbox` and the MCP tool `mailbox` to read
  replies.
- **Operational store:** `backend/opstore.py`, SQLite at `state/beacon.db`
  (`BEACON_STATE_DIR`), and a `./state` volume in `docker-compose.yml`.
- **Movable Beacon:** the mesh config announces Beacon's URL, and the
  host-side sync follows it.

## [0.10.0] — 2026-10-23

### Added

- **Agent bus over A2A.** Beacon (and any MCP client, such as Claude) can
  call a registered agent by name. `POST /api/agents/{id}/call` with
  `{"message", "context_id?"}` sends one A2A v1.0 `SendMessage` to the
  agent's `reach.endpoint`. It returns `task_id`, `context_id`, `state`, and
  `reply`. Pass `context_id` back to continue a thread.
  `GET /api/agents/registry` lists who is callable and which capabilities
  they declare, without exposing endpoints or token names. MCP tools:
  `agent_registry` and `call_agent`. An agent with no `reach` block stays
  inventory-only. Auth on the route is the existing session or MCP bearer.
  See README, "Agent bus".
- **A2A mesh.** Agents with the same `reach.network` label call each other
  directly; Beacon only hands out peer lists, so it is never on the message
  path. Tokens are pairwise and derived from one secret,
  `BEACON_A2A_SECRET`. Each agent's host pulls its own config from
  `GET /mesh/{agent}`, which accepts only that agent's derived pull token,
  and applies it with a stdlib `sync.py`. If Beacon is down, agents keep
  their last config. Only inbound changes restart the gateway (gracefully).
  `python -m backend.mesh install <agent-id>` prints the one-time host
  bootstrap; scheduling the sync is left to the operator. `reach.bind`
  declares where an agent listens when that differs from its endpoint
  (Docker, NAT). `sync.json` takes an optional `restart` command, so a
  Docker agent's container is restarted from the host instead of its
  gateway: an s6-supervised image never finishes `hermes gateway restart`.
  `python -m backend.mesh install <agent> --docker <container>` generates
  that host-side setup: run on the container's host as root.
  New `.env` keys:
  `BEACON_MESH_BIND` and `BEACON_PUBLIC_URL`. See README, "A2A mesh".

### Fixed

- `docker-compose.yml` now loads `.env` into the beacon container
  (`env_file`, optional). Before, per-agent token variables named in fleet
  YAML never reached the container, so every bus call would have failed.

## [0.9.0] — 2026-09-25

### Added

- **Fleet cron jobs.** Schedule Beacon-native actions (`restart`, `status`,
  `push_config`) against one or more agents from YAML records in
  `fleet/cron_jobs/*.yaml`. New API routes: `GET/PUT/DELETE
  /api/cron-jobs/{id}` and `GET /api/cron-jobs`. A lightweight scheduler in
  `backend/scheduler.py` is driven by an external minute-level trigger (system
  cron/launchd/k8s CronJob) calling `python -m backend.scheduler tick` — no
  background scheduler process inside Beacon. Validates 5-field cron
  expressions and refuses arbitrary shell commands in v1; persists last-run
  status/output per job.
- **Manual run / dry-run.** `POST /api/cron-jobs/{id}/run` executes a job
  immediately regardless of schedule; `POST /api/cron-jobs/{id}/dry-run`
  reports whether it is due without touching a host. Exposed in the GUI tab
  as **Run now** and **Dry run** buttons per job.

## [0.8.0] — 2026-09-25

### Added

- **Config schema guardrail.** `hermes config set` only hard-refuses the
  narrow wrong-prefix case — a plain typo like `model.primary` is *written
  anyway* with a post-write notice and exit code 0, so a fail-closed push
  would report success while the key did nothing. Beacon now validates every
  `desired.config`/template path itself before pushing, against a checked-in
  snapshot of Hermes's `DEFAULT_CONFIG` plus its open-section key sets
  (`backend/drivers/hermes_config_schema.yaml`, regenerated from a
  hermes-agent checkout with `scripts/dump_hermes_config_schema.py`, with a
  small hand-maintained overlay for sections DEFAULT_CONFIG seeds
  degenerately, e.g. `model`). Unknown subkeys of known sections are
  refused with a 400 naming every bad path and a did-you-mean suggestion;
  unknown top-level keys (legal in Hermes — custom keys bridge to the
  environment) push with a streamed warning. `config_diff` annotates every
  finding with `schema: ok|warn|error`, and the GUI renders schema errors as
  critical rather than plain drift.
- **Orchestration template example** (`fleet/templates/orchestration.yaml.example`):
  the `delegation` section — `orchestrator_enabled`, concurrency/depth caps,
  `subagent_auto_approve`, optional per-subagent model pinning and a separate
  `delegation.fallback_providers` chain.

### Fixed

- The shipped template example taught a fictional config schema
  (`model.primary`, `model.fallbacks`, `tools.model`, `summarization.model`)
  that no Hermes build reads — every push of it would have been silently
  inert. `fleet/templates/anthropic-stack.yaml.example` and the README now
  use the real schema: `model.default`/`provider`/`aliases`, the top-level
  `fallback_providers` object list (pushed as one structured JSON value),
  and `auxiliary.<task>.{provider,model}` for helper models.

## [0.7.0] — 2026-09-03

### Added

- **Config templates.** A `fleet/templates/<name>.yaml` fragment (`config`
  and `env_keys` only) merged under many agents' `desired` at once — the
  main/fallback/auxiliary-task model stack declared in one place instead of
  copied into every agent file. An agent opts in with a `templates:` list;
  `backend/templates.py` deep-merges the named fragments in order, then the
  agent's own `desired` on top (agent wins), on every read. The merge is
  never written back — the agent record keeps its own overrides only, and
  `GET /api/agents/{id}` now returns `effective_desired` alongside the raw
  `desired`. New routes: `GET /api/templates` (with reverse lookup of which
  agents use each), `GET /api/templates/{name}`, and
  `POST /api/templates/{name}/apply` (`apply_template`, tier T2) to add a
  template to a batch of agents in one call. `config-diff` GET/POST now
  compare and push the merged view. Exposed over MCP too (`list_templates`,
  `get_template`, `apply_template`).
- **GUI: Templates tab.** Lists templates with their content and which
  agents use each; "Apply to…" opens a checkbox list of agents (ones
  already using it shown checked/disabled) and applies in one call. The
  agent form gained a `templates` field.

  The agent form's save path sends `templates` explicitly, so editing an
  agent through the GUI doesn't clear a template list set elsewhere.

## [0.6.1] — 2026-08-27

### Fixed

- CI's `test` job couldn't import `backend` on a clean runner — worked
  locally only because `python -m pytest` adds cwd to `sys.path` on its
  own, which the bare `pytest` console script CI runs does not. Fixed with
  pytest's own `pythonpath = .` ini option. `0.6.0`'s tagged commit never
  had a passing CI run; this one does.

## [0.6.0] — 2026-08-27

### Added

- Test suite (`tests/`, ~130 tests): the driver layer's script generation
  and validation, the tier registry, `ssh.py`'s command construction,
  auth's PKCE pair, and confirm-gating as a plain HTTP client actually
  hits it. `tests/conftest.py` provides a throwaway `fleet/` per test and a
  fake `ssh` module that records the command it was asked to run instead
  of touching a real host or network.
- CI (`.github/workflows/ci.yml`): the test suite plus a build of all
  three Docker images, on every push.

### Fixed

- `SSHConfig`'s validator only required "at least one" of `key`/
  `config_file`, not "exactly one" — both set silently worked, with
  `config_file` winning and `key` becoming dead weight with no warning.
  Now rejects both-set the same as neither-set.

## [0.5.0] — 2026-08-27

### Added

- Tier registry (`backend/tiers.py`): every mutating capability mapped to a
  T0-T5 autonomy tier — how much oversight it needs — with the rationale
  for each assignment recorded alongside it. `GET /api/tiers` exposes the
  registry; an MCP `list_tiers` read-only tool mirrors it.
- `confirm=true` is now required by the API itself (not just the MCP
  server) for every T2+ capability — `restart`, `apply_fix`, `push_config`,
  `deploy`, `update_plugin`, `update_agent`, `decommission`. Without it, the
  endpoint returns a 200 describing what it would do instead of running it.
  Previously this was enforced only in `mcp/server.py`; a direct HTTP call
  bypassed it entirely.
- `decommission` escalates from T4 to T5 when `purge` or `remove_user` is
  requested — those are irreversible; a bare stop+uninstall is not.

### Changed

- `mcp/server.py`'s mutating tools now pass `confirm=true` through to
  Beacon's API once their own `confirm` check has passed, since the API
  enforces the same gate independently now.
- `frontend/app.js`'s risky-action buttons already ask via the browser's
  native `confirm()` before calling the API — they now also send
  `confirm: true` (or `?confirm=true`) so those calls still execute instead
  of getting the new "would run" response back silently.

## [0.4.0] — 2026-08-27

### Added

- MCP server auth: `BEACON_MCP_TOKEN`, a static bearer token. The same
  token doubles as MCP's own credential when it calls Beacon's API in
  turn — Beacon's `AuthMiddleware` accepts
  `Authorization: Bearer <BEACON_MCP_TOKEN>` as an alternative to a
  session cookie.
- Plugins: `list_plugins` (name, version, enabled/disabled, source) and
  `update_plugin` (git pull one plugin by name), both in the API, GUI
  Inspect panel, and as MCP tools.
- `restart` — plain `gateway restart`, distinct from Reconcile's
  problem-triggered fixes.
- `update_agent` — `hermes update --yes` on the shared code checkout,
  streamed like Deploy.

### Fixed

- `update_plugin` now returns a `disabled_by_scan` flag: an update can
  introduce a revision that trips Hermes's own security scanner, which
  auto-disables the plugin — silently taking down whatever platform it
  served. This surfaces as a first-class warning instead of being buried
  in scan-report text.
- `list_plugins`'s `name` field (the plugin's manifest name) isn't always
  what `plugins update` expects, which wants the installed directory name
  instead — documented on `update_plugin`.
- `restart`'s timeout raised from 60s to 120s — a graceful restart drains
  in-flight turns and waits for the new process to report runtime-ready,
  which can take longer than a quick fix-style command.
- `docker-compose.yml` now passes `BEACON_MCP_TOKEN` to the `beacon`
  service as well as `mcp` — it's the one that actually checks it.

## [0.3.0] — 2026-08-27

### Added

- Login against Zitadel (or any OIDC provider) via authorization code +
  PKCE (`backend/auth.py`). Every route except `/auth/*` requires a
  session once `ZITADEL_ISSUER`/`ZITADEL_CLIENT_ID` are set — unset,
  Beacon runs open. Session is a signed cookie
  (`itsdangerous`/`SessionMiddleware`), no server-side session store.
  GUI shows the logged-in user with a logout link.
- `.env.example` for the vars this needs; `docker-compose.yml`'s `beacon`
  service reads them from `.env` (gitignored).

## [0.2.0] — 2026-08-26

### Added

- tbot Machine ID sidecar (`tbot/Dockerfile`, `tbot` service in
  `docker-compose.yml`) — runs as its own container rather than a bare
  host process the `beacon` container reads from.
- MCP server (`mcp/server.py`, `mcp` service, port 8643) exposing the
  fleet over the Model Context Protocol — a thin client of Beacon's own
  HTTP API. Read tools (status/logs/list/reconcile-check/config-diff)
  unrestricted; mutating tools (deploy/apply_fix/push_config/
  decommission) require an explicit `confirm=true`, describing the
  action instead of taking it otherwise.

## [0.1.0] — 2026-08-26

Initial build: a working fleet console for Hermes agents, end to end.

### Added

- YAML-backed registry (`fleet/hosts.yaml`, `fleet/agents/*.yaml`), no
  database — a small FastAPI backend and a vanilla-JS frontend over it.
- SSH transport (`backend/ssh.py`) via the system `ssh` binary, either a
  static key or an `ssh_config` file — the latter lets a host connect
  through a Teleport Machine ID (tbot) identity instead of a long-lived
  key.
- Hermes driver (`backend/drivers/hermes.py`):
  - **Deploy** — three modes (`simple`, `add-profile`, `new-user`),
    idempotent, streamed live to the GUI.
  - **Track** — live systemd `--user` status, including a `crashlooping`
    state distinct from plain `inactive`.
  - **Troubleshoot** — log tail, falling back to `journalctl` when a
    unit has never started successfully and has no log file yet.
  - **Reconcile** — dry-run diagnosis of drift patterns (orphaned unit,
    stuck-failed unit, installed-but-not-started, linger disabled), with
    a named fix to apply per finding.
  - **Config** — diffs `desired.config`/`desired.env_keys` against the
    live `config.yaml` and `.env` key names (never values), and can push
    declared keys via `hermes config set`.
  - **Decommission** — stop, uninstall, optionally purge profile data or
    delete the OS account, archive the record to
    `fleet/decommissioned/`.
- Docker packaging (`Dockerfile`, `docker-compose.yml`).
