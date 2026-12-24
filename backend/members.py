"""Members: people who see, and do a little with, the agents they own.

An operator (BEACON_ALLOWED_EMAILS) runs the fleet. A member is anyone whose
email an operator wrote as the `owner` of an agent: that field is the whole
list of members, so there is nothing to configure beside the agents, and
changing an owner changes who may log in. A member gets a short list of things
to do with their agents. The list is the whole design: auth.py
lets a member's session reach only the routes below, so a route added later is
closed to members until someone adds it here. Everything per-agent is also an
ownership check, answered 404 for another person's agent so a member cannot tell
which agents exist.

What a member may do, and why those:
- see their agents (a trimmed record: no endpoint, config or host details) and
  whether each answers over A2A;
- paste a secret to their agent, and reveal one it left for them;
- restart the gateway of their agent: reversible, the usual fix, CL2 with the
  same confirm gate as for an operator;
- read an agent's logs only where an operator turned `member_logs` on for it,
  since logs of a shared household agent hold other people's chats;
- work the board for their agents: cards assigned to them or made by them,
  comments, state changes. An agent's owner hears from it, and it from them;
- answer approvals and decisions that concern their agents: what the agent asks
  of "a human" is asked of its owner.
- turn on notifications in their own browser (backend/push.py);
- use the native app, and see and log out their own devices (backend/app_devices.py);
- use projects freely (backend/projects.py): start them for themselves or their agents,
  steer the ones on their side (other agents' cards in them included), and read and
  comment on the ones they or their agents take part in.
They also talk with their own agents (backend/chat.py).
Nothing else: no hosts, templates, policy, cron, config, deploy, enrollment,
or any other person's agent.
"""

import re

from . import projects, store, workflow

