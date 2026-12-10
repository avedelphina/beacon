"""Yolo mode: for some hours, an owner's yes given in advance to what one agent asks them.

An owner with a long job full of gates switches it on for one agent. While it lasts Beacon answers
for them:

- the commands that agent's Hermes holds, "once" each (backend/hermes_approvals.py);
- its approval and review requests up to CL4 that the owner could answer themselves;
- the everyday actions on that agent at CL2 and CL3 (CONFIRM_CAPABILITIES): they run without
  `confirm=true`, which otherwise makes the agent ask again (app._confirm_gate).

It is that person's authority and no more. It never answers CL5, what an agent or another person was
asked, what was sent to a person on purpose, a decision or a question (those need a choice), or a
request Beacon itself carries out. Hermes's outright blocks and deny rules come before any of this:
they never ask. Each answer says it was yolo mode, so nobody takes it for a plan that was read.

What it cannot know is who, in a conversation, set a held command off. While it is on, anyone the
agent takes instructions from can get one run; the page says so where it is switched on.
"""

import logging
import time
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from . import audit, auth, members, opstore, store
from .clearances import clearance_for

HOURS = (1, 4, 24)
CEILING = 4
VIA = "yolo"
logger = logging.getLogger("beacon")


class YoloError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


def until(db, agent) -> float | None:
    """When it ends for this agent, or None. A later owner of the agent has not said yes."""
    if not agent.owner:
        return None
    row = db.execute("SELECT until FROM yolo WHERE agent = ? AND owner = ? AND until > ?",
                     (agent.id, agent.owner.casefold(), time.time())).fetchone()
    return row["until"] if row else None


def switch(email: str, agent_id: str, hours: int) -> float | None:
    """On for `hours`: the agent's owner only. 0 stops it at once: the owner or any operator."""
    email = email.casefold()
    try:
        agent = store.get_agent(agent_id)
    except (store.NotFound, store.InvalidId):
        raise YoloError(404, "no such agent")
    owns = bool(agent.owner) and agent.owner.casefold() == email
    if not owns and not (hours == 0 and auth.role_for_email(email) == "operator"):
        raise YoloError(403, "only the agent's owner switches yolo mode on: it answers with their authority")
    if hours and hours not in HOURS:
        raise YoloError(400, f"yolo mode lasts {', '.join(map(str, HOURS))} hours, or 0 to stop it")
    with opstore.connect() as db:
        db.execute("DELETE FROM yolo WHERE agent = ?", (agent.id,))
        if hours:
            db.execute("INSERT INTO yolo (agent, owner, until) VALUES (?, ?, ?)",
                       (agent.id, email, time.time() + hours * 3600))
        return until(db, agent)


def active(visible: set[str] | None = None) -> dict[str, float]:
    """{agent: until} for those it is on for, limited to `visible` when given."""
    with opstore.connect() as db:
        found = {a.id: until(db, a) for a in store.list_agents() if visible is None or a.id in visible}
    return {agent: ends for agent, ends in found.items() if ends}


def answer(request: dict) -> dict | None:
    """Approve a new or revised workflow request if yolo mode covers it. None: it waits as usual."""
    from . import onboarding, workflow  # they import much of Beacon, and workflow imports this
    if (request["state"] != "pending" or request["kind"] not in ("approval", "review")
            or request["clearance"] > CEILING or request["require_human"]
            or request["capability"] == onboarding.CAPABILITY):  # approving that hands out a token
        return None
    try:
        agent = store.get_agent(request["requester"])
    except (store.NotFound, store.InvalidId):
        return None
    with opstore.connect() as db:
        ends = until(db, agent)
    if not ends:
        return None
    owner = agent.owner.casefold()
    asked = request["eligible_responder"].casefold()
    # Addressed to this owner, or to any person when the owner is an operator who could take it.
    if not (asked == owner or (asked == "human" and auth.role_for_email(owner) == "operator")):
        return None
    when = datetime.fromtimestamp(ends, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    try:
        answered = workflow.respond(
            request["id"], actor=owner, human=True, action="approved",
            response={"note": f"Approved by yolo mode, which {owner} switched on until {when}. Nobody read this plan."},
            plan_revision=request["plan_revision"], plan_hash=request["plan_hash"], yolo=True)
    except (workflow.WorkflowError, PermissionError):
        logger.warning("yolo mode could not approve workflow request %s; it waits", request["id"], exc_info=True)
        return None
    record(agent, "answer_workflow_by_yolo", f"approved workflow request !{request['id']} (CL{request['clearance']})")
    return answered


def record(agent, capability: str, detail: str) -> None:
    clearance, _ = clearance_for(capability)
    audit.record(agent.owner.casefold(), VIA, capability, clearance.name, agent.id, detail)


# The confirm gate's yes in advance. An allowlist, so a new capability is not covered by accident. Left out on
# purpose: secrets and vault, tokens and clients, decommission and anything CL4+ (a human session is required
# for those whatever yolo says), templates (no single agent to say yes for), and workflow approvals (their own
# path, above). push_config still needs its approved workflow request; yolo only skips the bare confirm.
CONFIRM_CAPABILITIES = frozenset({"restart", "apply_fix", "restart_agent", "deploy", "update_plugin", "push_config"})
CONFIRM_CEILING = 3  # CL2 and CL3


def covers_confirm(capability: str, target: str | None, clearance: int) -> bool:
    """True when the owner of `target` has yolo mode on and this action is one it covers: it runs without confirm=true."""
    if capability not in CONFIRM_CAPABILITIES or clearance > CONFIRM_CEILING or not target:
        return False
    try:
        agent = store.get_agent(target)
    except (store.NotFound, store.InvalidId):
        return False
    with opstore.connect() as db:
        return until(db, agent) is not None


def record_confirm(target: str, capability: str, clearance_name: str, description: str) -> None:
    """Audit an action yolo mode confirmed. Owner is the actor; the detail names who actually asked, since an
    AI client's token (MCP) or the operator's session carries no yes of its own."""
    agent = store.get_agent(target)
    detail = f"{description} (asked for by {store.ACTOR.get()} via {audit.VIA.get()})"
    audit.record(agent.owner.casefold(), VIA, capability, clearance_name, agent.id, detail)


# --- routes -------------------------------------------------------------------

router = APIRouter()


class Switch(BaseModel):
    hours: int


@router.get("/api/yolo")
def list_yolo(request: Request) -> dict:
    member = getattr(request.state, "member", None)
    return active(None if member is None else members.owned_ids(member))


@router.put("/api/agents/{agent_id}/yolo")
def put_yolo(agent_id: str, body: Switch, request: Request) -> dict:
    from . import chat
    # A person: never the MCP token or an AI client. (`unlock`: no chat grant is needed for this.)
    email = chat._answer(lambda: chat._person(request, unlock=True))
    # It approves up to CL4 in advance: from a phone that takes Face ID, as one such answer does.
    if body.hours and getattr(request.state, "app_device", None) and not getattr(request.state, "app_verified", False):
        raise HTTPException(403, "confirm with Face ID or Touch ID in the app")
    try:
        ends = switch(email, agent_id, body.hours)
    except YoloError as exc:
        raise HTTPException(exc.status, exc.detail)
    clearance, _ = clearance_for("set_yolo")
    audit.record(store.ACTOR.get(), audit.VIA.get(), "set_yolo", clearance.name, agent_id,
                 f"yolo mode on for {body.hours} h" if body.hours else "yolo mode off")
    return {"until": ends}
