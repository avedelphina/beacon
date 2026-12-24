"""Durable, typed governance requests for board work.

Workflow rows are operational state, not desired fleet YAML. The plan snapshot is
kept on the request so an approval cannot silently authorize a later config or
target change. Responses are restricted to the declared actor and recorded as
append-only events alongside the current lifecycle state.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from typing import Any

from . import mesh, notify, opstore, store, workhours

logger = logging.getLogger(__name__)

CHANGES_WINDOW_SECONDS = 24 * 60 * 60  # how long a requester has to send a changed plan

REQUEST_KINDS = ("decision", "review", "approval", "question", "handoff")
STATES = (
    "pending", "approved", "claimed", "rejected", "changes_requested", "expired", "withdrawn",
    "stale", "executed", "verified", "failed", "execution_uncertain", "answered",
)
RESPONSE_ACTIONS = ("approved", "rejected", "changes_requested", "withdrawn", "choose_option", "answered")
OPEN_STATES = ("pending", "changes_requested", "approved")  # what the requester may still take back
OUTCOMES = ("executed", "failed")


class WorkflowError(ValueError):
    """Invalid workflow input or a request that cannot transition."""


class WorkflowNotFound(store.NotFound):
    pass


class UnauthorizedResponder(PermissionError):
    pass


class UnauthorizedWorkflowAccess(PermissionError):
    pass


class HumanApprovalRequired(PermissionError):
    pass


class StalePlan(WorkflowError):
    pass


def _tell(send, *args, **kwargs) -> None:
    """Send a notice after the change is committed. A failed notice is logged and costs
    neither the workflow change nor the card history that already record it."""
    try:
        send(*args, **kwargs)
    except Exception:
        logger.exception("workflow notice failed")


def json_text(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def plan_binding(payload: dict[str, Any], revision: str | None = None) -> dict[str, str]:
    """Return a stable revision/hash pair for an exact action plan."""
    digest = hashlib.sha256(json_text(payload).encode()).hexdigest()
    return {"plan_revision": revision or f"desired:{digest[:16]}", "plan_hash": digest}


def _decode(row: Any) -> dict:
    result = dict(row)
    result["require_human"] = bool(result.get("require_human"))
    for column, fallback in (("options_json", []), ("response_json", None), ("target_json", {}),
                             ("consulted_json", []), ("report_json", None)):
        raw = result.pop(column, None)
        if raw is None:
            result[column.removesuffix("_json")] = fallback
        else:
            result[column.removesuffix("_json")] = json.loads(raw)
    return result


def _is_responder(actor: str, eligible_responder: str) -> bool:
    """`actor` is the named responder. Emails differ only in case between a
    login and an owner field, so they compare without case; agent ids are lowercase."""
    return eligible_responder != "human" and actor.casefold() == eligible_responder.casefold()


ROLE_PREFIX = "role:"  # addressed to a class of agent (policy `roles`): any holder may answer


def _role(eligible_responder: str) -> str | None:
    return eligible_responder[len(ROLE_PREFIX):] if eligible_responder.startswith(ROLE_PREFIX) else None


def role_holders(requester: str, role: str) -> list[str]:
    """Who may answer a request to a class: agents of it that the requester may call, never itself.
    Looked up on every use, so a change of tags or policy takes effect at once."""
    from . import board, policy  # not at import: board's helpers, and it is loaded after this module
    if role not in (policy.load() or policy.Policy()).roles:
        return []
    return board.eligible_helpers(requester, [role])


def _delegate(actor: str) -> tuple[str, int] | None:
    """(the operator's email, the highest clearance it may answer) when `actor` is a client agent acting for an
    operator who still is one, and is switched on. A client reads what its operator reads and answers what
    its operator may hand it, never CL4 or 5 (schemas.AgentClient). Looked up on every call, so turning a
    client off, or removing the operator, takes effect at once."""
    try:
        agent = store.get_agent(actor)
    except (store.NotFound, store.InvalidId):
        return None
    client = agent.client
    if client is None or not client.enabled or not client.acts_for:
        return None
    from . import auth  # not at import: auth reads its settings when it loads
    if auth.role_for_email(client.acts_for) != "operator":
        return None
    return client.acts_for, min(client.max_clearance, 3)


def _delegate_note(request: dict, actor: str, delegate: tuple[str, int]) -> dict:
    """What this client may do with a request, and why not when it may not: shown to it, so that it can
    tell its operator about what only they can answer."""
    email, ceiling = delegate
    why = None
    if request["state"] != "pending":
        why = f"it is {request['state']}"
    elif request["require_human"]:
        why = "it was sent to a person: only a person in the web page or the app can answer it"
    elif request["clearance"] >= 4:
        why = "CL4 and above need your operator in the web page or the app: tell them, do not wait for it"
    elif request["clearance"] > ceiling:
        why = f"it is above this client's ceiling (CL{ceiling})"
    elif request["requester"].casefold() in (actor.casefold(), email):
        why = f"it was made by {request['requester']}: an independent reviewer must answer it"
    elif request["eligible_responder"].casefold() not in ("human", email):
        why = f"it is not addressed to {email}"
    return {"acting_for": email, "ceiling": ceiling, "can_answer": why is None, "why_not": why}


def _annotate(requests: list[dict], actor: str | None) -> list[dict]:
    """Adds to each request what a client agent may do with it. Who the caller is gets looked up once
    for the whole list: looked up per request, it was nearly all the time a long list took."""
    delegate = _delegate(actor) if actor else None
    if delegate is not None:
        for request in requests:
            request["delegate"] = _delegate_note(request, actor, delegate)
    return requests


def _visible(request: dict, actor: str, human: bool = False) -> bool:
    eligible_responder = request["eligible_responder"]
    if (role := _role(eligible_responder)) is not None and (
            (human and _is_operator(actor)) or (not human and actor in role_holders(request["requester"], role))):
        return True
    if (
        actor == request["requester"]
        or _is_responder(actor, eligible_responder)
        or (human and (eligible_responder == "human" or bool(request["require_human"])))
        or (human and request["clearance"] >= 4 and _is_operator(actor))  # an operator may always see CL4 and CL5
    ):
        return True
    delegate = _delegate(actor)  # a client reads what the operator it acts for reads
    return delegate is not None and _visible(request, delegate[0], True)


def _event(db, request_id: int, actor: str, kind: str, from_state: str | None,
           to_state: str | None, payload: Any = None, context_id: str | None = None) -> None:
    """Record a lifecycle change twice, in one transaction: in the detailed workflow ledger,
    and on the card's own timeline, so the card shows what was asked, answered and decided
    without the reader opening the request. Every mutation passes through here."""
    now = time.time()
    db.execute(
        "INSERT INTO workflow_events (request_id, actor, kind, from_state, to_state, payload_json, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (request_id, actor, kind, from_state, to_state, json_text(payload or {}), now),
    )
    row = db.execute("SELECT card_id, kind, title, eligible_responder FROM workflow_requests WHERE id = ?",
                     (request_id,)).fetchone()
    if row is not None:
        db.execute(
            "INSERT INTO card_events (card_id, author, kind, body, context_id, notice_id, created_at)"
            " VALUES (?, ?, 'workflow', ?, ?, NULL, ?)",
            (row["card_id"], actor, _card_text(request_id, row, kind, from_state, to_state, payload or {}),
             context_id or None, now))
        db.execute("UPDATE cards SET updated_at = ? WHERE id = ?", (now, row["card_id"]))


def _card_text(request_id: int, row, kind: str, from_state: str | None, to_state: str | None, payload: dict) -> str:
    label = f"workflow !{request_id} ({row['kind']}) {row['title'][:80]}"
    if kind == "created":
        text = f"{label}: asked {row['eligible_responder']}"
        if payload.get("replaces"):
            text += f", replacing !{payload['replaces']}"
        if payload.get("urgent_reason"):
            text += f", URGENT ({payload['urgent_reason']})"
        if payload.get("consulted"):
            return text + f" (after consulting {', '.join(payload['consulted'])})"
        if payload.get("consult_skipped"):
            return text + f" (no peer consulted: {payload['consult_skipped'][:120]})"
        return text + (" (no peer consulted)" if payload.get("consult_flag") else "")
    if kind == "responded":
        response = payload.get("response")
        detail = (response.get("note") or response.get("option") or response.get("text")
                  if isinstance(response, dict) else response)
        by = f" (by {payload['answered_by']} for {payload['on_behalf_of']})" if payload.get("answered_by") else ""
        return f"{label}: {to_state}{by}" + (f": {str(detail)[:300]}" if detail else "")
    if kind == "revised":
        return f"{label}: plan revised, " + ("pending again" if from_state == "changes_requested" else "still waiting")
    if kind == "reported":
        links = " ".join(link["url"] for link in payload["links"])
        return (f"{label}: {to_state}, as its requester reports (not checked by Beacon): {payload['note'][:300]}"
                + (f" {links}" if links else ""))
    if kind == "operators_told":
        return f"{label}: still waiting on {row['eligible_responder']}; the operators were told"
    if kind == "escalated":
        return f"{label}: needs a person: {payload.get('reason', '')[:200]}"
    if kind == "expired":
        return (f"{label}: expired, no changed plan was sent" if from_state == "changes_requested"
                else f"{label}: expired without an answer")
    reason = payload.get("reason")
    return f"{label}: {from_state or '-'} -> {to_state or '-'}" + (f" ({reason})" if reason else "")


def expire_due(now: float | None = None) -> int:
    """Expire everything past its time, for the scheduler: a request nobody reads is
    otherwise only swept when someone next looks. Returns how many."""
    with opstore.connect() as db:
        return _expire_due(db, time.time() if now is None else now)


def _expire_due(db, now: float) -> int:
    """A request still waiting for its responder (pending), or for its requester to send the
    changed plan (changes_requested), expires at its time, so a card cannot wait on one forever.

    An approved request never expires. `expires_at` is how long people have to answer, not a
    change window: agents read an approval that ran out as "the window closed" and refused to do
    what a person had said yes to. A time limit on the work itself belongs in the plan the person
    approved, and a change window would be a feature of its own."""
    rows = db.execute(
        "SELECT id, state FROM workflow_requests WHERE state IN ('pending', 'changes_requested')"
        " AND expires_at <= ?", (now,)
    ).fetchall()
    for row in rows:
        db.execute(
            "UPDATE workflow_requests SET state = 'expired', updated_at = ? WHERE id = ?",
            (now, row["id"]),
        )
        _event(db, row["id"], "beacon", "expired", row["state"], "expired")
    return len(rows)


MAX_CONSULTED = 5


def _consulted(consulted) -> list[dict]:
    """Who the requester asked before asking a person, and what they said: [{agent, said,
    context_id}]. It is the requester's own account, shown to the person; Beacon does not
    check it against the mailbox."""
    consulted = consulted or []
    if not isinstance(consulted, list) or len(consulted) > MAX_CONSULTED:
        raise WorkflowError(f"consulted is a list of at most {MAX_CONSULTED} entries")
    out = []
    for entry in consulted:
        agent = entry.get("agent") if isinstance(entry, dict) else None
        said = entry.get("said") if isinstance(entry, dict) else None
        thread = entry.get("context_id") if isinstance(entry, dict) else None
        if not isinstance(agent, str) or not agent.strip() or len(agent) > 64 \
                or not isinstance(said, str) or not said.strip() \
                or not (thread is None or (isinstance(thread, str) and len(thread) <= 200)):
            raise WorkflowError("each consulted entry is {agent, said, context_id?}: who you asked, and what they said")
        out.append({"agent": agent.strip(), "said": said.strip()[:500], "context_id": thread})
    return out


def _consult_skipped(reason) -> str | None:
    if reason is None or reason == "":
        return None
    if not isinstance(reason, str) or len(reason.strip()) > 300:
        raise WorkflowError("consult_skipped is a short reason, at most 300 characters")
    return reason.strip()


def _consult_flag(requester: str, eligible_responder: str, kind: str, consulted: list, skipped: str | None) -> str | None:
    """"missing" when an agent asks a person and neither consulted a peer nor said why not.
    Flagged, never refused: the person sees it and judges. Not for a request to an agent
    (that is itself the asking of a peer), not from a person, and not for a plain question."""
    if consulted or skipped or kind == "question":
        return None
    if eligible_responder != "human" and "@" not in eligible_responder:
        return None
    try:
        asker = store.get_agent(requester)
    except (store.NotFound, store.InvalidId):
        return None
    return "missing" if asker.reach is not None else None


def _validate_actor(actor: str) -> str:
    if not isinstance(actor, str) or not actor.strip():
        raise WorkflowError("actor must not be empty")
    return actor.strip()


def _validate_kind(kind: str) -> str:
    if kind not in REQUEST_KINDS:
        raise WorkflowError(f"kind must be one of {', '.join(REQUEST_KINDS)}")
    return kind


def validate_kind_for_clearance(kind: str, clearance: int) -> None:
    """Keep the request type aligned with the oversight required by its clearance."""
    _validate_kind(kind)
    if not isinstance(clearance, int) or clearance < 0 or clearance > 5:
        raise WorkflowError("clearance must be an integer from 0 to 5")
    required = "approval" if clearance >= 4 else "review" if clearance == 3 else None
    if required and kind != required:
        raise WorkflowError(f"CL{clearance} actions require a {required} request")


def _eligible(request: dict, actor: str, human: bool) -> bool:
    eligible_responder = request["eligible_responder"]
    if (delegate := _delegate(actor)) is not None and not human:
        return _delegate_note(request, actor, delegate)["can_answer"]
    if request["clearance"] >= 4 and human and _is_operator(actor):
        return actor.casefold() != request["requester"].casefold()  # an operator may always answer CL4, and only they CL5
    if request["clearance"] >= 5:
        return False
    if request["require_human"]:
        # Sent to a person: only a person in the browser answers. The named person if it names one;
        # otherwise (an agent, or any operator) any operator, since the agent it named may not.
        if not human or (request["clearance"] >= 3 and actor.casefold() == request["requester"].casefold()):
            return False
        return actor.casefold() == eligible_responder.casefold() if "@" in eligible_responder else True
    # `human` is an eligibility sentinel, never an agent identity. A browser
    # session is required even if an untrusted caller uses the same string.
    if eligible_responder == "human":
        return human and not (request["clearance"] >= 3 and actor == request["requester"])
    if (role := _role(eligible_responder)) is not None:
        if human:  # a person who runs the fleet may stand in for a class
            return _is_operator(actor) and not (request["clearance"] >= 3 and actor == request["requester"])
        return actor in role_holders(request["requester"], role)
    if _is_responder(actor, eligible_responder):
        return not (request["clearance"] >= 3 and actor.casefold() == request["requester"].casefold())
    return False


def _validate_requester_responder(requester: str, eligible_responder: str, clearance: int) -> None:
    # A review/approval is an independent control. Beacon may create a request,
    # but the requester cannot satisfy its own CL3+ gate.
    if clearance >= 3 and requester == eligible_responder:
        raise WorkflowError("CL3+ workflow requester and responder must be different actors")


def known_people() -> set[str]:
    """Who a request can be addressed to by email: the operators, and every
    agent's owner. Lowercase."""
    from . import auth  # not at import: auth reads its settings when it loads
    return set(auth.ALLOWED_EMAILS) | {a.owner.casefold() for a in store.list_agents() if a.owner}


def owner_of(agent_id: str) -> str | None:
    try:
        return store.get_agent(agent_id).owner or None
    except (store.NotFound, store.InvalidId):
        return None


def validate_participants(requester: str, eligible_responder: str) -> None:
    """Who may ask, and whom. The responder must be one a request can reach:
    before, any string was accepted, so a request addressed to a name nobody
    has (a first name, say) sat pending where no person and no agent could see
    or answer it until it expired."""
    try:
        source = store.get_agent(requester) if requester != mesh.BEACON_PEER else None
    except (store.NotFound, store.InvalidId):
        source = None  # a person (a REST call from the page), not an agent
    if source is not None and not mesh.has_board(source):
        raise UnauthorizedWorkflowAccess(f"{requester} is not authorized for workflow board access")
    if eligible_responder in {"human", requester}:
        return
    if (role := _role(eligible_responder)) is not None:
        if not role_holders(requester, role):
            raise WorkflowError(f"no agent of class {role!r} can be asked by {requester}: see role_list for the classes "
                                "and who in them you may ask")
        return
    if "@" in eligible_responder:
        if eligible_responder.casefold() not in known_people():
            raise WorkflowError(
                f"{eligible_responder!r} is neither an operator nor an agent's owner. Use \"human\" for any "
                "operator, or the owner's email (agent_owner tells you whose it is)")
        return
    try:
        target = store.get_agent(eligible_responder)
    except (store.NotFound, store.InvalidId):
        raise WorkflowError(
            f"{eligible_responder!r} is not someone a request can be addressed to. Use \"human\" for any "
            "operator, an agent id, or the email of an operator or of an agent's owner (agent_owner tells "
            "you who owns an agent)") from None
    if target.client is not None:
        raise WorkflowError(f"{eligible_responder!r} is an operator's client: it is not asked. Ask its operator "
                            "(agent_owner tells you whose it is), or use \"human\" for any operator")
    if source is not None and not mesh.may_call(requester, target):
        raise UnauthorizedWorkflowAccess(f"{eligible_responder} does not accept workflow requests from {requester}")


def _is_operator(email: str) -> bool:
    from . import auth  # not at import: auth reads its settings when it loads
    return auth.role_for_email(email) == "operator"


# Who is the human authority at each clearance. CL4 (execute with human approval) is the owner of the agent
# that asks, and an operator may always answer it. CL5 (human-only) is an operator. The doc these levels come
# from (DeepOcean's operating model) names the authority per object class; the owner of the asking agent is
# the nearest thing Beacon knows, and the operators stay the backstop.
OPERATOR_NUDGE_SECONDS = 4 * 3600  # working time (workhours) a CL4 waits on a non-operator owner before operators hear
URGENT_NUDGE_SECONDS = 30 * 60  # the same for an urgent one, on the clock
MAX_URGENT_REASON = 300


def _default_expiry(now: float, urgent: bool) -> float:
    """Two working days, so a request asked on Friday afternoon is still there when someone looks. An urgent one
    cannot wait that long by definition: 24 hours on the clock."""
    if urgent or workhours.window() is None:
        return now + 24 * 60 * 60
    return workhours.after(now, 2 * workhours.day_seconds())


def _urgent_reason(urgent_reason, eligible_responder: str) -> str | None:
    """Why this cannot wait for working hours. A reason, not a flag: the person woken by it reads why."""
    if urgent_reason is None:
        return None
    if not isinstance(urgent_reason, str) or not urgent_reason.strip() or len(urgent_reason) > MAX_URGENT_REASON:
        raise WorkflowError(f"urgent_reason must say in 1 to {MAX_URGENT_REASON} characters what breaks if this waits")
    if eligible_responder != "human" and "@" not in eligible_responder:
        raise WorkflowError("urgent_reason is only for a request to a person; agents answer at any hour")
    return urgent_reason.strip()


def _route_clearance(requester: str, eligible_responder: str, clearance: int) -> str:
    """Where a CL4 or CL5 request goes. CL4 asked of "human" by an agent that has an owner goes to that owner;
    CL4 may also name an operator. CL5 goes to an operator ("human", or an operator's email), never to an
    owner who is not one. Below CL4 the request is addressed as asked."""
    if clearance < 4:
        return eligible_responder
    named = "@" in eligible_responder
    if clearance >= 5:
        if eligible_responder == "human" or (named and _is_operator(eligible_responder)):
            return eligible_responder
        raise WorkflowError("clearance 5 (human-only) goes to an operator: address it to \"human\" (any operator) or "
                            "to an operator's email, not to an agent or to an agent's owner")
    try:
        owner = store.get_agent(requester).owner  # a person or Beacon asking has none
    except (store.NotFound, store.InvalidId):
        owner = None
    if eligible_responder == "human":
        return owner.casefold() if owner else "human"
    if named and (_is_operator(eligible_responder) or (owner and eligible_responder.casefold() == owner.casefold())):
        return eligible_responder
    raise WorkflowError("clearance 4 (execute with human approval) goes to the owner of the agent that asks"
                        + (f" ({owner})" if owner else "") + " or to an operator, not to an agent or to someone else")


def _non_empty(name: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise WorkflowError(f"{name} must not be empty")
    return value.strip()


def _checked_options(kind: str, options: list[str] | None) -> list[str]:
    options = options or []
    if not isinstance(options, list) or any(not isinstance(option, str) or not option.strip() for option in options):
        raise WorkflowError("options must be a list of non-empty strings")
    if len(set(options)) != len(options):
        raise WorkflowError("options must not contain duplicates")
    if kind == "decision" and not options:
        raise WorkflowError("decision requests require at least one option")
    if kind in ("question", "handoff") and options:
        raise WorkflowError(f"{kind} requests take no options")
    return options


def _checked_people(kind: str, requester: str, eligible_responder: str, clearance: Any) -> tuple[str, str]:
    """Who asks and who may answer, validated together, with the answer routed by clearance."""
    requester = _validate_actor(requester)
    eligible_responder = _validate_actor(eligible_responder)
    if "@" in eligible_responder:
        eligible_responder = eligible_responder.casefold()
    if not isinstance(clearance, int) or clearance < 0 or clearance > 5:
        raise WorkflowError("clearance must be an integer from 0 to 5")
    validate_kind_for_clearance(kind, clearance)
    if _role(eligible_responder) is not None and kind == "handoff":
        raise WorkflowError("a handoff names one agent; to let any agent of a class take a card, ask for help with it")
    _validate_requester_responder(requester, eligible_responder, clearance)
    validate_participants(requester, eligible_responder)
    return requester, _route_clearance(requester, eligible_responder, clearance)


def create(*, card_id: int, kind: str, requester: str, eligible_responder: str,
           capability: str, clearance: int, title: str, summary: str,
           options: list[str] | None, target: dict[str, Any] | None,
           plan_revision: str, plan_hash: str, expires_at: float | None = None,
           now: float | None = None, context_id: str | None = None,
           consulted: list[dict] | None = None, consult_skipped: str | None = None,
           urgent_reason: str | None = None, replaces: int | None = None) -> dict:
    """Create one pending request and its initial history event, on the card as well."""
    if kind not in REQUEST_KINDS:
        raise WorkflowError(f"kind must be one of {', '.join(REQUEST_KINDS)}")
    capability = _non_empty("capability", capability)
    requester, eligible_responder = _checked_people(kind, requester, eligible_responder, clearance)
    title = _non_empty("title", title)
    summary = _non_empty("summary", summary)
    plan_revision = _non_empty("plan_revision", plan_revision)
    plan_hash = _non_empty("plan_hash", plan_hash)
    options = _checked_options(kind, options)
    target = target or {}
    if not isinstance(target, dict):
        raise WorkflowError("target must be an object")
    consulted = _consulted(consulted)
    consult_skipped = _consult_skipped(consult_skipped)
    flag = _consult_flag(requester, eligible_responder, kind, consulted, consult_skipped)
    urgent_reason = _urgent_reason(urgent_reason, eligible_responder)
    now = time.time() if now is None else now
    expires_at = _default_expiry(now, urgent_reason is not None) if expires_at is None else expires_at
    if not isinstance(expires_at, (int, float)) or expires_at <= now:
        raise WorkflowError("expires_at must be in the future")

    with opstore.connect() as db:
        if db.execute("SELECT 1 FROM cards WHERE id = ?", (card_id,)).fetchone() is None:
            raise WorkflowNotFound(f"card {card_id} not found")
        replaced = None
        if replaces is not None:
            replaced = _own(db, replaces, requester)
            if replaced["card_id"] != card_id:
                raise WorkflowError(f"workflow request {replaces} is on another card")
            if replaced["state"] == "claimed":
                raise WorkflowError(f"workflow request {replaces} is being carried out and cannot be replaced")
        request_id = db.execute(
            "INSERT INTO workflow_requests (card_id, kind, state, requester, eligible_responder, capability, clearance, "
            "title, summary, options_json, target_json, plan_revision, plan_hash, expires_at, created_at, updated_at,"
            " consulted_json, consult_skipped, consult_flag, urgent_reason, replaces_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (card_id, kind, "pending", requester, eligible_responder, capability, clearance, title, summary,
             json_text(options), json_text(target), plan_revision, plan_hash, expires_at, now, now,
             json_text(consulted), consult_skipped, flag, urgent_reason, replaces),
        ).lastrowid
        _event(db, request_id, requester, "created", None, "pending", {
            "kind": kind, "capability": capability, "clearance": clearance,
            "consulted": [c["agent"] for c in consulted], "consult_skipped": consult_skipped, "consult_flag": flag,
            "urgent_reason": urgent_reason, "replaces": replaces,
        }, context_id)
        if replaced is not None and replaced["state"] in OPEN_STATES:
            _withdraw(db, replaced, requester, f"replaced by !{request_id}", context_id)
        if replaced is not None:  # a card that waited on the old request now waits on this one
            db.execute("UPDATE cards SET waiting_on = ? WHERE id = ? AND waiting_on = ?",
                       (f"workflow:{request_id}", card_id, f"workflow:{replaces}"))
    created = get(request_id)
    from . import yolo  # it imports this module's callers
    if (answered := yolo.answer(created)) is not None:
        return answered  # nobody to ask: the owner said yes in advance
    _tell(notify.workflow_created, created)  # after the commit: a notice must never undo the request
    return created


def list_requests(*, card_id: int | None = None, state: str | None = None,
                  include_done: bool = True, actor: str | None = None, human: bool = False) -> list[dict]:
    with opstore.connect() as db:
        _expire_due(db, time.time())
        clauses, params = [], []
        if card_id is not None:
            clauses.append("card_id = ?")
            params.append(card_id)
        if state:
            if state not in STATES:
                raise WorkflowError(f"unknown workflow state {state!r}")
            clauses.append("state = ?")
            params.append(state)
        if not include_done:
            clauses.append("state NOT IN ('executed', 'verified', 'failed', 'execution_uncertain', 'rejected', 'withdrawn', 'expired', 'stale', 'answered')")
        if actor is not None:
            viewers = [(actor, human)]
            if (delegate := _delegate(actor)) is not None:
                viewers.append((delegate[0], True))  # a client also sees what its operator sees
            alternatives = []
            for name, as_person in viewers:
                if as_person:
                    alternatives.append("(requester = ? OR lower(eligible_responder) = lower(?) OR eligible_responder = 'human'"
                                        " OR require_human = 1" + (" OR clearance >= 4 OR eligible_responder LIKE 'role:%')"
                                                                  if _is_operator(name) else ")"))
                else:  # requests to a class are filtered below: who holds it is not in this table
                    alternatives.append("(requester = ? OR (eligible_responder != 'human' AND lower(eligible_responder) = lower(?))"
                                        " OR eligible_responder LIKE 'role:%')")
                params.extend((name, name))
            clauses.append("(" + " OR ".join(alternatives) + ")")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = db.execute(f"SELECT * FROM workflow_requests {where} ORDER BY updated_at DESC, id DESC", params).fetchall()
    found = [_decode(row) for row in rows]
    if actor is not None:
        found = [r for r in found if _role(r["eligible_responder"]) is None or _visible(r, actor, human)]
    return _annotate(found, actor)


def get(request_id: int, actor: str | None = None, human: bool = False) -> dict:
    with opstore.connect() as db:
        _expire_due(db, time.time())
        row = db.execute("SELECT * FROM workflow_requests WHERE id = ?", (request_id,)).fetchone()
        if row is None:
            raise WorkflowNotFound(f"workflow request {request_id} not found")
        result = _decode(row)
        if actor is not None and not _visible(result, actor, human):
            raise UnauthorizedWorkflowAccess(f"{actor} cannot access workflow request {request_id}")
        events = db.execute("SELECT * FROM workflow_events WHERE request_id = ? ORDER BY id", (request_id,)).fetchall()
    result["events"] = []
    for event in events:
        item = dict(event)
        item["payload"] = json.loads(item.pop("payload_json"))
        result["events"].append(item)
    return _annotate([result], actor)[0]


def respond(request_id: int, *, actor: str, human: bool, action: str,
            response: Any, plan_revision: str, plan_hash: str, context_id: str | None = None,
            yolo: bool = False) -> dict:
    """Record a response if actor, plan binding, and lifecycle all permit it."""
    actor = _validate_actor(actor)
    if action not in RESPONSE_ACTIONS:
        raise WorkflowError(f"action must be one of {', '.join(RESPONSE_ACTIONS)}")
    delegate = None if human else _delegate(actor)  # an operator's client answering for them, or None
    with opstore.connect() as db:
        _expire_due(db, time.time())
        row = db.execute("SELECT * FROM workflow_requests WHERE id = ?", (request_id,)).fetchone()
        if row is None:
            raise WorkflowNotFound(f"workflow request {request_id} not found")
        request = _decode(row)
        if request["state"] != "pending":
            if request["state"] == "expired":
                db.commit()
            raise WorkflowError(f"workflow request {request_id} is {request['state']}")
        if request["require_human"] and not human:
            raise HumanApprovalRequired(f"workflow request {request_id} was sent to a person: only a person in the "
                                        f"web page or the app may answer it ({request['escalated_reason']})")
        if delegate is not None and request["clearance"] >= 4 and _visible(request, actor, False):
            # Not for a client to answer, and not for it to leave unmentioned: the operator is told now.
            _tell(notify.client_needs_person, request, actor, delegate[0])
            raise HumanApprovalRequired(f"workflow request {request_id} is clearance {request['clearance']}: only a person in the "
                                        f"web page or the app may answer it. {delegate[0]} has been told")
        if not _eligible(request, actor, human):
            why = f": {_delegate_note(request, actor, delegate)['why_not']}" if delegate is not None else ""
            raise UnauthorizedResponder(f"{actor} is not eligible to respond to workflow request {request_id}{why}")
        if request["clearance"] >= 4 and not human:
            raise HumanApprovalRequired("CL4/CL5 workflow responses require a human browser session")
        if plan_revision != request["plan_revision"] or plan_hash != request["plan_hash"]:
            # Refused and left pending: the requester may update a waiting request, so an answer
            # from an older page is expected, and must not end the request for everyone.
            raise StalePlan("the plan changed since you read it: reload, read it again, then answer")
        if request["kind"] == "question":
            # A question is answered in free text, or declined. Nothing else applies to it.
            if action not in ("answered", "rejected"):
                raise WorkflowError("question requests are answered with action answered, or declined with rejected")
            text = response.get("text") if isinstance(response, dict) else response
            if action == "answered":
                if not isinstance(text, str) or not text.strip():
                    raise WorkflowError("an answer needs text")
                response = {"text": text.strip()}
        elif action == "answered":
            raise WorkflowError("only question requests take action answered")
        if request["kind"] == "handoff" and action == "choose_option":
            raise WorkflowError("a handoff is accepted (approved), declined (rejected) or sent back (changes_requested)")
        if request["kind"] == "decision":
            option = response.get("option") if isinstance(response, dict) else response
            if action == "choose_option" and option not in request["options"]:
                raise WorkflowError(f"option must be one of {', '.join(request['options'])}")
            if action == "approved" and isinstance(response, dict) and "option" in response and response["option"] not in request["options"]:
                raise WorkflowError(f"option must be one of {', '.join(request['options'])}")
        if action == "choose_option":
            state = "approved"
        elif action == "answered":
            state = "answered"
        elif action in ("approved", "rejected", "changes_requested", "withdrawn"):
            state = action
        else:  # defensive; action is validated above
            raise WorkflowError(f"unsupported response action {action!r}")
        now = time.time()
        # Asking for changes starts the requester's own window to send them, so a responder who
        # took most of the request's time does not leave the requester almost none.
        expires_at = max(request["expires_at"], now + CHANGES_WINDOW_SECONDS) if state == "changes_requested" \
            else request["expires_at"]
        answered_by, on_behalf_of = (actor, delegate[0]) if delegate is not None else (None, None)
        if yolo:  # not the person themselves: the record says so wherever it is read
            answered_by, on_behalf_of = "yolo", actor
        db.execute(
            "UPDATE workflow_requests SET state = ?, response_json = ?, responded_at = ?, updated_at = ?,"
            " expires_at = ?, answered_by = ?, on_behalf_of = ? WHERE id = ?",
            (state, json_text(response), now, now, expires_at, answered_by, on_behalf_of, request_id),
        )
        _event(db, request_id, actor, "responded", "pending", state, {
            "action": action, "plan_revision": plan_revision, "plan_hash": plan_hash, "response": response,
            **({"answered_by": answered_by, "on_behalf_of": on_behalf_of} if answered_by else {}),
        }, context_id)
        if request["kind"] == "handoff" and state == "approved":
            _hand_over(db, request, actor, context_id)
    answered = get(request_id)
    _tell(notify.workflow_answered, answered, actor)
    if delegate is not None:
        _tell(notify.workflow_answered_for, answered, actor, delegate[0])  # the operator hears what was answered for them
    return answered


def _hand_over(db, request: dict, actor: str, context_id: str | None) -> None:
    """An accepted handoff gives the card to the agent that accepted it. The asking agent
    already passed the access policy when it addressed the request, so no new permission is
    created here. A handoff to a person or to "human" changes nothing: the card names agents.
    Recorded as an ordinary assignment on the card."""
    try:
        agent = store.get_agent(request["eligible_responder"])
    except (store.NotFound, store.InvalidId):
        return
    if agent.reach is None:
        return
    card = db.execute("SELECT assignee FROM cards WHERE id = ?", (request["card_id"],)).fetchone()
    if card is None or card["assignee"] == agent.id:
        return
    now = time.time()
    db.execute("UPDATE cards SET assignee = ?, updated_at = ? WHERE id = ?", (agent.id, now, request["card_id"]))
    db.execute(
        "INSERT INTO card_events (card_id, author, kind, body, context_id, notice_id, created_at)"
        " VALUES (?, ?, 'assign', ?, ?, NULL, ?)",
        (request["card_id"], actor, f"{card['assignee'] or '-'} -> {agent.id} (handoff !{request['id']} accepted)",
         context_id or None, now))


def escalate(request_id: int, *, actor: str, human: bool, reason: str, context_id: str | None = None) -> dict:
    """Send a pending request to a person. A clearance belongs to the capability (a CL3 action stays CL3 when
    Beacon runs it), so a request cannot become a CL4 one; this is the one-way step instead. Whoever may
    answer it, an agent reviewing it included, can say "I am not sure, a person should look at this".
    The request keeps its plan binding and clearance, and from then on only a person (web page or app) may
    answer it. Nothing clears the flag but that person's answer. CL4 and CL5 requests already need one."""
    actor = _validate_actor(actor)
    if not isinstance(reason, str) or not reason.strip() or len(reason.strip()) > 300:
        raise WorkflowError("say why a person should look at it, in at most 300 characters")
    reason = reason.strip()
    with opstore.connect() as db:
        _expire_due(db, time.time())
        row = db.execute("SELECT * FROM workflow_requests WHERE id = ?", (request_id,)).fetchone()
        if row is None:
            raise WorkflowNotFound(f"workflow request {request_id} not found")
        request = _decode(row)
        if request["state"] != "pending":
            raise WorkflowError(f"workflow request {request_id} is {request['state']}")
        if request["clearance"] >= 4:
            raise WorkflowError("CL4 and CL5 requests already need a person in the web page or the app")
        if request["require_human"]:
            return get(request_id)  # already sent to a person: nothing to add, nothing to record
        if not _eligible(request, actor, human):
            raise UnauthorizedResponder(f"{actor} is not eligible to answer workflow request {request_id}, so it "
                                        "cannot send it to a person either")
        db.execute("UPDATE workflow_requests SET require_human = 1, escalated_by = ?, escalated_reason = ?,"
                   " updated_at = ? WHERE id = ?", (actor, reason, time.time(), request_id))
        _event(db, request_id, actor, "escalated", "pending", "pending", {"reason": reason}, context_id)
    escalated = get(request_id)
    _tell(notify.workflow_escalated, escalated, actor)
    return escalated


def nudge_operators(now: float | None = None) -> int:
    """A CL4 request addressed to an owner who is not an operator and still pending: tell the operators once,
    since they may always answer it. After 4 working hours, or 30 minutes on the clock when urgent. For the
    scheduler. Returns how many."""
    now = time.time() if now is None else now
    told = []
    with opstore.connect() as db:
        _expire_due(db, now)
        rows = db.execute(
            "SELECT * FROM workflow_requests WHERE state = 'pending' AND clearance = 4 AND operators_told_at IS NULL"
            " AND eligible_responder LIKE '%@%'").fetchall()
        for row in rows:
            request = _decode(row)
            if _is_operator(request["eligible_responder"]):
                continue  # an operator already has it
            due = (request["created_at"] + URGENT_NUDGE_SECONDS if request["urgent_reason"]
                   else workhours.after(request["created_at"], OPERATOR_NUDGE_SECONDS))
            if now < due:
                continue
            db.execute("UPDATE workflow_requests SET operators_told_at = ? WHERE id = ?", (now, request["id"]))
            _event(db, request["id"], "beacon", "operators_told", "pending", "pending", {})
            told.append(request)
    for request in told:
        _tell(notify.workflow_waiting_on_owner, get(request["id"]))
    return len(told)


def _own(db, request_id: int, actor: str) -> dict:
    """The request, for the one who made it."""
    row = db.execute("SELECT * FROM workflow_requests WHERE id = ?", (request_id,)).fetchone()
    if row is None:
        raise WorkflowNotFound(f"workflow request {request_id} not found")
    request = _decode(row)
    if actor.casefold() != request["requester"].casefold():
        raise UnauthorizedWorkflowAccess(f"{actor} did not make workflow request {request_id}")
    return request


def _short(text, what: str, limit: int) -> str:
    if not isinstance(text, str) or not text.strip() or len(text.strip()) > limit:
        raise WorkflowError(f"say {what}, in at most {limit} characters")
    return text.strip()


def _withdraw(db, request: dict, actor: str, reason: str, context_id: str | None) -> None:
    changed = db.execute(
        "UPDATE workflow_requests SET state = 'withdrawn', updated_at = ? WHERE id = ? AND state = ?"
        " AND state IN ('pending', 'changes_requested', 'approved')", (time.time(), request["id"], request["state"]))
    if changed.rowcount != 1:
        raise WorkflowError(f"workflow request {request['id']} is {request['state']}: there is nothing to withdraw")
    _event(db, request["id"], actor, "state_changed", request["state"], "withdrawn", {"reason": reason}, context_id)


def withdraw(request_id: int, *, actor: str, reason: str, context_id: str | None = None) -> dict:
    """The requester takes back its own request, an approval included: nothing may be done on it after."""
    actor = _validate_actor(actor)
    reason = _short(reason, "why you withdraw it", 300)
    with opstore.connect() as db:
        _expire_due(db, time.time())
        _withdraw(db, _own(db, request_id, actor), actor, reason, context_id)
    return get(request_id)


def report(request_id: int, *, actor: str, outcome: str, note: str, links: list | None = None,
           context_id: str | None = None) -> dict:
    """What the requester says became of an approved request it carried out outside Beacon, so the
    request does not stay "approved" for good. Its own account, kept as such: Beacon checks nothing."""
    from . import board  # not at import: board imports what imports this module
    actor = _validate_actor(actor)
    if outcome not in OUTCOMES:
        raise WorkflowError(f"outcome must be one of {', '.join(OUTCOMES)}")
    note = _short(note, "what happened", 1000)
    links = board._links(links or [])
    now = time.time()
    said = {"outcome": outcome, "note": note, "links": links, "by": actor, "at": now}
    with opstore.connect() as db:
        _expire_due(db, now)
        request = _own(db, request_id, actor)
        if request["kind"] not in ("approval", "review", "decision"):
            raise WorkflowError(f"a {request['kind']} has no outcome to report")
        changed = db.execute(
            "UPDATE workflow_requests SET state = ?, report_json = ?, updated_at = ? WHERE id = ? AND state = 'approved'",
            (outcome, json_text(said), now, request_id))
        if changed.rowcount != 1:
            raise WorkflowError(f"workflow request {request_id} is {request['state']}, not approved")
        _event(db, request_id, actor, "reported", "approved", outcome, said, context_id)
    return get(request_id)


def revise(request_id: int, *, actor: str, plan_revision: str, plan_hash: str,
           title: str | None = None, summary: str | None = None, options: list[str] | None = None,
           target: dict[str, Any] | None = None, expires_at: float | None = None,
           context_id: str | None = None) -> dict:
    """The requester changes its own plan, while the request waits or after "changes requested": same
    request, pending under a new binding, so an answer given to the old text is refused. An approved or
    answered request is never rewritten, so an approval still covers exactly one plan: a new plan after
    that is a new request that `replaces` it."""
    actor = _validate_actor(actor)
    if not isinstance(plan_revision, str) or not plan_revision.strip():
        raise WorkflowError("plan_revision must not be empty")
    if not isinstance(plan_hash, str) or not plan_hash.strip():
        raise WorkflowError("plan_hash must not be empty")
    with opstore.connect() as db:
        _expire_due(db, time.time())
        request = _own(db, request_id, actor)
        was = request["state"]
        instead = f"make a new request with replaces={request_id}"
        if was not in ("pending", "changes_requested"):
            raise WorkflowError(f"workflow request {request_id} is {was} and cannot be revised: {instead}")
        if request["capability"] == "enroll":
            raise WorkflowError("Beacon writes an enrollment request: withdraw it and call enroll_request again")
        # The app's lock-screen Approve answers whatever the plan is by then (apns.category), so a
        # waiting request that offers it must not change under the person.
        if (was == "pending" and request["kind"] in ("approval", "review") and request["clearance"] < 4
                and notify._people_to_ask(request)):
            raise WorkflowError(f"a person can approve this from a lock screen without reading a change: {instead}")
        used = {request["plan_hash"]} | {
            json.loads(row["payload_json"]).get("previous_plan_hash") for row in db.execute(
                "SELECT payload_json FROM workflow_events WHERE request_id = ? AND kind = 'revised'", (request_id,))}
        if plan_hash.strip() in used:
            raise WorkflowError("the plan binding is unchanged or was used before: revise the plan, then bind the new one")
        title = request["title"] if title is None else title.strip()
        summary = request["summary"] if summary is None else summary.strip()
        options = request["options"] if options is None else options
        target = request["target"] if target is None else target
        if not title or not summary:
            raise WorkflowError("title and summary must not be empty")
        if (not isinstance(options, list) or any(not isinstance(o, str) or not o.strip() for o in options)
                or len(set(options)) != len(options)):
            raise WorkflowError("options must be a list of unique, non-empty strings")
        if request["kind"] == "decision" and not options:
            raise WorkflowError("decision requests require at least one option")
        if request["kind"] in ("question", "handoff") and options:
            raise WorkflowError(f"{request['kind']} requests take no options")
        if not isinstance(target, dict):
            raise WorkflowError("target must be an object")
        now = time.time()
        expires_at = _default_expiry(now, request["urgent_reason"] is not None) if expires_at is None else expires_at
        if not isinstance(expires_at, (int, float)) or expires_at <= now:
            raise WorkflowError("expires_at must be in the future")
        db.execute(
            "UPDATE workflow_requests SET state = 'pending', title = ?, summary = ?, options_json = ?, "
            "target_json = ?, plan_revision = ?, plan_hash = ?, expires_at = ?, response_json = NULL, "
            "responded_at = NULL, updated_at = ? WHERE id = ? AND state = ?",
            (title, summary, json_text(options), json_text(target), plan_revision.strip(), plan_hash.strip(),
             expires_at, now, request_id, was),
        )
        # The earlier answer stays in the history: the responder's note is what the change answers.
        _event(db, request_id, actor, "revised", was, "pending", {
            "plan_revision": plan_revision, "plan_hash": plan_hash, "previous_plan_hash": request["plan_hash"],
        }, context_id)
    revised = get(request_id)
    from . import yolo
    if (answered := yolo.answer(revised)) is not None:
        return answered
    _tell(notify.workflow_created, revised, revised=True)
    return revised


def authorize(*, request_id: int | None, capability: str, clearance: int, actor: str,
               human: bool, target: dict[str, Any], plan_revision: str,
               plan_hash: str) -> dict | None:
    """Atomically claim an approved, exact-bound request for one execution."""
    if clearance < 3:
        return None
    actor = _validate_actor(actor)
    if request_id is None:
        raise WorkflowError(
            f"CL{clearance} execution requires an approved workflow request; "
            f"create one with plan_revision={plan_revision!r} and plan_hash={plan_hash!r}"
        )
    with opstore.connect() as db:
        _expire_due(db, time.time())
        row = db.execute("SELECT * FROM workflow_requests WHERE id = ?", (request_id,)).fetchone()
        if row is None:
            raise WorkflowNotFound(f"workflow request {request_id} not found")
        request = _decode(row)
        if not (
            actor == request["requester"]
            or _is_responder(actor, request["eligible_responder"])
            or (human and request["eligible_responder"] == "human")
        ):
            raise UnauthorizedWorkflowAccess(f"{actor} cannot execute workflow request {request_id}")
        if request["state"] != "approved":
            if request["state"] == "expired":
                db.commit()
            raise WorkflowError(f"workflow request {request_id} is {request['state']}, not approved")
        if request["capability"] != capability or request["clearance"] != clearance:
            raise WorkflowError("workflow request capability or clearance does not match the action")
        if request["target"] != target:
            now = time.time()
            changed = db.execute("UPDATE workflow_requests SET state = 'stale', updated_at = ? WHERE id = ? AND state = 'approved'", (now, request_id))
            if changed.rowcount == 1:
                _event(db, request_id, actor, "state_changed", "approved", "stale", {"reason": "execution target changed"})
            raise StalePlan("approved workflow request target does not match the current action")
        if request["plan_revision"] != plan_revision or request["plan_hash"] != plan_hash:
            now = time.time()
            changed = db.execute("UPDATE workflow_requests SET state = 'stale', updated_at = ? WHERE id = ? AND state = 'approved'", (now, request_id))
            if changed.rowcount == 1:
                _event(db, request_id, actor, "state_changed", "approved", "stale", {"reason": "plan changed"})
            raise StalePlan("approved workflow request is stale for the current plan")
        if clearance >= 4 and not human:
            raise HumanApprovalRequired("CL4/CL5 actions require a human browser session; MCP callers cannot execute them")
        now = time.time()
        claimed = db.execute(
            "UPDATE workflow_requests SET state = 'claimed', updated_at = ? WHERE id = ? AND state = 'approved'",
            (now, request_id),
        )
        if claimed.rowcount != 1:
            raise WorkflowError(f"workflow request {request_id} was already claimed")
        _event(db, request_id, actor, "state_changed", "approved", "claimed", {
            "capability": capability, "clearance": clearance, "plan_revision": plan_revision, "plan_hash": plan_hash,
        })
        request["state"] = "claimed"
    return request


def claim_approved(request_id: int, *, actor: str, capability: str) -> dict:
    """Claim a person-approved request for its own requester, with no browser
    session at claim time (authorize() wants one for CL4). Safe only for a
    capability whose result goes to the requester and does nothing until a
    person said yes: respond() already made that yes a human browser session,
    and the target is what that person saw, so it is read from the request."""
    actor = _validate_actor(actor)
    with opstore.connect() as db:
        _expire_due(db, time.time())
        row = db.execute("SELECT * FROM workflow_requests WHERE id = ?", (request_id,)).fetchone()
        if row is None:
            raise WorkflowNotFound(f"workflow request {request_id} not found")
        request = _decode(row)
        if request["requester"] != actor:
            raise UnauthorizedWorkflowAccess(f"{actor} cannot claim workflow request {request_id}")
        if request["capability"] != capability or request["clearance"] != 4 or request["eligible_responder"] != "human":
            raise WorkflowError(f"workflow request {request_id} is not a person-approved {capability} request")
        if request["state"] != "approved":
            if request["state"] == "expired":
                db.commit()
            raise WorkflowError(f"workflow request {request_id} is {request['state']}, not approved")
        claimed = db.execute("UPDATE workflow_requests SET state = 'claimed', updated_at = ? WHERE id = ? AND state = 'approved'",
                             (time.time(), request_id))
        if claimed.rowcount != 1:
            raise WorkflowError(f"workflow request {request_id} was already claimed")
        _event(db, request_id, actor, "state_changed", "approved", "claimed", {"capability": capability})
        request["state"] = "claimed"
    return request


def mark_stale(request_id: int, actor: str, reason: str) -> None:
    with opstore.connect() as db:
        row = db.execute("SELECT state FROM workflow_requests WHERE id = ?", (request_id,)).fetchone()
        if row and row["state"] == "approved":
            now = time.time()
            db.execute("UPDATE workflow_requests SET state = 'stale', updated_at = ? WHERE id = ?", (now, request_id))
            _event(db, request_id, actor, "state_changed", "approved", "stale", {"reason": reason})


def mark_executed(request_id: int, actor: str, verified: bool = False) -> dict:
    """Finalize a claimed request after a driver action has completed."""
    next_state = "verified" if verified else "executed"
    with opstore.connect() as db:
        row = db.execute("SELECT state FROM workflow_requests WHERE id = ?", (request_id,)).fetchone()
        if row is None:
            raise WorkflowNotFound(f"workflow request {request_id} not found")
        if row["state"] == next_state:
            return get(request_id)
        if row["state"] != "claimed":
            raise WorkflowError(f"workflow request {request_id} is {row['state']}")
        now = time.time()
        changed = db.execute("UPDATE workflow_requests SET state = ?, updated_at = ? WHERE id = ? AND state = 'claimed'", (next_state, now, request_id))
        if changed.rowcount != 1:
            raise WorkflowError(f"workflow request {request_id} was finalized concurrently")
        _event(db, request_id, actor, "state_changed", "claimed", next_state)
    return get(request_id)


def mark_execution_outcome(request_id: int, actor: str, state: str) -> dict:
    if state not in {"failed", "execution_uncertain"}:
        raise WorkflowError(f"invalid execution outcome {state!r}")
    with opstore.connect() as db:
        row = db.execute("SELECT state FROM workflow_requests WHERE id = ?", (request_id,)).fetchone()
        if row is None:
            raise WorkflowNotFound(f"workflow request {request_id} not found")
        if row["state"] == state:
            return get(request_id)
        if row["state"] != "claimed":
            raise WorkflowError(f"workflow request {request_id} is {row['state']}")
        now = time.time()
        changed = db.execute("UPDATE workflow_requests SET state = ?, updated_at = ? WHERE id = ? AND state = 'claimed'", (state, now, request_id))
        if changed.rowcount != 1:
            raise WorkflowError(f"workflow request {request_id} was finalized concurrently")
        _event(db, request_id, actor, "execution_outcome", "claimed", state)
    return get(request_id)