# (method, path, what the path names: an agent, a card, a workflow request, or nothing)
_ROUTES = [(method, re.compile(pattern), subject) for method, pattern, subject in (
    ("GET", r"/api/version", None),
    # A link into the page (backend/links.py): it only opens the page, which asks for what they may see.
    ("GET", r"/go/.+", None),
    ("GET", r"/api/clearances", None),
    ("GET", r"/api/agents", None),
    ("GET", r"/api/availability", None),
    ("GET", r"/api/agents/(?P<id>[^/]+)", "agent"),
    ("GET", r"/api/agents/(?P<id>[^/]+)/status", "agent"),
    ("POST", r"/api/agents/(?P<id>[^/]+)/restart", "agent"),
    ("GET", r"/api/agents/(?P<id>[^/]+)/logs", "logs"),
    # A link to a terminal that decides itself who gets in; only to a user that is theirs alone.
    ("GET", r"/api/agents/(?P<id>[^/]+)/terminal", "agent"),
    # Secrets of their own agents (backend/secret_pipe.py).
    ("GET", r"/api/agents/(?P<id>[^/]+)/secrets", "agent"),
    ("POST", r"/api/agents/(?P<id>[^/]+)/secrets", "agent"),
    ("POST", r"/api/agents/(?P<id>[^/]+)/secrets/[^/]+/reveal", "agent"),
    ("GET", r"/api/board", None),
    ("GET", r"/api/board/assignees", None),
    ("POST", r"/api/board/cards", None),
    ("GET", r"/api/board/cards/(?P<id>\d+)", "card"),
    # Projects they or their agents take part in; projects.py decides what they may change.
    ("GET", r"/api/roles", None),
    ("GET", r"/api/projects", None),
    ("POST", r"/api/projects", None),
    ("GET", r"/api/projects/(?P<id>\d+)", "project"),
    ("PATCH", r"/api/projects/(?P<id>\d+)", "project"),
    ("POST", r"/api/projects/(?P<id>\d+)/comments", "project"),
    ("POST", r"/api/projects/(?P<id>\d+)/merge", "project"),  # and they must steer both
    ("POST", r"/api/projects/(?P<id>\d+)/milestones", "project"),
    ("PATCH", r"/api/projects/(?P<id>\d+)/milestones/\d+", "project"),
    ("PATCH", r"/api/board/cards/(?P<id>\d+)", "card"),
    ("POST", r"/api/board/cards/(?P<id>\d+)/comments", "card"),
    ("PUT", r"/api/board/cards/(?P<id>\d+)/parent", "card"),
    ("POST", r"/api/board/cards/(?P<id>\d+)/dependencies", "card"),
    ("DELETE", r"/api/board/cards/(?P<id>\d+)/dependencies/\d+", "card"),
    ("GET", r"/api/board/cards/(?P<id>\d+)/references", "card"),
    ("POST", r"/api/board/cards/(?P<id>\d+)/references", "card"),
    ("PATCH", r"/api/board/cards/(?P<id>\d+)/references/\d+", "card"),
    ("DELETE", r"/api/board/cards/(?P<id>\d+)/references/\d+", "card"),
    ("GET", r"/api/workflows", None),
    ("GET", r"/api/workflows/(?P<id>\d+)", "workflow"),
    ("POST", r"/api/workflows/(?P<id>\d+)/respond", "workflow"),
    # Notifications on their own browser; push.send reaches only what notify
    # sends a member anyway (their agents, their approvals).
    ("GET", r"/api/push", None),
    ("POST", r"/api/push", None),
    ("DELETE", r"/api/push", None),
    # Their own devices logged in through the app; the routes themselves keep a member to their own
    # (backend/app_devices.py).
    ("GET", r"/api/app/devices", None),
    ("PUT", r"/api/app/devices/self/apns", None),
    ("PUT", r"/api/app/devices/self/sounds", None),
    ("PUT", r"/api/app/devices/self/preview", None),
    ("PUT", r"/api/app/devices/self/presence-key", None),
    ("GET", r"/api/app/badge", None),  # how many things wait on them
    # Agents' names and pictures (backend/profiles.py keeps them to the agents they may see, and
    # changes to their own).
    ("GET", r"/api/profiles", None),
    ("GET", r"/api/profiles/[^/]+/avatar", None),
    ("PUT", r"/api/profiles/[^/]+", None),
    ("PUT", r"/api/profiles/[^/]+/avatar", None),
    ("DELETE", r"/api/profiles/[^/]+/avatar", None),
    ("DELETE", r"/api/app/devices/[^/]+", None),
    # Talking with their own agents; backend/chat.py keeps every person, operators too, to their own.
    ("GET", r"/api/hermes-approvals", None),       # their own agents' only (backend/hermes_approvals.py)
    ("POST", r"/api/hermes-approvals/\d+", None),
    ("GET", r"/api/hermes-questions", None),
    ("POST", r"/api/hermes-questions/\d+", None),
    ("POST", r"/api/chat/unlock", None),
    ("GET", r"/api/chat/agents", None),
    # Letting the operator help with an agent: its owner only, which backend/chat.py checks.
    ("PUT", r"/api/chat/agents/[^/]+/help", None),
    # Yolo mode: their own agents only, which backend/yolo.py checks.
    ("PUT", r"/api/agents/[^/]+/yolo", None),
    ("GET", r"/api/yolo", None),
    ("GET", r"/api/chat/threads", None),
    ("GET", r"/api/chat/search", None),            # only in what that list shows
    ("POST", r"/api/chat/threads", None),
    ("GET", r"/api/chat/threads/\d+", None),
    ("POST", r"/api/chat/threads/\d+/messages", None),
    ("PATCH", r"/api/chat/threads/\d+", None),     # the name and the pin
    ("DELETE", r"/api/chat/threads/\d+", None),
    ("DELETE", r"/api/chat/messages/\d+", None),
    ("POST", r"/api/chat/files", None),
    ("GET", r"/api/chat/messages/\d+/file", None),
    ("GET", r"/api/chat/elsewhere", None),         # their own agents' only (backend/chat.py)
    # Their own agent's models (backend/agent_models.py checks that it is theirs).
    ("GET", r"/api/chat/agents/[^/]+/models", None),
    ("PUT", r"/api/chat/agents/[^/]+/models", None),
    ("GET", r"/api/chat/agents/[^/]+/sessions", None),
    ("GET", r"/api/chat/agents/[^/]+/sessions/[^/]+", None),
    ("POST", r"/api/chat/agents/[^/]+/sessions/[^/]+/continue", None),
)]


def owns(email: str, agent) -> bool:
    return bool(agent.owner) and agent.owner.casefold() == email.casefold()


def owns_any(email: str) -> bool:
    return any(owns(email, a) for a in store.list_agents())


def owned_ids(email: str) -> set[str]:
    return {a.id for a in store.list_agents() if owns(email, a)}


def assignable_ids(email: str) -> set[str]:
    """Where a member may hand a card: their own agents, and the ones the
    policy opens to every member (`members_may_assign`)."""
    from . import policy
    fleet = store.list_agents()
    return {a.id for a in fleet if owns(email, a)} | set(policy.assignable_to_members(policy.load(), fleet))


def _owned_agent(email: str, agent_id: str):
    try:
        agent = store.get_agent(agent_id)
    except (store.NotFound, store.InvalidId):
        return None
    return agent if owns(email, agent) else None


