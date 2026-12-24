"""Hosts, agent records, templates, cron jobs, inventory and the audit trail."""

import datetime
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse, RedirectResponse
from pydantic import BaseModel, ValidationError
from .. import audit, availability, cron_store, inventory, links, members, mesh, onboarding, scheduler, store, templates
from ..schemas import Agent, CronJob, Host
from .support import (_board_author, _confirm_gate, _member, _require_human_session, logger)

router = APIRouter()


class TemplateApplyRequest(BaseModel):
    agent_ids: list[str]
    confirm: bool = False


class EnrollRequest(BaseModel):
    docker: str | None = None  # the agent's container; the command then runs on its host as root
    docker_user: str = "hermes"
    schedule: bool = True
    confirm: bool = False


class TemplateBody(BaseModel):
    content: dict
    confirm: bool = False


def _used_by(name: str, agents: list[Agent]) -> list[str]:
    return sorted(a.id for a in agents if name in a.templates)


@router.get("/api/hosts")
def list_hosts() -> list[Host]:
    return store.list_hosts()


@router.get("/api/hosts/{id_}")
def get_host(id_: str) -> Host:
    return store.get_host(id_)


@router.put("/api/hosts/{id_}")
def put_host(id_: str, host: Host) -> Host:
    if host.id != id_:
        raise HTTPException(400, "body id must match URL id")
    return store.upsert_host(host)


@router.delete("/api/hosts/{id_}")
def delete_host(id_: str) -> dict:
    store.delete_host(id_)
    return {"ok": True}


@router.get("/api/agents")
def list_agents(request: Request) -> list[dict]:
    # chat_open is what the agent's host last reported (display-only, like
    # effective_desired): the settings that open its chat to anyone, [] for
    # none, null when its sync never reported. Open withholds the board.
    exposure = mesh.open_chats()
    if member := _member(request):
        return [members.agent_view(a, exposure.get(a.id)) for a in store.list_agents() if members.owns(member, a)]
    return [a.model_dump() | {"chat_open": exposure.get(a.id)} for a in store.list_agents()]


@router.get("/api/availability")
def get_availability(request: Request) -> dict[str, dict]:
    """Every agent's availability over A2A (backend/availability.py), in one
    call: the Agents tab polls this instead of one SSH call per agent."""
    if member := _member(request):
        mine = [a for a in store.list_agents() if members.owns(member, a)]
        return {k: members.availability_view(v) for k, v in availability.check_all(mine).items()}
    return availability.check_all(store.list_agents())


@router.get("/api/agents/registry")
def agent_registry() -> list[dict]:
    """Who can be called, and as what. Endpoints and key-env names stay off
    this list — a caller names an agent, it does not learn how to reach it.
    """
    return [
        {
            "id": agent.id,
            "callable": agent.reach is not None,
            "capabilities": list(agent.reach.capabilities) if agent.reach else [],
            # Who may call it: a list of agent ids, or null for anyone on its network.
            "callers": agent.reach.callers if agent.reach else None,
            "tags": agent.tags,
        }
        for agent in store.list_agents()
    ]


@router.get("/api/inventory")
def get_inventory() -> list[dict]:
    """Every agent with what its host last reported, how old that is, and why it needs attention."""
    return inventory.view(store.list_agents())


@router.get("/api/agents/{id_}")
def get_agent(id_: str, request: Request) -> dict:
    # Raw record (own overrides only) plus the template-merged view. PUT
    # sends back the raw `desired`; `effective_desired` is display-only.
    agent = store.get_agent(id_)
    if _member(request):  # the middleware already checked it is theirs
        return members.agent_view(agent, mesh.open_chats().get(id_))
    return agent.model_dump() | {"effective_desired": templates.resolve(agent),
                                 "chat_open": mesh.open_chats().get(id_)}


def _access_fields(agent: Agent | None) -> tuple:
    """What on an agent record decides who may reach what: its tags (policy
    groups), who may call it, its board access, and who owns it and may read
    its logs (a member gets the agent through `owner`, backend/members.py)."""
    reach = agent.reach if agent else None
    return (sorted(agent.tags) if agent else [], sorted(reach.callers) if reach and reach.callers is not None else None,
            bool(reach and reach.board), agent.owner if agent else None, bool(agent and agent.member_logs),
            bool(reach and reach.chat), sorted(reach.chat_ids) if reach else [], bool(reach and reach.chat_local),
            bool(reach and reach.chat_approvals), reach.via if reach else None)


