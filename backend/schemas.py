import re
import zoneinfo
from urllib.parse import urlsplit

from pydantic import AliasChoices, BaseModel, Field, field_validator, model_validator

# Charset for every Beacon-owned record id (hosts, agents, cron jobs,
# templates) — it becomes a fleet/ filename, so nothing path-like gets in.
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")

# `user`/`address` end up as the literal `user@address` argv token ssh.py
# hands to the `ssh` binary — no shell is involved, but ssh itself still
# parses a leading `-` as an option (e.g. `-oProxyCommand=...`), which is
# enough to get local code execution out of a value that looks like normal
# fleet data. Rejecting a leading `-` and any whitespace/control character
# closes that off without being fussy about real hostnames/usernames.
_NO_OPTION_INJECTION_RE = re.compile(r"^[^\s\x00-\x1f-][^\s\x00-\x1f]*$")


def _reject_ssh_option_injection(value: str, field: str) -> str:
    if not _NO_OPTION_INJECTION_RE.match(value):
        raise ValueError(
            f"{field} {value!r} can't start with '-' or contain whitespace/control characters "
            "(would be parsed as an ssh option, not a literal value)"
        )
    return value


# `desired.hermes`: the Hermes commit an agent should run, in an agent record or a
# template. Compared with what the host reports (backend/inventory.py).
def check_hermes_commit(desired: dict) -> None:
    commit = desired.get("hermes")
    if commit is not None and not (isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{7,40}", commit)):
        raise ValueError(f"hermes {commit!r} must be a commit, 7 to 40 hex characters, as a quoted string")


class SecretError(Exception):
    """A secret could not be moved. The message never carries the value."""


class SSHConfig(BaseModel):
    user: str
    key: str | None = None
    port: int = 22
    # Path to an ssh_config to connect with instead of -i/-p (e.g. one a
    # Teleport tbot identity generates) — the file's own Host block owns
    # auth and host-key verification, Beacon doesn't need to know how.
    config_file: str | None = None

    @field_validator("user")
    @classmethod
    def _safe_user(cls, v: str) -> str:
        return _reject_ssh_option_injection(v, "ssh.user")

    @model_validator(mode="after")
    def _one_auth_mode(self) -> "SSHConfig":
        if bool(self.key) == bool(self.config_file):
            # Both set: config_file silently wins in ssh.py, key is dead
            # weight with no warning. Neither set: nothing to connect with.
            # Both are wrong in a way worth failing loudly on, not guessing.
            raise ValueError("ssh needs exactly one of key or config_file, not both or neither")
        return self


class Host(BaseModel):
    id: str
    address: str
    # None: Beacon never logs in here and only talks to the host's agents
    # over A2A (an agent on a machine Beacon has no account on, or one that
    # isn't Hermes). Driver actions then refuse (drivers.NoSSH); the mesh,
    # mailbox and board work as for any agent.
    ssh: SSHConfig | None = None
    # The host's id in the browser terminal service (a Teleport node id), for the
    # Terminal link (backend/terminal.py). None: no link.
    terminal_node: str | None = Field(None, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
    tags: list[str] = Field(default_factory=list)

    @field_validator("address")
    @classmethod
    def _safe_address(cls, v: str) -> str:
        return _reject_ssh_option_injection(v, "address")


# How this agent is reached: its A2A v1.0 JSON-RPC endpoint. A2A rather
# than anything Beacon-specific, so a non-Hermes agent joins by speaking the
# standard, not by getting a new driver. `endpoint` is the URL JSON-RPC is
# POSTed to, as every caller sees it — Hermes serves its own profile at `/`
# and other local profiles under a path, so a path is allowed. `network` is
# a label: agents sharing one call each other directly (backend/mesh.py);
# without one, only Beacon calls the agent. `bind` ("host:port") is where the
# agent itself listens, when that differs from `endpoint` — Docker or NAT,
# e.g. 0.0.0.0:9900 inside a container published on tailnet-ip:9901.
# `board` gives the agent the fleet board's MCP tools (backend/board_mcp.py).
# Opt-in: Hermes offers an MCP server on every chat platform, so an agent
# whose chat is open to strangers would let them write to the board.
# `callers` further limits which agents may call this one, on top of the
# fleet policy (backend/policy.py, backend/mesh.may_call). Beacon itself is
# always allowed.
# Tokens are derived, never stored.
class AgentReach(BaseModel):
    transport: str = "a2a"
    endpoint: str
    network: str | None = None
    bind: str | None = None
    board: bool = False
    # The owner may talk with this agent in the app (backend/chat.py). Changing it is CL4.
    chat: bool = False
    # The owner's own user ids on other platforms ("platform:user id", as Hermes keeps them): their
    # direct messages there may be continued in the app. Without any, none are shown.
    chat_ids: list[str] = Field(default_factory=list, max_length=20)
    # Whether the host's command-line and desktop conversations may be continued too. Off by default:
    # they are whoever used the host's shell, who need not be the owner.
    chat_local: bool = False
    # Whether its Hermes's command approvals go to the owner too (backend/hermes_approvals.py), from
    # whatever conversation they arise in. Off by default: that may be someone else's.
    chat_approvals: bool = False

    @field_validator("chat_ids")
    @classmethod
    def _chat_ids(cls, v: list[str]) -> list[str]:
        for item in v:
            if not re.fullmatch(r"[a-z0-9_-]{1,40}:[^,\s]{1,100}", item):
                raise ValueError(f"chat id {item!r} must be platform:user-id, without spaces or commas")
        return v
    callers: list[str] | None = None
    capabilities: list[str] = Field(default_factory=list)
    # Served by another agent's gateway, on a path of its own: a profile of a multiplexed Hermes
    # gateway. One port, so one set of tokens, that agent's: a caller gets the token for it, and
    # whoever may call any agent behind that gateway can technically call all of them. Such an
    # agent has no host sync of its own, so nothing that needs one (board, chat).
    via: str | None = None

    @model_validator(mode="after")
    def _served_needs_no_sync(self) -> "AgentReach":
        if self.via is not None:
            if not ID_RE.fullmatch(self.via):
                raise ValueError(f"via {self.via!r} must be an agent id")
            if self.board or self.chat or self.chat_local or self.chat_approvals:
                raise ValueError("an agent served by another's gateway has no sync: no board or chat for it")
        return self

    @field_validator("bind")
    @classmethod
    def _host_port(cls, v: str | None) -> str | None:
        if v is None:
            return v
        parts = urlsplit(f"//{v}")
        if not parts.hostname or parts.port is None or parts.path or any(c.isspace() for c in v):
            raise ValueError(f"bind {v!r} must be host:port (e.g. 0.0.0.0:9900)")
        return v

    @field_validator("transport")
    @classmethod
    def _known_transport(cls, v: str) -> str:
        if v != "a2a":
            raise ValueError(f"unsupported transport {v!r}; supported: a2a")
        return v

    @field_validator("endpoint")
    @classmethod
    def _http_url(cls, v: str) -> str:
        parts = urlsplit(v)
        parts.port  # raises ValueError on a non-numeric port
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.query or parts.fragment or any(
            c.isspace() for c in v
        ):
            raise ValueError(
                f"endpoint {v!r} must be an http(s) URL with no query or fragment "
                "(e.g. http://100.64.0.1:9900)"
            )
        return v

    @field_validator("network")
    @classmethod
    def _network_label(cls, v: str | None) -> str | None:
        if v is not None and not ID_RE.fullmatch(v):
            raise ValueError(f"network {v!r} must match {ID_RE.pattern}")
        return v

    @field_validator("callers")
    @classmethod
    def _caller_ids(cls, v: list[str] | None) -> list[str] | None:
        for name in v or []:
            if not ID_RE.fullmatch(name):
                raise ValueError(f"caller {name!r} must be an agent id matching {ID_RE.pattern}")
        return v

    @field_validator("capabilities")
    @classmethod
    def _capability_names(cls, v: list[str]) -> list[str]:
        for name in v:
            if not ID_RE.fullmatch(name):
                raise ValueError(f"capability {name!r} must match {ID_RE.pattern}")
        return v


# An operator's own AI client (Claude Code, Codex, any MCP client) as a member of the fleet. It
# is not an A2A endpoint: it is never called, never assigned a card, never sent mail. It has its
# own identity so what it does is recorded under its own name, and it uses the board and workflow
# tools with its own token (`python -m backend.mesh client-token <id>`). That is why an agent
# has a client block or a reach block, never both. Without a reach block it is inventory-only to
# everything that treats the mesh (peers, the mailbox, reminders, availability).
#
# `acts_for` binds the client to one operator (an email): it is whose requests the client reads and
# answers (backend/workflow.py), up to `max_clearance` and never above CL3. `enabled` is the off switch.
# They change only through /api/clients, by a person in a browser session; the client cannot.
class AgentClient(BaseModel):
    board: bool = True
    acts_for: str | None = None
    # `max_tier` is the name records were saved under before the clearance rename; it is still read.
    max_clearance: int = Field(3, validation_alias=AliasChoices("max_clearance", "max_tier"))
    enabled: bool = True

    @field_validator("max_clearance")
    @classmethod
    def _clearance_below_four(cls, v: int) -> int:
        if v < 0 or v > 3:
            raise ValueError("max_clearance is 0 to 3: CL4 and above are for a person in the web page or the app")
        return v

    @field_validator("acts_for")
    @classmethod
    def _an_operator_email(cls, v: str | None) -> str | None:
        if v is None:
            return v
        v = v.strip().casefold()
        if "@" not in v or len(v) > 254 or any(c.isspace() for c in v):
            raise ValueError(f"acts_for {v!r} must be an operator's email address")
        return v


# Names the mesh uses for itself ("owner": an agent's own owner, backend/chat.py)
# or as workflow eligibility sentinels; no agent may take one (see Agent.id).
RESERVED_AGENT_IDS = frozenset({"beacon", "human", "owner"})


class Agent(BaseModel):
    id: str
    type: str
    host: str
    profile: str | None = None
    # Names of fleet/templates/*.yaml fragments merged under `desired` (in
    # order) to produce the effective config — see backend/templates.py.
    # `desired` here always stays the agent's own overrides only; the merge
    # happens on read, never written back to the file.
    templates: list[str] = Field(default_factory=list)
    desired: dict = Field(default_factory=dict)
    # A member's email gives that person this agent in the UI (backend/members.py).
    owner: str | None = None
    notes: str | None = None
    # Lets the owner read this agent's logs. Off by default: logs of a shared
    # household agent hold other people's chats. Operator-set, like the owner.
    member_logs: bool = False
    # Groups for the access policy (fleet/policy.yaml, backend/policy.py).
    # On the agent, not the host: several agents often share one host.
    tags: list[str] = Field(default_factory=list)
    # Absent means this agent is inventory-only: Beacon can still deploy and
    # observe it, but call_agent refuses it until a reach block exists.
    reach: AgentReach | None = None
    # Present for an operator's own AI client instead of a reach block (see AgentClient).
    client: AgentClient | None = None

    @field_validator("desired")
    @classmethod
    def _wanted_commit(cls, v: dict) -> dict:
        check_hermes_commit(v)
        return v

    @model_validator(mode="after")
    def _client_has_no_reach(self):
        if self.client is not None and self.reach is not None:
            raise ValueError("an agent is either a client (it uses the board) or has a reach block (it is called), not both")
        return self

    @field_validator("tags")
    @classmethod
    def _tag_names(cls, v: list[str]) -> list[str]:
        for tag in v:
            if not ID_RE.fullmatch(tag):
                raise ValueError(f"tag {tag!r} must match {ID_RE.pattern}")
        return v

    @field_validator("id")
    @classmethod
    def _not_a_reserved_name(cls, v: str) -> str:
        # why: "beacon" is the mesh name for Beacon itself, and "human" is
        # the workflow sentinel for a signed browser operator. An agent with
        # either id would collide with a privileged identity/eligibility path.
        if v in RESERVED_AGENT_IDS:
            raise ValueError(f"{v!r} is reserved for Beacon; pick another agent id")
        return v


# ---------------------------------------------------------------------------
# Cron jobs
# ---------------------------------------------------------------------------

CRON_ACTIONS = ("restart", "push_config", "status")

# Standard 5-field cron: minute hour day-of-month month day-of-week.
# We deliberately do not support extended syntax (@yearly, L, W, #) in v1.
#
# One term is `*`, `*/step` (step >= 1 — `*/0` would divide by zero in
# scheduler._field_matches), a single value, or a range; a field is one or
# more terms joined by commas (mirrors scheduler._field_matches, which
# recurses on comma-split parts the same way). fullmatch, not match — the
# previous regex's `|` alternation split into three independently-anchored
# branches, so `.match()` accepted "*foo" (via the bare `^*` branch, which
# never checked what followed) and rejected "0,30" (no branch handled a
# plain comma list).
_CRON_TERM_RE = r"\*(?:/[1-9]\d*)?|\d+(?:-\d+)?"
_CRON_FIELD_RE = re.compile(rf"^(?:{_CRON_TERM_RE})(?:,(?:{_CRON_TERM_RE}))*$")


def _validate_cron_expression(value: str) -> str:
    value = value.strip()
    fields = value.split()
    if len(fields) != 5:
        raise ValueError(f"cron schedule must have exactly 5 fields, got {len(fields)}: {value!r}")
    names = ["minute", "hour", "day-of-month", "month", "day-of-week"]
    for name, field in zip(names, fields):
        if not _CRON_FIELD_RE.fullmatch(field):
            raise ValueError(f"invalid {name} field {field!r} in cron expression {value!r}")
    return value


class CronJob(BaseModel):
    id: str
    enabled: bool = True
    schedule: str
    timezone: str = "UTC"
    # Fixed set of Beacon-native actions. Shell execution is intentionally
    # excluded from v1 — it would be a large, hard-to-audit attack surface
    # and would bypass the clearance/confirm gates already wired into app.py.
    command: dict = Field(default_factory=dict)
    target_agent_ids: list[str] = Field(default_factory=list)
    timeout: int | None = Field(default=None, ge=1)
    owner: str | None = None
    notes: str | None = None
    # Runtime state, persisted so the UI can show last-run status.
    last_run_at: str | None = None
    last_run_status: str | None = None
    last_run_output: str | None = None

    @field_validator("id")
    @classmethod
    def _safe_id(cls, v: str) -> str:
        if not ID_RE.match(v):
            raise ValueError(f"cron job id {v!r} must match {ID_RE.pattern}")
        return v

    @field_validator("schedule")
    @classmethod
    def _safe_schedule(cls, v: str) -> str:
        return _validate_cron_expression(v)

    @field_validator("timezone")
    @classmethod
    def _safe_timezone(cls, v: str) -> str:
        # Was persisted and shown in the GUI but never actually read by the
        # scheduler (schedules were always evaluated in the caller's clock) —
        # now that scheduler.py honors it, an unknown zone name needs to be
        # caught here rather than silently doing nothing forever.
        try:
            zoneinfo.ZoneInfo(v)
        except zoneinfo.ZoneInfoNotFoundError:
            raise ValueError(f"unknown IANA timezone {v!r}") from None
        return v

    @field_validator("command")
    @classmethod
    def _safe_command(cls, v: dict) -> dict:
        action = v.get("action")
        if action not in CRON_ACTIONS:
            raise ValueError(f"unsupported cron action {action!r}; v1 supports: {', '.join(CRON_ACTIONS)}")
        return v

    @model_validator(mode="after")
    def _has_targets(self) -> "CronJob":
        if not self.target_agent_ids:
            raise ValueError("target_agent_ids must not be empty")
        return self