def card_manageable(email: str, card: dict) -> bool:
    """Theirs to change: they made it, their agent holds it, it is an intake card the operators
    opened to members, or it is in a project they or their agent steer."""
    from . import board, intake  # not at import: intake imports board, which imports this package's store
    if board.is_pr_conversation(card):
        return card_visible(email, card)
    if intake.is_intake(card):
        return intake.visibility()["members"]
    if card["created_by"].casefold() == email.casefold() or (
            card["assignee"] is not None and card["assignee"] in owned_ids(email)):
        return True
    project = projects.for_card(card.get("project"))
    return project is not None and projects.owner_side(email, project)


def card_filter(email: str):
    """card_visible for a list: what they take part in is looked up once, not per card."""
    from . import board, intake
    mine, seen = owned_ids(email), projects.visible_to(email)

    def visible(card: dict) -> bool:
        if board.is_pr_conversation(card):
            return bool(board.participant_ids(card) & mine)
        if intake.is_intake(card):
            return card["assignee"] in mine or intake.visibility()["members"]
        return (card["created_by"].casefold() == email.casefold() or card["assignee"] in mine
                or card.get("project") in seen)
    return visible


def card_visible(email: str, card: dict) -> bool:
    """Theirs, or in a project they take part in: they see the whole of it."""
    return card_filter(email)(card)


def _target_agent(request: dict) -> str | None:
    """The agent an approval is about: a push names it `agent_id`, an enrollment `agent`."""
    target = request.get("target") or {}
    named = target.get("agent_id") or target.get("agent")
    return named if isinstance(named, str) else None


def workflow_visible(email: str, request: dict) -> bool:
    """A request that asks a person, about one of the member's agents or from one."""
    if request["eligible_responder"] != "human":
        return email.casefold() in {request["requester"].casefold(), request["eligible_responder"].casefold()}
    return request["requester"].casefold() == email.casefold() or bool({request["requester"], _target_agent(request)} & owned_ids(email))


def check(method: str, path: str, email: str) -> tuple[int, str] | None:
    """None to let a member's request through, else (status, reason)."""
    if not path.startswith("/api/"):
        # The page itself (static files) and FastAPI's schema; everything the
        # page does goes through /api/ and is checked below.
        return None if method == "GET" else (403, "not available to members")
    for allowed_method, pattern, subject in _ROUTES:
        match = pattern.fullmatch(path)
        if allowed_method != method or match is None:
            continue
        if subject in ("agent", "logs"):
            agent = _owned_agent(email, match["id"])
            if agent is None:
                return 404, "no such agent"
            if subject == "logs" and not agent.member_logs:
                return 403, "an operator has not opened this agent's logs to its owner"
        elif subject == "card":
            try:
                from . import board
                card = board.get_card(int(match["id"]))
                visible = card_visible(email, card)
            except store.NotFound:
                visible = False
            if not visible:
                return 404, "no such card"
            # Taking part in a project lets them read and comment; changing a card is for
            # the card's side or the project's.
            if method != "GET" and not path.endswith("/comments") and not card_manageable(email, card):
                return 403, "only comments here: this card is someone else's, in a project you do not steer"
        elif subject == "project":
            try:
                visible = projects.find(int(match["id"]))["name"] in projects.visible_to(email)
            except store.NotFound:
                visible = False
            if not visible:
                return 404, "no such project"
        elif subject == "workflow":
            try:
                visible = workflow_visible(email, workflow.get(int(match["id"])))
            except workflow.WorkflowNotFound:
                visible = False
            if not visible:
                return 404, "no such workflow request"
        return None
    return 403, "not available to members"


def agent_view(agent, chat_open) -> dict:
    """What an owner sees of their agent. Not the endpoint, the desired config,
    templates or caller lists: those are the operator's."""
    return {"id": agent.id, "type": agent.type, "host": agent.host, "profile": agent.profile, "owner": agent.owner,
            "tags": agent.tags, "notes": agent.notes, "chat_open": chat_open, "member_logs": agent.member_logs,
            "reach": {"network": agent.reach.network, "board": agent.reach.board} if agent.reach else None}


def status_view(status: dict) -> dict:
    """The service's state and when it changed; not the host's error text."""
    return {k: v for k, v in status.items() if k in ("state", "active_state", "sub_state", "since")}


def availability_view(result: dict) -> dict:
    """State only: the detail names the endpoint and the connection error."""
    return {"state": result["state"], "last_pull_seconds_ago": result["last_pull_seconds_ago"], "detail": ""}


def workflow_view(request: dict) -> dict:
    """The request without its target, which for a config push holds the host's
    address and SSH settings. The plan hashes stay: a response has to name them."""
    shown = {k: v for k, v in request.items() if k != "target"}
    shown["target"] = {"agent": _target_agent(request)}
    return shown