class ChatSettings(BaseModel):
    chat: bool
    chat_local: bool = False
    chat_ids: list[str] = []
    chat_approvals: bool | None = None  # None: as it is (an app that does not know it)
    confirm: bool = False


@router.put("/api/agents/{id_}/chat")
def set_chat(id_: str, body: ChatSettings, request: Request) -> dict:
    """Only the chat settings of one agent, so that the app need not send back a whole record (and
    drop what it does not know). Same gate as editing them in the agent form."""
    _require_human_session(request, "set_agent_access")
    agent = store.get_agent(id_)
    if agent.reach is None:
        raise HTTPException(400, f"{id_} is not in the mesh: it has nothing to chat through")
    reach = agent.reach.model_dump() | body.model_dump(exclude={"confirm"}, exclude_none=True)
    try:
        changed = Agent.model_validate(agent.model_dump() | {"reach": reach})
    except ValidationError as exc:
        raise HTTPException(422, "; ".join(e["msg"] for e in exc.errors()))
    gate = _confirm_gate("set_agent_access", body.confirm,
                         f"turn chat {'on' if body.chat else 'off'} for {id_}", target=id_)
    if gate:
        return gate
    store.upsert_agent(changed)
    return {"chat": changed.reach.chat, "chat_local": changed.reach.chat_local, "chat_ids": changed.reach.chat_ids,
            "chat_approvals": changed.reach.chat_approvals}


@router.put("/api/agents/{id_}")
def put_agent(id_: str, agent: Agent, request: Request) -> Agent:
    if agent.id != id_:
        raise HTTPException(400, "body id must match URL id")
    try:
        existing = store.get_agent(id_)
    except store.NotFound:
        existing = None
    # Tags, `callers`, and `board` change who may talk to whom, which is what
    # the human-only policy editor guards. Letting the LLM-facing MCP token
    # change them would be a way around it.
    if _access_fields(existing) != _access_fields(agent):
        _require_human_session(request, "set_agent_access")
    # A client's binding (whom it acts for, how far, on or off) is changed only through /api/clients, where
    # who may change it is checked: here any operator could point it at themselves.
    if (existing.client if existing else None) != agent.client:
        raise HTTPException(400, "a client agent is made and changed through /api/clients, not by editing the agent")
    return store.upsert_agent(agent)


@router.post("/api/agents/{id_}/enroll")
def enroll_agent(id_: str, body: EnrollRequest, request: Request) -> dict:
    """A single-use code (15 minutes) and the command that fetches this agent's
    install script with it, to run on the agent's host. Human session only: the
    script holds the agent's pull token."""
    _require_human_session(request, "enroll_agent")
    store.get_agent(id_)  # 404 first
    where = f" (Docker container {body.docker!r})" if body.docker else ""
    if (gate := _confirm_gate("enroll_agent", body.confirm, f"create a one-time enrollment command for {id_!r}{where}", target=id_)) is not None:
        return gate
    made = onboarding.create(id_, body.docker, body.docker_user, _board_author(request))  # ValueError -> 400
    logger.warning("enrollment code created for %s by %s", id_, _board_author(request))
    return {"agent": id_, "expires_at": made["expires_at"],
            "command": onboarding.command(made["code"], bool(body.docker), body.schedule)}


@router.get("/api/agents/{id_}/onboarding")
def agent_onboarding(id_: str) -> dict:
    """The checklist for bringing this agent into the mesh (backend/onboarding.py)."""
    return onboarding.status(id_)


@router.get("/enroll/{code}", response_class=PlainTextResponse)
def enroll_script(code: str) -> str:
    """The install script for a valid enrollment code, once. Outside /api/ on
    purpose: the host running the command has no session; the code is the
    credential. Every refusal looks the same."""
    redeemed = onboarding.redeem(code)
    if redeemed is None:
        raise HTTPException(404, "this enrollment code is not valid")
    logger.warning("enrollment code used: install script for %s fetched", redeemed[0])
    return redeemed[1]


@router.delete("/api/agents/{id_}")
def delete_agent(id_: str) -> dict:
    store.delete_agent(id_)
    return {"ok": True}


@router.get("/api/audit")
def audit_log(limit: int = 100, target: str | None = None, actor: str | None = None) -> list[dict]:
    """What Beacon did on hosts and who asked, newest first (backend/audit.py).
    Not on a member's route list, so only operators and the MCP token read it."""
    return audit.recent(limit, target=target, actor=actor)


@router.get("/api/templates")
def list_templates() -> list[dict]:
    agents = store.list_agents()
    return [{"name": name, "used_by": _used_by(name, agents)} for name in templates.list_templates()]


@router.get("/api/templates/{name}")
def get_template(name: str) -> dict:
    content = templates.load_template(name)  # NotFound -> 404, bad name/keys -> 400
    return {"name": name, "content": content, "used_by": _used_by(name, store.list_agents())}


@router.put("/api/templates/{name}")
def put_template(name: str, body: TemplateBody) -> dict:
    templates.validate(name, body.content)  # before gating or writing anything
    if (gate := _confirm_gate("set_template", body.confirm, f"save template {name!r}", target=name)) is not None:
        return gate
    templates.save_template(name, body.content)
    return {"ok": True, "name": name, "content": body.content, "used_by": _used_by(name, store.list_agents())}


@router.delete("/api/templates/{name}")
def delete_template(name: str, confirm: bool = False) -> dict:
    templates.load_template(name)  # 404 if missing
    users = _used_by(name, store.list_agents())
    if users:
        raise HTTPException(409, f"template {name!r} is still used by: {', '.join(users)}")
    if (gate := _confirm_gate("set_template", confirm, f"delete template {name!r}", target=name)) is not None:
        return gate
    templates.delete_template(name)
    return {"ok": True}


@router.post("/api/templates/{name}/apply")
def apply_template(name: str, body: TemplateApplyRequest) -> dict:
    templates.load_template(name)  # validate before gating/writing anything
    desc = f"add template {name!r} to {len(body.agent_ids)} agent(s): {', '.join(body.agent_ids) or '(none)'}"
    if (gate := _confirm_gate("apply_template", body.confirm, desc)) is not None:
        return gate
    agents = [store.get_agent(aid) for aid in body.agent_ids]  # any bad id 404s before a write
    for agent in agents:
        if name not in agent.templates:
            agent.templates.append(name)
            store.upsert_agent(agent)
    return {"ok": True, "template": name, "agents": [a.id for a in agents]}


@router.get("/api/cron-jobs")
def list_cron_jobs() -> list[CronJob]:
    return cron_store.list_cron_jobs()


@router.get("/api/cron-jobs/{id_}")
def get_cron_job(id_: str) -> CronJob:
    return cron_store.get_cron_job(id_)


@router.post("/api/cron-jobs/{id_}/run")
def run_cron_job(id_: str, confirm: bool = False) -> dict:
    """Manually execute a single cron job now, regardless of schedule.

    This is the GUI's "Run now" button. It bypasses the schedule but keeps
    the same driver dispatch and last-run persistence as the scheduler.

    A person asking for it now goes through the confirm gate like any other
    action; only the schedule runs a stored job without it. The gate is not
    called once confirmed: run_job writes the audit rows, one per agent.
    """
    job = cron_store.get_cron_job(id_)
    action = job.command.get("action")
    if not confirm and (plan := _confirm_gate(
            action, False, f"run cron job {job.id!r} now: {action} {', '.join(job.target_agent_ids)}")):
        return plan
    return scheduler.run_job(job, datetime.datetime.now(tz=datetime.timezone.utc))


@router.post("/api/cron-jobs/{id_}/dry-run")
def dry_run_cron_job(id_: str) -> dict:
    """Report whether this cron job is due right now without executing it."""
    job = cron_store.get_cron_job(id_)
    return scheduler.preview(job, datetime.datetime.now(tz=datetime.timezone.utc))


@router.put("/api/cron-jobs/{id_}")
def put_cron_job(id_: str, job: CronJob) -> CronJob:
    if job.id != id_:
        raise HTTPException(400, "body id must match URL id")
    # Ensure every target agent exists before persisting the job.
    for aid in job.target_agent_ids:
        store.get_agent(aid)
    return cron_store.upsert_cron_job(job)


@router.delete("/api/cron-jobs/{id_}")
def delete_cron_job(id_: str) -> dict:
    cron_store.delete_cron_job(id_)
    return {"ok": True}


# Board tools over MCP for agents and operators (backend/board_mcp.py), before
# the frontend's catch-all.
@router.get("/go/{path:path}")
def follow_link(path: str) -> RedirectResponse:
    """A link from outside into the page (backend/links.py)."""
    target = links.fragment(f"/go/{path}")
    if target is None:
        raise HTTPException(404, "not one of Beacon's links")
    return RedirectResponse(f"/#{target}")
