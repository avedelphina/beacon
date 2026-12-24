import asyncio
import base64
import contextlib
import datetime
import hashlib
import hmac
import logging
import os
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import AliasChoices, BaseModel, Field, field_validator, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.sessions import SessionMiddleware

from . import app_devices, asks, audit, auth, availability, board, bus, chat, clients, cron_store, fleet, gitea_intake, hermes_approvals, intake, inventory, links, mailbox, members, mesh, notify, onboarding, opstore, policy, profiles, projects, push, scheduler, secret_pipe, store, templates, terminal, vault, workflow, workhours, yolo
from .board_mcp import board_app
from .drivers import NoSSH, for_agent
from .schemas import Agent, AgentClient, CronJob, Host, SecretError
from .clearances import CLEARANCE_LABELS, CAPABILITY_CLEARANCES, requires_confirm, clearance_for


class FixRequest(BaseModel):
    fix: str
    confirm: bool = False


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


class DecommissionRequest(BaseModel):
    purge: bool = False
    remove_user: bool = False
    confirm: bool = False


class CallAgentRequest(BaseModel):
    message: str
    context_id: str | None = None
    # Go through the Beacon mailbox: an offline agent gets voicemail, and an
    # answer slower than mailbox.HANDOFF_SECONDS comes back later instead of
    # being lost. Either way the call returns a task id (mbx-N); the answer
    # turns up in GET /api/mailbox/tasks/{task_id} and GET /api/mailbox.
    queue_if_offline: bool = False

    @field_validator("message")
    @classmethod
    def _message_present(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("message must not be empty")
        return v

logger = logging.getLogger("beacon")



@contextlib.asynccontextmanager
async def lifespan(_app):
    workhours.window()  # a mistyped BEACON_WORK_HOURS stops the start, not the first request
    fleet.bootstrap()  # a store with no fleet yet takes the YAML one, once
    try:
        problems = policy.problems(policy.load(), store.list_agents())
    except Exception as exc:  # an invalid policy must not stop Beacon from starting
        problems = [f"the access policy is invalid: {exc}"]
    for problem in problems:
        logger.warning("access policy: %s", problem)
    availability.beat("app")
    heartbeat = asyncio.create_task(_heartbeat())
    try:
        async with board_app.lifespan():
            yield
    finally:
        heartbeat.cancel()


async def _heartbeat() -> None:
    """The app's only timer: it records that Beacon was listening, so that an outage of
    Beacon is not read as every agent going quiet (backend/availability.py)."""
    while True:
        await asyncio.sleep(availability.BEAT_SECONDS)
        try:
            await asyncio.to_thread(availability.beat, "app")
        except Exception:  # a busy database must not end the heartbeat
            logger.exception("heartbeat failed")


VERSION = "0.71.0"


async def _record_actor(request: Request) -> None:
    """Who changes the fleet in this request, for its history. Async so that it
    runs in the request's own context, which the route function then inherits."""
    user = auth.current_user(request)
    store.ACTOR.set((user or {}).get("email") or mesh.BEACON_PEER)
    audit.VIA.set(
        "mcp" if getattr(request.state, "auth_via_mcp", False)
        else "agent" if getattr(request.state, "workflow_agent", None)
        else "app" if getattr(request.state, "app_device", None)
        else "session" if user else "open")


async def _check_app_signature(request: Request) -> None:
    """A device logged in through the app signs a request that needs a person at CL4/CL5, after Face ID
    (backend/app_devices.py). Checked here, where the body can be read, for any request that carries a
    signature; the gates (_require_human_session, _respond_workflow) then ask for `app_verified`.
    A signature that does not check out is refused outright rather than ignored: the app meant it."""
    device = getattr(request.state, "app_device", None)
    signature = request.headers.get("x-beacon-signature")
    if device is None or signature is None:
        return
    path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    problem = app_devices.verify_request(device, request.method, path, request.headers.get("x-beacon-signed-at", ""),
                                         await request.body(), signature)
    if problem:
        raise HTTPException(403, problem)
    request.state.app_verified = True


def _app_unverified(request: Request) -> bool:
    """An app device's request without its Face ID signature: a person up to CL3, not at CL4/CL5."""
    return bool(getattr(request.state, "app_device", None)) and not getattr(request.state, "app_verified", False)


app = FastAPI(title="Beacon", version=VERSION, lifespan=lifespan, dependencies=[Depends(_record_actor), Depends(_check_app_signature)])


def _confirm_gate(capability: str, confirm: bool, description: str, target: str | None = None,
                  **clearance_params) -> dict | None:
    """Returns a "would run" dict if `capability` needs confirmation and
    didn't get it; None if the caller should proceed. This is the same
    plan-before-apply convention mcp/server.py has always applied to its own
    callers — enforced here too, on the resource itself, so a direct API
    call gets the same protection an MCP client always had rather than
    executing immediately.

    Yolo mode (backend/yolo.py) is the one way past it without confirm=true: the
    agent's owner said yes in advance to these everyday actions for some hours.
    Without it an agent in a long job is asked again at every step.
    """
    clearance, rationale = clearance_for(capability, **clearance_params)
    if not requires_confirm(clearance):
        return None
    if confirm:
        # Past the gate: the action may run. This is the one place every CL2+
        # action goes through, so it is where who/what/when is written down.
        audit.record(store.ACTOR.get(), audit.VIA.get(), capability, clearance.name, target, description)
        return None
    if yolo.covers_confirm(capability, target, int(clearance)):
        yolo.record_confirm(target, capability, clearance.name, description)
        return None
    return {
        "would_run": True,
        "clearance": clearance.name,
        "clearance_label": CLEARANCE_LABELS[clearance],
        "detail": f"Would {description} (clearance {clearance.name} — {rationale}). Call again with confirm=true to actually run it.",
    }


def _require_human_session(request: Request, capability: str, **clearance_params) -> None:
    """CL4/CL5 actions must not be authorized by MCP's service token.

    The token is held by an LLM-facing MCP server, so `confirm=true` from that
    caller is not a human approval. Browser sessions remain the operator path
    until a real, out-of-band approval mechanism exists.
    """
    clearance, _ = clearance_for(capability, **clearance_params)
    if clearance >= 4 and getattr(request.state, "auth_via_mcp", False):
        raise HTTPException(403, f"{clearance.name} action requires a human browser session or the app; MCP callers cannot execute it")
    if clearance >= 4 and _app_unverified(request):
        raise HTTPException(403, f"{clearance.name} action needs Face ID or Touch ID: confirm it in the app")

app.include_router(auth.router)
app.include_router(app_devices.router)
app.include_router(chat.router)
app.include_router(profiles.router)
app.include_router(hermes_approvals.router)
app.include_router(yolo.router)
class _GetGZip(GZipMiddleware):
    """Compresses what is fetched: the long lists a phone reads again and again. GET only, because the
    streamed operations (deploy, update, restart, decommission) are POSTs, and the compressor in the
    Starlette that Beacon ships holds their lines back until much has gathered."""

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] == "GET":
            await super().__call__(scope, receive, send)
        else:
            await self.app(scope, receive, send)


app.add_middleware(_GetGZip, minimum_size=1000, compresslevel=5)  # added first: innermost, so it sees whole answers
app.add_middleware(auth.CSRFMiddleware)
app.add_middleware(auth.AuthMiddleware)
# Outermost — added last, so it runs first, request.session exists by
# the time AuthMiddleware reads it, and CSRF runs after auth state is set.
app.add_middleware(SessionMiddleware, secret_key=auth.SESSION_SECRET, max_age=8 * 60 * 60, https_only=auth.SESSION_HTTPS_ONLY)


@app.middleware("http")
async def _csp(request, call_next):
    # Defense in depth alongside frontend/app.js's own escaping (esc()) —
    # the frontend renders data that ultimately comes from remote agent
    # hosts (plugin manifests, config.yaml values), so a second layer here
    # limits what an XSS payload that slips through can actually do.
    response = await call_next(request)
    # No outside host: the page's fonts are Beacon's own files, so loading it tells no third party who is looking.
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; "
        "style-src 'self' 'unsafe-inline'; "
        "font-src 'self'"
    )
    # The page is static files with an ETag but no lifetime, so a browser may
    # reuse an old app.js for a while next to a new index.html (a form with a
    # field the old script does not send). no-cache: ask every time, and get a
    # cheap 304 when nothing changed. API answers are never reused either.
    if request.method == "GET" and not request.url.path.startswith(("/a2a/", "/mesh/", "/board/", "/enroll/")):
        response.headers.setdefault("Cache-Control", "no-cache")
    return response


@app.get("/api/app/badge")
def app_badge(request: Request) -> dict:
    """How many things wait on the person asking: numbers only, so no Face ID is needed to ask."""
    email = (auth.current_user(request) or {}).get("email")
    if not email or getattr(request.state, "auth_via_mcp", False):
        return {"requests": 0, "chats": 0}
    return notify.waiting_for(email)


@app.get("/healthz/tick")
def tick_health() -> JSONResponse:
    """For an outside monitor, without a session: 200 while the scheduler tick runs and
    completes its work, 503 otherwise. Says nothing about the fleet."""
    alive = availability.tick_alive()
    return JSONResponse({"ok": alive}, status_code=200 if alive else 503)


@app.get("/api/version")
def get_version() -> dict:
    """`api` changes only when a change breaks the app (backend/app_devices.py), which checks it."""
    return {"version": VERSION, "api": app_devices.API}


@app.get("/api/clearances")
def list_clearances() -> dict:
    """The clearance registry: every gated capability, its clearance, and the
    rationale for that assignment. See backend/clearances.py."""
    return {
        cap: {"clearance": clearance.name, "clearance_label": CLEARANCE_LABELS[clearance], "rationale": rationale}
        for cap, (clearance, rationale) in CAPABILITY_CLEARANCES.items()
    }


def _error_handler(status_code: int):
    def handler(_request, exc: Exception) -> JSONResponse:
        return JSONResponse(status_code=status_code, content={"detail": str(exc)})
    return handler


# store.NotFound/InvalidId also cover cron_store and templates, which reuse
# them. RuntimeError is a driver's own "couldn't talk to the host" signal
# (e.g. list_plugins on an unreachable agent) — mapped to a real detail
# message instead of falling through to a bare, undetailed 500.
for _exc, _status in ((store.NotFound, 404), (store.InvalidId, 400), (ValueError, 400), (RuntimeError, 502), (bus.Unreachable, 502)):
    app.add_exception_handler(_exc, _error_handler(_status))
app.add_exception_handler(workflow.UnauthorizedResponder, _error_handler(403))
app.add_exception_handler(workflow.UnauthorizedWorkflowAccess, _error_handler(403))
app.add_exception_handler(workflow.HumanApprovalRequired, _error_handler(403))
app.add_exception_handler(workflow.StalePlan, _error_handler(409))
app.add_exception_handler(NoSSH, _error_handler(409))
app.add_exception_handler(projects.NotAllowed, _error_handler(403))
app.add_exception_handler(SecretError, _error_handler(409))
app.add_exception_handler(store.HostInUse, _error_handler(409))
app.add_exception_handler(store.DoorInUse, _error_handler(409))


def _started(lines: Iterator[str]) -> Iterator[str]:
    """Pull the first chunk synchronously while preserving close propagation."""
    try:
        first = next(lines)
    except StopIteration:
        close = getattr(lines, "close", None)
        if close is not None:
            close()
        return iter(())

    def started():
        try:
            yield first
            yield from lines
        finally:
            close = getattr(lines, "close", None)
            if close is not None:
                close()

    return started()


def _split_exit_marker(lines: Iterator[str]) -> tuple[Iterator[str], Callable[[], str | None]]:
    """ssh.stream_script always ends its stream with a `__BEACON_EXIT__<code>`
    line — internal bookkeeping, not output for a human. Returns the stream
    with that line removed, plus a getter for the code it carried (None
    until the returned iterator has been fully consumed).
    """
    code = None

    def filtered() -> Iterator[str]:
        nonlocal code
        try:
            for line in lines:
                if line.startswith("__BEACON_EXIT__"):
                    code = line.removeprefix("__BEACON_EXIT__")
                else:
                    yield line
        finally:
            close = getattr(lines, "close", None)
            if close is not None:
                close()

    return filtered(), lambda: code


def _outcome_line(code: str | None) -> str:
    """How an operation ended, in words, for the end of the streamed output. The
    HTTP status is 200 whatever the remote command did (the response starts
    before it ends), so without this the operator had to read the log to tell."""
    if code == "0":
        return "[beacon] ✓ succeeded (exit 0)"
    if code is None or code == "none":
        return "[beacon] ✗ did not finish: no exit status (connection lost, or it ran past its time limit)"
    return f"[beacon] ✗ failed (exit {code})"


def _stream(lines: Iterator[str]) -> StreamingResponse:
    filtered, exit_code = _split_exit_marker(_started(lines))
    action = audit.CURRENT.get()  # the audit row this request wrote at the gate

    def body_stream():
        ended = False
        try:
            yield from (line + "\n" for line in filtered)
            code = exit_code()
            audit.finish(action, audit.outcome_for(code))
            ended = True
            yield _outcome_line(code) + "\n"
        finally:
            if not ended:
                audit.finish(action, "interrupted")  # the client went away, or the stream broke
            close = getattr(filtered, "close", None)
            if close is not None:
                close()

    return StreamingResponse(body_stream(), media_type="text/plain")


def _workflow_stream(lines: Iterator[str], request_id: int, actor: str) -> StreamingResponse:
    """Record the outcome only after the driver stream ends.

    A nonzero exit is a failed operation; an interrupted or marker-less stream
    is execution-uncertain because the remote side may have applied part of it.
    Both outcomes consume the approval and require a fresh review.
    """
    try:
        started = _started(lines)
    except Exception:
        close = getattr(lines, "close", None)
        if close is not None:
            close()
        # Pull the first driver result before starting the HTTP response so a
        # connection/setup failure still gets a normal error status.
        workflow.mark_execution_outcome(request_id, actor, "execution_uncertain")
        raise

    action = audit.CURRENT.get()

    def body_stream():
        filtered = None
        try:
            filtered, exit_code = _split_exit_marker(started)
            for line in filtered:
                yield line + "\n"
            code = exit_code()
            audit.finish(action, audit.outcome_for(code))
            yield _outcome_line(code) + "\n"
            if code == "0":
                workflow.mark_executed(request_id, actor)
            else:
                workflow.mark_execution_outcome(request_id, actor, "failed" if code is not None else "execution_uncertain")
        except GeneratorExit:
            audit.finish(action, "interrupted")
            workflow.mark_execution_outcome(request_id, actor, "execution_uncertain")
            raise
        except Exception as exc:
            audit.finish(action, "interrupted")
            workflow.mark_execution_outcome(request_id, actor, "execution_uncertain")
            yield f"[beacon] execution uncertain: {exc}\n"
        finally:
            close = getattr(filtered, "close", None)
            if close is not None:
                close()
            close = getattr(started, "close", None)
            if close is not None:
                close()

    return StreamingResponse(body_stream(), media_type="text/plain")


def _used_by(name: str, agents: list[Agent]) -> list[str]:
    return sorted(a.id for a in agents if name in a.templates)


@app.get("/api/hosts")
def list_hosts() -> list[Host]:
    return store.list_hosts()


@app.get("/api/hosts/{id_}")
def get_host(id_: str) -> Host:
    return store.get_host(id_)


@app.put("/api/hosts/{id_}")
def put_host(id_: str, host: Host) -> Host:
    if host.id != id_:
        raise HTTPException(400, "body id must match URL id")
    return store.upsert_host(host)


@app.delete("/api/hosts/{id_}")
def delete_host(id_: str) -> dict:
    store.delete_host(id_)
    return {"ok": True}


def _member(request: Request) -> str | None:
    """The email of the member making this request, None for anyone else.
    Set by the auth middleware, which let only a member's few routes through."""
    return getattr(request.state, "member", None)


@app.get("/api/agents")
def list_agents(request: Request) -> list[dict]:
    # chat_open is what the agent's host last reported (display-only, like
    # effective_desired): the settings that open its chat to anyone, [] for
    # none, null when its sync never reported. Open withholds the board.
    exposure = mesh.open_chats()
    if member := _member(request):
        return [members.agent_view(a, exposure.get(a.id)) for a in store.list_agents() if members.owns(member, a)]
    return [a.model_dump() | {"chat_open": exposure.get(a.id)} for a in store.list_agents()]


@app.get("/api/availability")
def get_availability(request: Request) -> dict[str, dict]:
    """Every agent's availability over A2A (backend/availability.py), in one
    call: the Agents tab polls this instead of one SSH call per agent."""
    if member := _member(request):
        mine = [a for a in store.list_agents() if members.owns(member, a)]
        return {k: members.availability_view(v) for k, v in availability.check_all(mine).items()}
    return availability.check_all(store.list_agents())


class PolicyText(BaseModel):
    text: str


class PolicySave(BaseModel):
    text: str
    # The hash of the text the editor loaded. If the file changed since, the
    # save is refused rather than overwriting someone else's edit.
    base_hash: str
    confirm: bool = False


@app.get("/api/policy")
def get_policy() -> dict:
    """The access policy as it stands: the file's text (for the editor), the
    rules, what looks wrong in them, and the resulting who-may-call-whom table."""
    loaded = policy.load()
    fleet = store.list_agents()
    text = policy.read_text()
    return {
        "present": loaded is not None,
        "text": text,
        "hash": policy.text_hash(text),
        "policy": loaded.model_dump(by_alias=True) if loaded else None,
        "problems": policy.problems(loaded, fleet),
        "matrix": policy.matrix(loaded, fleet),
        "health": policy.health_table(loaded, fleet),
    }


@app.post("/api/policy/preview")
def preview_policy(body: PolicyText) -> dict:
    """What saving this text would do, without saving it. Read-only."""
    return policy.preview(body.text, store.list_agents())


@app.put("/api/policy")
def put_policy(body: PolicySave, request: Request):
    """Replace the access policy with the edited text. A human browser session
    only (CL4), asks for confirmation first, refuses invalid text and a policy
    that changed since the editor loaded it, and keeps the old version in
    the fleet history."""
    _require_human_session(request, "set_policy")
    checked = policy.preview(body.text, store.list_agents())
    if checked["errors"]:
        raise HTTPException(422, "; ".join(checked["errors"]))
    if policy.text_hash(policy.read_text()) != body.base_hash:
        raise HTTPException(409, "the access policy changed since you opened it; reload the editor and redo your edit")
    summary = (f"replace the access policy: {len(checked['added'])} call path(s) added, "
               f"{len(checked['removed'])} removed; restarts {', '.join(checked['restarts']) or 'no agents'}")
    if (gate := _confirm_gate("set_policy", body.confirm, summary)) is not None:
        return {**gate, **{k: checked[k] for k in ("added", "removed", "restarts", "problems")}}
    policy.save(body.text, _board_author(request))
    logger.warning("access policy replaced by %s: %s", _board_author(request), summary)
    return {"saved": True, **checked, "hash": policy.text_hash(body.text)}


@app.get("/api/agents/registry")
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


@app.post("/api/agents/{id_}/call")
def call_agent(id_: str, body: CallAgentRequest) -> dict:
    """One agent calls another by name. Auth is the same session or MCP
    bearer as every other /api route; the hop itself is A2A SendMessage.
    """
    if body.queue_if_offline:
        return {"agent": id_, **mailbox.send(mesh.BEACON_PEER, id_, body.message, body.context_id)}
    return {"agent": id_, **bus.call(store.get_agent(id_), body.message, body.context_id)}


class CardCreate(BaseModel):
    title: str
    body: str = ""
    project: str | None = None
    assignee: str | None = None
    next_action: str | None = None
    done_when: str | None = None
    links: list[dict] | None = None  # [{url, label}]; board._links checks each
    milestone: int | None = None


class CardUpdate(BaseModel):
    state: str | None = None
    assignee: str | None = None
    title: str | None = None
    body: str | None = None
    project: str | None = None
    next_action: str | None = None
    done_when: str | None = None
    links: list[dict] | None = None  # replaces the card's list
    note: str | None = None
    context_id: str | None = None
    blocked_reason: str | None = None  # unclear | waiting | cannot: required when the card moves to blocked
    waiting_on: str | None = None  # what a waiting card waits on, or what a cannot card lacks
    milestone: int | None = None  # a milestone of the card's project; 0 clears it
    help_wanted: bool | None = None  # ask the agents you may assign to; the first to claim takes it
    help_roles: list[str] | None = None  # with help_wanted: only agents of these classes (policy `roles`)


class CardComment(BaseModel):
    text: str
    context_id: str | None = None


class ParentSet(BaseModel):
    parent_id: int | None = None  # null frees the card
    context_id: str | None = None


class DependencyAdd(BaseModel):
    depends_on: int
    context_id: str | None = None


class ReferenceCreate(BaseModel):
    provider: str
    kind: str
    external_id: str
    url: str
    label: str
    workflow_id: int | None = None  # a workflow on this same card
    last_seen_state: str | None = None  # typed by hand: a hint, never checked by Beacon
    last_seen_at: float | None = None
    context_id: str | None = None


class ReferenceUpdate(BaseModel):
    """Only the fields sent change; an explicit null clears workflow_id and the last_seen_* hint."""
    provider: str | None = None
    kind: str | None = None
    external_id: str | None = None
    url: str | None = None
    label: str | None = None
    workflow_id: int | None = None
    last_seen_state: str | None = None
    last_seen_at: float | None = None
    context_id: str | None = None


class WorkflowCreateRequest(BaseModel):
    kind: str
    eligible_responder: str
    capability: str
    clearance: int = Field(validation_alias=AliasChoices("clearance", "tier"))  # `tier`: the name before the rename
    title: str
    summary: str
    options: list[str] = []
    target: dict = {}
    plan_revision: str
    plan_hash: str
    expires_at: float | None = None
    context_id: str | None = None  # the A2A thread the request was made under, kept in the card's history
    consulted: list[dict] = []  # peers asked first: [{agent, said, context_id?}]
    consult_skipped: str | None = None  # why none was, when asking a person
    urgent_reason: str | None = None  # why it cannot wait for working hours
    replaces: int | None = None  # an earlier request of yours on this card, which this one takes the place of


class WorkflowResponseRequest(BaseModel):
    action: str
    response: object = None
    plan_revision: str
    plan_hash: str
    context_id: str | None = None


class WorkflowEscalateRequest(BaseModel):
    reason: str
    context_id: str | None = None


class WorkflowWithdrawRequest(BaseModel):
    reason: str
    context_id: str | None = None


class WorkflowReportRequest(BaseModel):
    outcome: str  # executed | failed
    note: str
    links: list[dict] = []  # evidence: [{url, label}]
    context_id: str | None = None


class WorkflowReviseRequest(BaseModel):
    plan_revision: str
    plan_hash: str
    title: str | None = None
    summary: str | None = None
    options: list[str] | None = None
    target: dict | None = None
    expires_at: float | None = None
    context_id: str | None = None


def _workflow_human(request: Request) -> bool:
    """A person: a browser session, or a device logged in through the app. Never the MCP token or an
    agent's. An app device's CL4/CL5 answers also need its Face ID signature (_respond_workflow)."""
    return (
        not getattr(request.state, "auth_via_mcp", False)
        and not getattr(request.state, "workflow_agent", None)
        and bool(auth.current_user(request))
    )


def _workflow_actor(request: Request) -> str:
    return getattr(request.state, "workflow_agent", None) or _board_author(request)


def _workflow_view_actor(request: Request) -> str:
    if getattr(request.state, "workflow_agent", None):
        return request.state.workflow_agent
    if getattr(request.state, "auth_via_mcp", False):
        return mesh.BEACON_PEER
    user = auth.current_user(request)
    return (user or {}).get("email") or mesh.BEACON_PEER


def _workflow_response_actor(request: Request) -> str:
    if getattr(request.state, "workflow_agent", None):
        return request.state.workflow_agent
    user = auth.current_user(request)
    return (user or {}).get("email") or mesh.BEACON_PEER
def _ssh_config_binding(config_file: str | None) -> dict[str, str | None]:
    """Bind config-file contents when SSH delegates routing/auth to that file."""
    if not config_file:
        return {"config_file": None, "config_file_sha256": None}
    try:
        content = Path(config_file).expanduser().read_bytes()
    except OSError as exc:
        raise workflow.WorkflowError(f"SSH config file {config_file!r} is not readable: {exc}") from exc
    return {
        "config_file": config_file,
        "config_file_sha256": hashlib.sha256(content).hexdigest(),
    }


def _workflow_plan_for_push(agent_id: str, agent, host, driver) -> tuple[dict, dict[str, str]]:
    # Bind every value the driver receives. Agent ids alone are insufficient:
    # reassignment, credentials, profile selection, type, or driver changes
    # must invalidate an earlier review.
    target = {
        "agent_id": agent_id,
        "agent_profile": agent.profile,
        "agent_type": agent.type,
        "driver": getattr(driver, "__name__", repr(driver)),
        "host_id": host.id,
        "host_address": host.address,
        "ssh": host.ssh.model_dump() | _ssh_config_binding(host.ssh.config_file),
        "agent": agent.model_dump(),
        "host": host.model_dump(),
    }
    binding = workflow.plan_binding({"capability": "push_config", "target": target})
    return target, binding


def _validate_workflow_kind(kind: str, clearance: int) -> None:
    workflow.validate_kind_for_clearance(kind, clearance)


def _create_workflow(card_id: int, body: WorkflowCreateRequest, request: Request) -> dict:
    _validate_workflow_kind(body.kind, body.clearance)
    try:
        expected_clearance, _ = clearance_for(body.capability)
    except KeyError:
        expected_clearance = None
    if expected_clearance is not None and int(expected_clearance) != body.clearance:
        raise workflow.WorkflowError(f"capability {body.capability!r} is clearance {expected_clearance.name}, not CL{body.clearance}")
    actor = _workflow_actor(request)
    return workflow.create(
        card_id=card_id, kind=body.kind, requester=actor,
        eligible_responder=body.eligible_responder, capability=body.capability,
        clearance=body.clearance, title=body.title, summary=body.summary, options=body.options,
        target=body.target, plan_revision=body.plan_revision, plan_hash=body.plan_hash,
        expires_at=body.expires_at, context_id=body.context_id,
        consulted=body.consulted, consult_skipped=body.consult_skipped, urgent_reason=body.urgent_reason, replaces=body.replaces,
    )


def _respond_workflow(request_id: int, body: WorkflowResponseRequest, request: Request) -> dict:
    if _app_unverified(request) and workflow.get(request_id, actor=_workflow_view_actor(request), human=True)["clearance"] >= 4:
        raise HTTPException(403, f"workflow request {request_id} is CL4 or CL5: confirm the answer with Face ID or Touch ID in the app")
    return workflow.respond(
        request_id, actor=_workflow_response_actor(request), human=_workflow_human(request),
        action=body.action, response=body.response,
        plan_revision=body.plan_revision, plan_hash=body.plan_hash, context_id=body.context_id,
    )


def _board_author(request: Request) -> str:
    """Who is changing the board from the UI or REST: the logged-in person,
    else "beacon" (MCP bearer, or open mode). Agents use /board/mcp."""
    user = auth.current_user(request)
    return (user or {}).get("email") or mesh.BEACON_PEER


def _member_may_assign(request: Request, assignee: str | None, current: str | None = None) -> None:
    """A member hands work only to their own agents and to the ones the policy
    opens to every member, so a card never reaches an agent that is someone
    else's. Unassigning is theirs to do, and so is keeping the assignee a card
    already has (an operator may have given it to someone else's agent)."""
    if (member := _member(request)) and assignee and assignee != current \
            and assignee not in members.assignable_ids(member):
        raise HTTPException(403, "a member can assign cards only to their own agents "
                                 "and to the agents the policy opens to members")


class ProjectCreate(BaseModel):
    name: str
    goal: str  # an activity's purpose
    done_when: str | None = None  # a project's; an activity has none
    kind: str = "project"  # project | activity
    owner: str | None = None  # left out: the caller
    links: list[dict] | None = None
    confirm_new: bool = False  # create it although a similar one is open


class ProjectMerge(BaseModel):
    into: int  # the project that stays


class ProjectUpdate(BaseModel):
    name: str | None = None
    goal: str | None = None
    done_when: str | None = None
    owner: str | None = None  # "" hands it to the operators
    state: str | None = None  # active | paused | done | abandoned
    status: str | None = None
    links: list[dict] | None = None
    note: str | None = None
    evidence_links: list[dict] | None = None  # needed for state "done", or no_evidence_because
    no_evidence_because: str | None = None
    kind: str | None = None  # project | activity; to a project it needs done_when


class MilestoneCreate(BaseModel):
    title: str
    done_when: str
    due: str | None = None


class MilestoneUpdate(BaseModel):
    title: str | None = None
    done_when: str | None = None
    due: str | None = None  # "" clears it
    state: str | None = None  # open | done
    remove: bool = False
    evidence_links: list[dict] | None = None
    no_evidence_because: str | None = None


@app.post("/api/projects/{project_id}/milestones")
def milestone_add(project_id: int, body: MilestoneCreate, request: Request) -> dict:
    return _project_for_viewer(request, projects.add_milestone(_board_author(request), project_id, **body.model_dump()))


@app.patch("/api/projects/{project_id}/milestones/{milestone_id}")
def milestone_change(project_id: int, milestone_id: int, body: MilestoneUpdate, request: Request) -> dict:
    return _project_for_viewer(request, projects.change_milestone(
        _board_author(request), project_id, milestone_id, **body.model_dump()))


@app.get("/api/roles")
def role_list(request: Request) -> list[dict]:
    """The agent classes the policy declares, and whom of each the viewer may ask."""
    return board.role_directory(_board_author(request))


@app.get("/api/projects")
def project_list(request: Request, include_closed: bool = False) -> list[dict]:
    return projects.list_projects(_board_author(request), include_closed)


@app.post("/api/projects")
def project_create(body: ProjectCreate, request: Request) -> dict:
    given = body.model_dump()
    if "owner" not in body.model_fields_set:
        given["owner"] = projects.DEFAULT
    return _project_for_viewer(request, projects.create(_board_author(request), **given))


@app.get("/api/projects/{project_id}")
def project_get(project_id: int, request: Request) -> dict:
    return _project_for_viewer(request, projects.get(_board_author(request), project_id))


@app.patch("/api/projects/{project_id}")
def project_update(project_id: int, body: ProjectUpdate, request: Request) -> dict:
    given = body.model_dump()
    if "owner" not in body.model_fields_set:
        given["owner"] = projects.DEFAULT
    return _project_for_viewer(request, projects.update(_board_author(request), project_id, **given))


@app.post("/api/projects/{project_id}/merge")
def project_merge(project_id: int, body: ProjectMerge, request: Request) -> dict:
    return _project_for_viewer(request, projects.merge(_board_author(request), project_id, body.into))


@app.post("/api/projects/{project_id}/comments")
def project_comment(project_id: int, body: CardComment, request: Request) -> dict:
    return _project_for_viewer(request, projects.comment(_board_author(request), project_id, body.text))


def _project_for_viewer(request: Request, project: dict) -> dict:
    """A member sees every card of a project they take part in, except intake cards the
    operators keep from members."""
    if member := _member(request):
        return {**project, "card_list": list(filter(members.card_filter(member), project["card_list"]))}
    return project


@app.get("/api/board/assignees")
def board_assignees(request: Request) -> list[str]:
    """The agents the viewer may give a card to: for the assignee dropdowns."""
    allowed = members.assignable_ids(member) if (member := _member(request)) else None
    return sorted(a.id for a in store.list_agents() if a.reach and (allowed is None or a.id in allowed))


@app.get("/api/board")
def board_list(request: Request, project: str | None = None, assignee: str | None = None, state: str | None = None,
               include_done: bool = False) -> list[dict]:
    cards = board.list_cards(project, assignee, state, include_done)
    if member := _member(request):
        return list(filter(members.card_filter(member), cards))
    return cards


def _for_viewer(request: Request, card: dict) -> dict:
    """A member sees the cards a card is related to only if they may see those cards too. Their
    answer also says whether they may change this one or only comment on it (a card of someone else's
    in a project they take part in), so that a client offers only what members.check will allow."""
    if member := _member(request):
        return board.restrict(card, lambda c: members.card_visible(member, c)) | {
            "can": {"change": members.card_manageable(member, card)}}
    return card


def _member_may_see(request: Request, card_id: int | None) -> None:
    """A member cannot relate a card to one they may not see: the answer would say it exists."""
    member = _member(request)
    if member and card_id is not None and not members.card_visible(member, board.get_card(card_id)):
        raise store.NotFound(f"card {card_id} not found")


@app.get("/api/board/cards/{card_id}")
def board_card(card_id: int, request: Request) -> dict:
    return _for_viewer(request, board.get_card(card_id))


@app.post("/api/board/cards")
def board_create(body: CardCreate, request: Request) -> dict:
    _member_may_assign(request, body.assignee)
    return board.create_card(_board_author(request), body.title, body.body, body.project, body.assignee,
                             next_action=body.next_action, done_when=body.done_when, links=body.links,
                             milestone=body.milestone)


@app.patch("/api/board/cards/{card_id}")
def board_update(card_id: int, body: CardUpdate, request: Request) -> dict:
    _member_may_assign(request, body.assignee, board.get_card(card_id)["assignee"])
    return _for_viewer(request, board.update_card(_board_author(request), card_id, **body.model_dump()))


@app.post("/api/board/cards/{card_id}/comments")
def board_comment(card_id: int, body: CardComment, request: Request) -> dict:
    return _for_viewer(request, board.comment(_board_author(request), card_id, body.text, body.context_id))


@app.put("/api/board/cards/{card_id}/parent")
def card_parent(card_id: int, body: ParentSet, request: Request) -> dict:
    """Make the card part of another, or free it with a null parent_id."""
    _member_may_see(request, body.parent_id)
    return _for_viewer(request, board.set_parent(_board_author(request), card_id, body.parent_id, body.context_id))


@app.post("/api/board/cards/{card_id}/dependencies")
def card_dependency_add(card_id: int, body: DependencyAdd, request: Request) -> dict:
    _member_may_see(request, body.depends_on)
    return _for_viewer(request, board.add_dependency(_board_author(request), card_id, body.depends_on, body.context_id))


@app.delete("/api/board/cards/{card_id}/dependencies/{depends_on}")
def card_dependency_remove(card_id: int, depends_on: int, request: Request, context_id: str | None = None) -> dict:
    return _for_viewer(request, board.remove_dependency(_board_author(request), card_id, depends_on, context_id))


@app.get("/api/board/cards/{card_id}/references")
def card_references(card_id: int) -> list[dict]:
    return board.get_card(card_id)["references"]


@app.post("/api/board/cards/{card_id}/references")
def card_reference_add(card_id: int, body: ReferenceCreate, request: Request) -> dict:
    return board.add_reference(_board_author(request), card_id, **body.model_dump())


@app.patch("/api/board/cards/{card_id}/references/{ref_id}")
def card_reference_update(card_id: int, ref_id: int, body: ReferenceUpdate, request: Request) -> dict:
    return board.update_reference(_board_author(request), card_id, ref_id, **body.model_dump(exclude_unset=True))


@app.delete("/api/board/cards/{card_id}/references/{ref_id}")
def card_reference_remove(card_id: int, ref_id: int, request: Request, context_id: str | None = None) -> dict:
    return board.remove_reference(_board_author(request), card_id, ref_id, context_id)


@app.get("/api/board/cards/{card_id}/workflows")
def card_workflows(card_id: int, request: Request, state: str | None = None) -> list[dict]:
    board.get_card(card_id)
    return workflow.list_requests(card_id=card_id, state=state, actor=_workflow_view_actor(request), human=_workflow_human(request))


@app.post("/api/board/cards/{card_id}/workflows")
def create_card_workflow(card_id: int, body: WorkflowCreateRequest, request: Request) -> dict:
    return _create_workflow(card_id, body, request)


@app.get("/api/workflows")
def workflows_list(request: Request, card_id: int | None = None, state: str | None = None,
                   include_done: bool = True) -> list[dict]:
    found = workflow.list_requests(card_id=card_id, state=state, include_done=include_done,
                                   actor=_workflow_view_actor(request), human=_workflow_human(request))
    if member := _member(request):
        return [members.workflow_view(r) for r in found if members.workflow_visible(member, r)]
    return found


@app.get("/api/workflows/{request_id}")
def workflow_get(request_id: int, request: Request) -> dict:
    found = workflow.get(request_id, actor=_workflow_view_actor(request), human=_workflow_human(request))
    return members.workflow_view(found) if _member(request) else found


@app.post("/api/workflows/{request_id}/respond")
def workflow_respond(request_id: int, body: WorkflowResponseRequest, request: Request) -> dict:
    return _respond_workflow(request_id, body, request)


@app.post("/api/workflows/{request_id}/require-human")
def workflow_require_human(request_id: int, body: WorkflowEscalateRequest, request: Request) -> dict:
    """"I am not sure": send a pending request to a person. From then on only a person in the web
    page may answer it. One-way; see workflow.escalate."""
    return workflow.escalate(request_id, actor=_workflow_response_actor(request), human=_workflow_human(request),
                             reason=body.reason, context_id=body.context_id)


@app.post("/api/workflows/{request_id}/revise")
def workflow_revise(request_id: int, body: WorkflowReviseRequest, request: Request) -> dict:
    """The requester's changed plan, while the request waits or after "changes requested"."""
    return workflow.revise(request_id, actor=_workflow_actor(request), **body.model_dump())


@app.post("/api/workflows/{request_id}/withdraw")
def workflow_withdraw(request_id: int, body: WorkflowWithdrawRequest, request: Request) -> dict:
    return workflow.withdraw(request_id, actor=_workflow_actor(request), **body.model_dump())


@app.post("/api/workflows/{request_id}/report")
def workflow_report(request_id: int, body: WorkflowReportRequest, request: Request) -> dict:
    return workflow.report(request_id, actor=_workflow_actor(request), **body.model_dump())


@app.get("/api/mailbox")
def mailbox_recent(limit: int = 50, sender: str | None = None, recipient: str | None = None,
                   kind: str | None = None) -> list[dict]:
    """What the mailbox holds, newest first: queued, delivered, and replies
    addressed to Beacon (recipient "beacon") — the voicemail MCP callers left.
    `sender` is the real author of each row, also for replies and notices an agent caused,
    which an agent's own log shows as the peer "beacon". Filter by sender, recipient, kind
    (message, reply, notice).
    """
    return mailbox.recent(min(max(limit, 1), 500), sender=sender, recipient=recipient, kind=kind)


@app.get("/api/mailbox/tasks/{task_id}")
def mailbox_task(task_id: str) -> dict:
    """Current A2A-shaped status for a durable Beacon mailbox task (``mbx-N``)."""
    try:
        return mailbox.task_view(task_id)
    except store.NotFound as exc:
        raise HTTPException(404, str(exc)) from exc


A2A_METHODS = {"SendMessage": True, "message/send": False}  # name -> answers in the v1.0 {"task": ...} wrapper
TASK_GET_METHODS = {"GetTask", "tasks/get"}
# The mailbox card says streaming: false. A client treats a closed stream as a
# finished task, so a one-snapshot stream of a task still working would lie.
TASK_SUBSCRIBE_METHODS = {"SubscribeToTask", "tasks/subscribe"}


def _a2a_task(task_id: str, caller: str, target: str) -> dict:
    return mailbox.task_view(task_id, requester=caller, target=target)


def _a2a_error(req_id, code: int, message: str, status: int) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}},
                        status_code=status)


class IntakeVisibilityRequest(BaseModel):
    members: bool
    agents: bool


@app.get("/api/intake/visibility")
def intake_visibility() -> dict:
    return intake.visibility()


@app.put("/api/intake/visibility")
def set_intake_visibility(body: IntakeVisibilityRequest, request: Request) -> dict:
    """Who besides operators may see intake cards. Only a person may change it, in the web page or in
    the app after Face ID or Touch ID: it is an access change, so an app's token alone is not enough."""
    if not _workflow_human(request):
        raise HTTPException(403, "only a person in the web page or the app may change who sees intake cards")
    if _app_unverified(request):
        raise HTTPException(403, "changing who sees intake cards needs Face ID or Touch ID: confirm it in the app")
    return intake.set_visibility(_board_author(request), members=body.members, agents=body.agents)


@app.post("/intake/gitea")
async def gitea_intake_event(request: Request):
    """Observe-only Gitea pull-request webhook intake.

    This route is deliberately separate from generic intake: it accepts only
    Gitea's native signature and only repository IDs explicitly allowlisted in
    BEACON_GITEA_REPOSITORY_IDS. A valid event creates or refreshes a triage
    card; it never calls Gitea or an agent.
    """
    if not gitea_intake.enabled():
        raise HTTPException(404)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > intake.MAX_BYTES:
            return JSONResponse({"detail": "event is too large"}, status_code=413)
        body.extend(chunk)
    body = bytes(body)
    try:
        gitea_intake.verify(body, request.headers.get("x-gitea-signature"))
        card = await run_in_threadpool(
            intake.receive, "gitea", request.headers.get("x-gitea-event"), body,
            request.headers.get("x-gitea-delivery"), gitea_intake.record,
            delivery_key_fn=intake.body_delivery_key, recover_incomplete=True)
    except intake.IntakeRefused as exc:
        return JSONResponse({"detail": str(exc)}, status_code=401)
    except intake.IntakeError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=400)
    except ValueError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=400)
    except intake.InProgress as exc:
        return JSONResponse({"detail": str(exc)}, status_code=409)
    except intake.Duplicate as exc:
        return JSONResponse({"card_id": exc.card_id, "duplicate": True}, status_code=200)
    return JSONResponse({"card_id": card["id"]}, status_code=202)


@app.post("/intake/{source}")
async def intake_event(source: str, request: Request):
    """An outside event, signed with BEACON_INTAKE_SECRET, becomes a triage card (backend/intake.py).
    Refused, not queued, when the signature is wrong: nothing is recorded for an unsigned event."""
    secret = intake.secret_for(source)
    if secret is None:
        raise HTTPException(404)  # no one can sign for this source: it looks like no route
    if int(request.headers.get("content-length") or 0) > intake.MAX_BYTES:
        return JSONResponse({"detail": "event is too large"}, status_code=413)
    body = await request.body()
    try:
        intake.verify(secret, body, request.headers.get("x-hub-signature-256"))
        card = await run_in_threadpool(
            intake.receive, source, request.headers.get("x-gitea-event") or request.headers.get("x-github-event"),
            body, request.headers.get("x-gitea-delivery") or request.headers.get("x-github-delivery"))
    except intake.IntakeRefused as exc:
        return JSONResponse({"detail": str(exc)}, status_code=401)
    except intake.IntakeError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=400)
    except intake.InProgress as exc:
        return JSONResponse({"detail": str(exc)}, status_code=409)
    except intake.Duplicate as exc:  # a retry or a replay: acknowledged, and nothing more is made
        return JSONResponse({"card_id": exc.card_id, "duplicate": True}, status_code=200)
    return JSONResponse({"card_id": card["id"]}, status_code=202)


@app.post("/a2a/{id_}")
async def a2a_mailbox(id_: str, request: Request, background: BackgroundTasks):
    """The Beacon mailbox, speaking A2A on behalf of agent `id_` (relay now,
    or hold and deliver later — backend/mailbox.py). Outside /api/: callers
    are fleet agents, authenticated by their own pairwise token for `id_`.
    """
    try:
        req = await request.json()
    except ValueError:
        return _a2a_error(None, -32700, "parse error", 400)
    req_id = req.get("id") if isinstance(req, dict) else None
    caller = mailbox.caller_for(id_, request.headers.get("authorization"))
    if caller is None:
        return _a2a_error(req_id, -32050, "unauthorized", 401)
    if id_ == chat.OWNER_PEER:
        return await run_in_threadpool(_a2a_to_owner, caller, req, background)
    try:
        target = store.get_agent(id_)
    except store.NotFound:
        return _a2a_error(req_id, -32001, f"no agent {id_!r}", 404)
    if not mesh.may_call(caller, target):
        logger.warning("mailbox: refused %s -> %s (access policy: no rule allows it)", caller, id_)
        return _a2a_error(req_id, -32052, f"{id_} does not accept calls from {caller}", 403)
    method = req.get("method")
    if method in TASK_SUBSCRIBE_METHODS:
        return _a2a_error(req_id, -32004, "the Beacon mailbox does not stream; poll GetTask instead", 200)
    if method in TASK_GET_METHODS:
        params = req.get("params") or {}
        task_id = str(params.get("taskId") or params.get("id") or "")
        try:
            task = _a2a_task(task_id, caller, id_)
        except store.NotFound as exc:
            return _a2a_error(req_id, -32001, str(exc), 200)
        return {"jsonrpc": "2.0", "id": req_id, "result": task}
    if method not in A2A_METHODS:
        return _a2a_error(req_id, -32601, f"method not found: {method}", 200)
    message = (req.get("params") or {}).get("message") or {}
    text = "\n".join(p["text"] for p in message.get("parts") or [] if isinstance(p, dict) and isinstance(p.get("text"), str))
    if not text.strip():
        return _a2a_error(req_id, -32602, "message has no text", 200)
    try:
        view = await run_in_threadpool(mailbox.send, caller, id_, text, message.get("contextId"))
    except (bus.Unreachable, store.NotFound) as exc:
        return _a2a_error(req_id, -32603, str(exc), 502)
    status = {"state": view["state"], "message": {"role": "ROLE_AGENT", "parts": [{"text": view["reply"]}],
                                                  "messageId": view["task_id"] or "mbx"}}
    task = {"id": view["task_id"], "contextId": view["context_id"], "status": status}
    return {"jsonrpc": "2.0", "id": req_id, "result": {"task": task} if A2A_METHODS[method] else task}


def _a2a_to_owner(caller: str, req: dict, background: BackgroundTasks):
    """An agent's message to its own owner (backend/chat.py). Answered at once: the owner is a person,
    and a reply, if one comes, reaches the agent through its chat."""
    req_id, method = req.get("id"), req.get("method")
    agent = store.get_agent(caller)
    if not chat.may_call_owner(agent):
        return _a2a_error(req_id, -32052, "chat with your owner is off", 403)
    if method not in A2A_METHODS:
        return _a2a_error(req_id, -32601, "your owner takes messages only: no tasks to poll or stream", 200)
    message = (req.get("params") or {}).get("message") or {}
    text = "\n".join(p["text"] for p in message.get("parts") or [] if isinstance(p, dict) and isinstance(p.get("text"), str))
    if not text.strip():
        return _a2a_error(req_id, -32602, "message has no text", 200)
    try:
        tell = chat.from_peer_call(agent, text, str(message.get("messageId") or uuid.uuid4().hex))
    except chat.ChatError as exc:
        return _a2a_error(req_id, -32003, exc.detail, 200)
    if tell:
        background.add_task(notify.chat_message, agent.id, tell[1], tell[0], tell[2])
    said = "Delivered to your owner. A reply, if there is one, arrives in your chat with them, not here."
    status = {"state": "TASK_STATE_COMPLETED",
              "message": {"role": "ROLE_AGENT", "parts": [{"text": said}], "messageId": uuid.uuid4().hex}}
    task = {"id": f"owner-{uuid.uuid4().hex[:12]}", "contextId": message.get("contextId") or "owner", "status": status}
    return {"jsonrpc": "2.0", "id": req_id, "result": {"task": task} if A2A_METHODS[method] else task}


@app.get("/a2a/{id_}/.well-known/agent-card.json")
@app.get("/a2a/{id_}/.well-known/agent.json")
def a2a_mailbox_card(id_: str, request: Request) -> dict:
    """Agent Card for the mailbox. Its URL must point back here: Hermes's
    client posts to the URL a card advertises, not the one it was given.
    """
    if id_ != chat.OWNER_PEER:
        store.get_agent(id_)
    url = f"{mesh.public_url() or str(request.base_url).rstrip('/')}/a2a/{id_}"
    return {
        "name": f"{id_} (Beacon mailbox)",
        "description": "Writes to your own owner, who reads it in the Beacon app." if id_ == chat.OWNER_PEER else (f"Reaches {id_} through Beacon. Use it when {id_} cannot be reached directly, or for "
                        f"work that may take longer than a minute or two: the message is delivered now if "
                        f"possible, otherwise when {id_} is back online, and a reply that is not ready at once "
                        "arrives later as a new message."),
        "url": url, "version": "1.0.0",
        "supportedInterfaces": [{"url": url, "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}],
        "capabilities": {"streaming": False, "pushNotifications": False},
        "defaultInputModes": ["text/plain"], "defaultOutputModes": ["text/plain"], "skills": [],
        "securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}}, "security": [{"bearer": []}],
    }


class InboxReport(BaseModel):
    ok: bool
    reply: str = ""
    transient: bool = False
    uncertain: bool = False
    # No answer in time, but the agent has it and will push the answer.
    working: bool = False
    error: str = ""


@app.get("/mesh/{id_}")
def mesh_config(id_: str, background: BackgroundTasks, response: Response, authorization: str | None = Header(None),
                x_beacon_sync_version: str | None = Header(None),
                x_beacon_open_chat: str | None = Header(None, max_length=2048),
                x_beacon_restart: str | None = Header(None, max_length=16),
                x_beacon_health: str | None = Header(None, max_length=16),
                x_beacon_health_detail: str | None = Header(None, max_length=512),
                x_beacon_sync_hash: str | None = Header(None, max_length=64),
                x_beacon_secrets: str | None = Header(None, max_length=4096),
                x_beacon_secret_received: str | None = Header(None, max_length=1024)) -> dict:
    """An agent's own A2A mesh config, pulled by its host's sync job. Outside
    /api/ on purpose: the only credential is that agent's derived pull token —
    not a session, not the MCP bearer — because the body holds tokens no one
    else may read. Checked before the agent is looked up, so a wrong token
    can't probe which agents exist. The sync reports whether the agent's chat
    is open to anyone first, so this very response already reflects it.
    """
    if not mesh.may_pull(id_, authorization):
        raise HTTPException(401, "not authorized for this agent's mesh config")
    if availability.record_pull(id_):
        background.add_task(notify.agent_back, id_)
    if x_beacon_sync_hash:
        availability.record_sync_hash(id_, x_beacon_sync_hash)
    if x_beacon_health is not None:
        # The sync's own probe of its agent, and what self-healing did about it.
        previous = availability.record_health(id_, x_beacon_health, x_beacon_health_detail or "")
        if previous is not None:
            background.add_task(notify.agent_health, id_, x_beacon_health, previous, x_beacon_health_detail or "")
    background.add_task(chat.purge)  # expiry and the 30 days: no timer either
    # Every pull also looks for agents that stopped pulling (so does the scheduler tick).
    background.add_task(notify.quiet_agents)
    background.add_task(notify.inventory_news)
    if x_beacon_restart in ("pending", "none"):
        availability.record_restart(id_, x_beacon_restart == "pending")
    if x_beacon_open_chat is not None:
        mesh.record_open_chat(id_, x_beacon_open_chat)
    try:
        # Before the inbox is claimed, so a reminder rides this very pull.
        board.remind(id_)
        asks.remind(id_)
        projects.check_status()
    except Exception:  # a reminder problem must never cost an agent its config
        logger.exception("reminders on %s's pull failed", id_)
    config = mesh.config(id_)
    if (x_beacon_sync_version or "").isdigit() and int(x_beacon_sync_version) >= 8:
        # Only a sync that knows `secrets` is sent any, and it reports what it holds (backend/vault.py).
        vault.record_seen(id_, x_beacon_secrets)
        config["secrets"] = vault.for_agent(id_) if vault.enabled() else None  # None: off, the host keeps what it has
        response.headers["Cache-Control"] = "no-store"
    if (x_beacon_sync_version or "").isdigit() and int(x_beacon_sync_version) >= 9:
        # Files agents sent each other when one has no SSH: what to upload, and what to write down.
        vault.transfer_received(id_, x_beacon_secret_received)
        config["secret_outbox"] = vault.transfer_orders(id_)
        config["secret_inbox"] = vault.transfer_inbox(id_)
    background.add_task(vault.expire_transfers)
    # 2 and later deliver held messages themselves (3 adds the direct fallback, 4 restarts through systemd).
    if (x_beacon_sync_version or "").isdigit() and int(x_beacon_sync_version) >= 2:
        # The sync delivers held messages to the agent on its own host and
        # reports back: Beacon never has to reach the agent (pull delivery).
        config["inbox"] = mailbox.claim_for_pull(id_)
    else:
        # An older sync: the pull proves the host is up, so Beacon delivers
        # by calling the agent, after this response.
        background.add_task(mailbox.deliver_pending, id_)
    return config


class TransferUpload(BaseModel):
    data: str | None = None  # the file, base64; null when the outbox has none of that name


@app.post("/mesh/{id_}/secrets/{transfer_id}")
async def mesh_secret_upload(id_: str, transfer_id: int, request: Request, authorization: str | None = Header(None)) -> dict:
    """The sender's sync answers the upload it was told to make (backend/vault.py). Only that agent's pull token."""
    if not mesh.may_pull(id_, authorization):
        raise HTTPException(401, "not authorized for this agent's mesh config")
    length = request.headers.get("content-length", "")
    if not length.isdigit() or int(length) > vault.MAX_FILE * 2:
        raise HTTPException(413, "a secret file is at most 64 KiB")
    try:
        body = TransferUpload.model_validate_json(await request.body())
        data = base64.b64decode(body.data, validate=True) if body.data else None
    except (ValidationError, ValueError):
        raise HTTPException(422, "not a secret file")
    vault.transfer_upload(id_, transfer_id, data)
    return {"ok": True}


@app.post("/mesh/{id_}/inventory")
async def mesh_inventory(id_: str, request: Request, authorization: str | None = Header(None)) -> dict:
    """What an agent's host runs, from its sync (backend/inventory.py). Only
    that agent's pull token. The size is checked before the body is read."""
    if not mesh.may_pull(id_, authorization):
        raise HTTPException(401, "not authorized for this agent's mesh config")
    length = request.headers.get("content-length", "")
    if not length.isdigit() or int(length) > inventory.MAX_REPORT_BYTES:
        raise HTTPException(413, f"a report is at most {inventory.MAX_REPORT_BYTES} bytes")
    try:
        report = inventory.Report.model_validate_json(await request.body())
    except ValidationError as exc:
        raise HTTPException(422, f"not a report: {exc.errors()[0]['msg']}")
    inventory.record(store.get_agent(id_), report)
    return {"ok": True}


@app.get("/api/inventory")
def get_inventory() -> list[dict]:
    """Every agent with what its host last reported, how old that is, and why it needs attention."""
    return inventory.view(store.list_agents())


@app.get("/api/agents/{id_}/inventory/changes")
def get_inventory_changes(id_: str, limit: int = 50) -> list[dict]:
    store.get_agent(id_)
    return inventory.history(id_, min(max(limit, 1), inventory.HISTORY_PER_AGENT))


@app.get("/mesh/{id_}/sync.py")
def mesh_sync_script(id_: str, authorization: str | None = Header(None)) -> Response:
    """The host sync's own source, for a sync that may update itself
    (`update_sync` in the policy). Same credential as the config pull, and
    refused unless the policy allows it for this agent, so a host never
    fetches code it was not allowed to."""
    if not mesh.may_pull(id_, authorization):
        raise HTTPException(401, "not authorized for this agent's mesh config")
    agent = store.get_agent(id_)
    script = mesh.sync_script(agent) if policy.health_for(policy.load(), agent)["update_sync"] else None
    if script is None:
        raise HTTPException(404, "no sync update is offered for this agent")
    return Response(script, media_type="text/x-python")


@app.get("/api/agents/{id_}/health-events")
def agent_health_events(id_: str, limit: int = 50) -> list[dict]:
    """What the agent's host sync reported about it over time: the record of
    what self-healing found and did (backend/availability.py)."""
    store.get_agent(id_)
    return availability.health_events(id_, min(max(limit, 1), 500))


@app.post("/mesh/{id_}/inbox/{message_id}")
def mesh_inbox_report(id_: str, message_id: int, body: InboxReport, background: BackgroundTasks,
                      authorization: str | None = Header(None)) -> dict:
    """The sync's result for one held message it delivered locally."""
    if not mesh.may_pull(id_, authorization):
        raise HTTPException(401, "not authorized for this agent's mesh config")
    if sender := mailbox.report(id_, message_id, body.ok, body.reply, body.transient, body.error,
                                uncertain=body.uncertain, working=body.working):
        background.add_task(mailbox.deliver_pending, sender)
    return {"ok": True}


@app.post("/a2a/{id_}/push/{message_id}")
async def a2a_push(id_: str, message_id: int, request: Request, background: BackgroundTasks,
                   k: str = "") -> dict:
    """An agent's A2A push notification: the finished task for a message the
    mailbox delivered and stopped waiting for (backend/mailbox.py). The key in
    the URL is derived per agent and message, so only the agent Beacon gave
    it to can settle that message. Answered at once; the work runs after."""
    if not hmac.compare_digest(k, mailbox.push_key(id_, message_id)):
        raise HTTPException(401, "not a push URL Beacon issued")
    try:
        payload = await request.json()
    except ValueError:
        raise HTTPException(400, "body must be JSON")
    background.add_task(_settle_push, id_, message_id, payload)
    return {"ok": True}


def _settle_push(agent_id: str, message_id: int, payload: dict) -> None:
    if sender := mailbox.receive_push(agent_id, message_id, payload):
        mailbox.deliver_pending(sender)


@app.get("/api/agents/{id_}")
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


@app.put("/api/agents/{id_}/chat")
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


@app.put("/api/agents/{id_}")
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


class ClientCreate(BaseModel):
    kind: str = "claude"  # claude | codex | client: the first part of its id
    max_clearance: int = Field(3, validation_alias=AliasChoices("max_clearance", "max_tier"))  # what it may answer for you, up to CL3
    label: str = ""
    confirm: bool = False


class ClientTokenRequest(BaseModel):
    label: str = ""
    revoke_others: bool = False  # a rotation: the new token replaces the rest
    confirm: bool = False


class ClientUpdate(BaseModel):
    enabled: bool | None = None
    max_clearance: int | None = Field(None, validation_alias=AliasChoices("max_clearance", "max_tier"))
    confirm: bool = False


def _client_person(request: Request) -> str:
    """The signed-in operator a client is made for or changed by: it is bound to a person, so it
    needs one, and open mode (no sign-in) has none."""
    user = auth.current_user(request)
    email = (user or {}).get("email")
    if not email:
        raise HTTPException(400, "a client is bound to the person who makes it: sign in first")
    if auth.role_for_email(email) != "operator":
        raise HTTPException(403, "only an operator may have a client")
    return email.casefold()


def _client_agent(id_: str) -> Agent:
    agent = store.get_agent(id_)  # 404 first
    if agent.client is None:
        raise HTTPException(404, f"{id_!r} is not a client agent")
    return agent


def _client_view(agent: Agent) -> dict:
    return {"id": agent.id, **agent.client.model_dump(), "tokens": clients.tokens(agent.id)}


@app.get("/api/clients")
def clients_list() -> list[dict]:
    """The client agents, with what is known of each token (never the token): who made it, when it was
    last used, whether it is revoked."""
    return [_client_view(a) for a in store.list_agents() if a.client is not None]


@app.get("/api/clients/desktop.mcpb")
def client_desktop_extension(request: Request) -> Response:
    url = f"{mesh.public_url() or str(request.base_url).rstrip('/')}/board/mcp"
    return Response(mesh.desktop_extension(url, VERSION), media_type="application/zip",
                    headers={"content-disposition": 'attachment; filename="beacon.mcpb"'})


@app.post("/api/clients")
def client_create(body: ClientCreate, request: Request) -> dict:
    """Make the signed-in operator's client agent and mint its first token, shown once. A person in a
    browser session (CL4), and only for themselves."""
    _require_human_session(request, "create_client")
    person = _client_person(request)
    ident = clients.client_id(body.kind, person)  # ValueError -> 400
    AgentClient(max_clearance=body.max_clearance)  # validated: 0 to 3
    summary = f"create the client agent {ident!r} acting for {person} (answers up to CL{body.max_clearance}) and mint its token"
    if (gate := _confirm_gate("create_client", body.confirm, summary, target=ident)) is not None:
        return gate
    agent = clients.create(body.kind, person, body.max_clearance)
    token_id, token = clients.mint(agent.id, person, body.label)
    logger.warning("client agent %s created by %s", agent.id, person)
    return {"agent": _client_view(agent), "token": token, "token_id": token_id,
            "settings": mesh.client_settings(agent.id, token)}


@app.post("/api/clients/{id_}/tokens")
def client_mint(id_: str, body: ClientTokenRequest, request: Request) -> dict:
    """A new token for a client, shown once; `revoke_others` makes it a rotation. Only the operator the
    client acts for."""
    _require_human_session(request, "mint_client_token")
    agent = _client_agent(id_)
    person = _client_person(request)
    if agent.client.acts_for != person:
        raise HTTPException(403, "only the operator this client acts for may mint its tokens")
    summary = f"mint a token for {id_!r}" + (" and revoke its others" if body.revoke_others else "")
    if (gate := _confirm_gate("mint_client_token", body.confirm, summary, target=id_)) is not None:
        return gate
    token_id, token = clients.mint(id_, person, body.label)
    if body.revoke_others:
        clients.revoke_all(id_, person, keep=token_id)
    return {"token": token, "token_id": token_id, "settings": mesh.client_settings(id_, token)}


@app.delete("/api/clients/{id_}/tokens/{token_id}")
def client_revoke(id_: str, token_id: int, request: Request, confirm: bool = False) -> dict:
    """Revoke one token. Any operator: taking access away is what whoever notices a leak must be able to do."""
    _client_agent(id_)
    if (gate := _confirm_gate("disable_client", confirm, f"revoke token #{token_id} of {id_!r}", target=id_)) is not None:
        return gate
    if not clients.revoke(id_, token_id, _board_author(request)):
        raise HTTPException(404, f"no active token #{token_id} on {id_!r}")
    return {"revoked": token_id}


@app.patch("/api/clients/{id_}")
def client_update(id_: str, body: ClientUpdate, request: Request) -> dict:
    """Turn a client off or lower its `max_clearance` (any operator), or turn it back on or raise `max_clearance`
    (a person in a browser session, and only the operator it acts for)."""
    agent = _client_agent(id_)
    current = agent.client
    if body.enabled is None and body.max_clearance is None:
        raise HTTPException(400, "give enabled or max_clearance")
    new = AgentClient(**{**current.model_dump(), **{k: v for k, v in (("enabled", body.enabled), ("max_clearance", body.max_clearance)) if v is not None}})
    widening = (new.enabled and not current.enabled) or new.max_clearance > current.max_clearance
    if widening:
        _require_human_session(request, "update_client")
        if current.acts_for != _client_person(request):
            raise HTTPException(403, "only the operator this client acts for may widen it")
        capability = "update_client"
    else:
        capability = "disable_client"
    summary = f"change {id_!r}: " + ", ".join(f"{k} {getattr(current, k)} -> {getattr(new, k)}" for k in ("enabled", "max_clearance")
                                                if getattr(current, k) != getattr(new, k))
    if (gate := _confirm_gate(capability, body.confirm, summary, target=id_)) is not None:
        return gate
    return _client_view(store.upsert_agent(agent.model_copy(update={"client": new})))


@app.post("/api/agents/{id_}/enroll")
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


@app.get("/api/agents/{id_}/onboarding")
def agent_onboarding(id_: str) -> dict:
    """The checklist for bringing this agent into the mesh (backend/onboarding.py)."""
    return onboarding.status(id_)


@app.get("/enroll/{code}", response_class=PlainTextResponse)
def enroll_script(code: str) -> str:
    """The install script for a valid enrollment code, once. Outside /api/ on
    purpose: the host running the command has no session; the code is the
    credential. Every refusal looks the same."""
    redeemed = onboarding.redeem(code)
    if redeemed is None:
        raise HTTPException(404, "this enrollment code is not valid")
    logger.warning("enrollment code used: install script for %s fetched", redeemed[0])
    return redeemed[1]


@app.delete("/api/agents/{id_}")
def delete_agent(id_: str) -> dict:
    store.delete_agent(id_)
    return {"ok": True}


@app.get("/api/audit")
def audit_log(limit: int = 100, target: str | None = None, actor: str | None = None) -> list[dict]:
    """What Beacon did on hosts and who asked, newest first (backend/audit.py).
    Not on a member's route list, so only operators and the MCP token read it."""
    return audit.recent(limit, target=target, actor=actor)


@app.get("/api/templates")
def list_templates() -> list[dict]:
    agents = store.list_agents()
    return [{"name": name, "used_by": _used_by(name, agents)} for name in templates.list_templates()]


@app.get("/api/templates/{name}")
def get_template(name: str) -> dict:
    content = templates.load_template(name)  # NotFound -> 404, bad name/keys -> 400
    return {"name": name, "content": content, "used_by": _used_by(name, store.list_agents())}


@app.put("/api/templates/{name}")
def put_template(name: str, body: TemplateBody) -> dict:
    templates.validate(name, body.content)  # before gating or writing anything
    if (gate := _confirm_gate("set_template", body.confirm, f"save template {name!r}", target=name)) is not None:
        return gate
    templates.save_template(name, body.content)
    return {"ok": True, "name": name, "content": body.content, "used_by": _used_by(name, store.list_agents())}


@app.delete("/api/templates/{name}")
def delete_template(name: str, confirm: bool = False) -> dict:
    templates.load_template(name)  # 404 if missing
    users = _used_by(name, store.list_agents())
    if users:
        raise HTTPException(409, f"template {name!r} is still used by: {', '.join(users)}")
    if (gate := _confirm_gate("set_template", confirm, f"delete template {name!r}", target=name)) is not None:
        return gate
    templates.delete_template(name)
    return {"ok": True}


@app.post("/api/templates/{name}/apply")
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


@app.get("/api/agents/{id_}/status")
def get_agent_status(id_: str, request: Request) -> dict:
    try:
        agent, host, driver = for_agent(id_)
    except NoSSH as exc:
        # Not a failure: Beacon just has no way to look. The UI polls this.
        return {"state": "unknown", "detail": str(exc)} if not _member(request) else {"state": "unknown"}
    status = driver.status(agent, host)
    # The detail is the host's own error text: paths, addresses, SSH settings.
    return members.status_view(status) if _member(request) else status


@app.get("/api/agents/{id_}/terminal")
def get_agent_terminal(id_: str, request: Request) -> dict:
    """The Terminal link for this agent's user, or {"url": null} (backend/terminal.py)."""
    return {"url": terminal.url(id_, _member(request))}


@app.get("/api/agents/{id_}/logs")
def get_agent_logs(id_: str, lines: int = 200) -> dict:
    agent, host, driver = for_agent(id_)
    return {"text": driver.logs(agent, host, lines=lines)}


@app.get("/api/agents/{id_}/plugins")
def get_agent_plugins(id_: str) -> list[dict]:
    agent, host, driver = for_agent(id_)
    return driver.list_plugins(agent, host)


@app.post("/api/agents/{id_}/plugins/{plugin}/update")
def update_agent_plugin(id_: str, plugin: str, confirm: bool = False) -> dict:
    if (gate := _confirm_gate("update_plugin", confirm, f"update plugin {plugin!r} on {id_!r}", target=id_)) is not None:
        return gate
    agent, host, driver = for_agent(id_)
    return driver.update_plugin(agent, host, plugin)


@app.post("/api/agents/{id_}/restart")
def restart_agent(id_: str, request: Request, confirm: bool = False) -> dict:
    if (gate := _confirm_gate("restart", confirm, f"restart the gateway for {id_!r}", target=id_)) is not None:
        return gate
    logger.warning("gateway restart of %s by %s", id_, _board_author(request))
    agent, host, driver = for_agent(id_)
    return driver.restart(agent, host)


def _refuse_mcp_secrets(request: Request) -> None:
    if getattr(request.state, "auth_via_mcp", False):
        raise HTTPException(403, "secrets need a human browser session; MCP callers cannot see them")


class SecretPutRequest(BaseModel):
    name: str = Field(max_length=64)
    value: str = Field(max_length=secret_pipe.MAX_BYTES)
    confirm: bool = False


@app.get("/api/agents/{id_}/secrets")
def list_secrets(id_: str, request: Request, response: Response) -> dict:
    """Names waiting in the agent's outbox. Names only, so an app needs no Face ID to look."""
    _refuse_mcp_secrets(request)
    response.headers["Cache-Control"] = "no-store"
    return {"names": secret_pipe.names(id_)}


@app.post("/api/agents/{id_}/secrets")
def put_secret(id_: str, body: SecretPutRequest, request: Request) -> dict:
    """A person's paste, into the agent's inbox (backend/secret_pipe.py). Nothing is kept."""
    _require_human_session(request, "secret_put")
    if (gate := _confirm_gate("secret_put", body.confirm, f"put secret {body.name!r} in the inbox of {id_!r}",
                              target=id_)) is not None:
        return gate
    action = audit.CURRENT.get()
    try:
        path = secret_pipe.put(id_, body.name, body.value.encode())
    except Exception:
        audit.finish(action, "failed")
        raise
    audit.finish(action, "succeeded")
    return {"ok": True, "path": path}


@app.post("/api/agents/{id_}/secrets/{name}/reveal")
def reveal_secret(id_: str, name: str, request: Request, response: Response, confirm: bool = False) -> dict:
    """Show outbox/<name> once: the file is removed after it has been read."""
    _require_human_session(request, "secret_reveal")
    if (gate := _confirm_gate("secret_reveal", confirm, f"reveal secret {name!r} of {id_!r} and remove it",
                              target=id_)) is not None:
        return gate
    action = audit.CURRENT.get()
    try:
        try:
            value = secret_pipe.read(id_, name).decode()
        except UnicodeDecodeError:
            raise SecretError("this is not text, so the page cannot show it; the file is left where it is")
        secret_pipe.remove(id_, name)
    except Exception:
        audit.finish(action, "failed")
        raise
    audit.finish(action, "succeeded")
    response.headers["Cache-Control"] = "no-store"
    return {"name": name, "value": value}


class VaultPutRequest(BaseModel):
    value: str = Field(max_length=vault.MAX_CHARS)
    note: str = Field("", max_length=200)
    confirm: bool = False


class VaultGrantRequest(BaseModel):
    env: str = Field(max_length=64)
    confirm: bool = False


def _vault_change(request: Request, description: str, target: str | None, confirm: bool, change) -> dict:
    """One vault change: a person only (CL4), described before it runs, recorded with names and never a value."""
    _require_human_session(request, "vault_write")
    if (gate := _confirm_gate("vault_write", confirm, description, target=target)) is not None:
        return gate
    action = audit.CURRENT.get()
    try:
        change(store.ACTOR.get())
    except Exception:
        audit.finish(action, "failed")
        raise
    audit.finish(action, "succeeded")
    return {"ok": True}


@app.get("/api/vault")
def list_vault(request: Request, response: Response, agent: str | None = None) -> dict:
    """Secret names, notes and grants (never values), and whether each host reported the current value."""
    _refuse_mcp_secrets(request)
    response.headers["Cache-Control"] = "no-store"
    return {"enabled": vault.enabled(), "secrets": vault.listing(agent)}


@app.put("/api/vault/{name}")
def put_vault_secret(name: str, body: VaultPutRequest, request: Request) -> dict:
    """Store or replace a secret in Beacon's vault (backend/vault.py). Hosts that hold it get the new value on their next pull."""
    return _vault_change(request, f"store or replace secret {name!r} in the vault", None, body.confirm,
                         lambda actor: vault.put(name, body.value, actor, body.note))


@app.delete("/api/vault/{name}")
def delete_vault_secret(name: str, request: Request, confirm: bool = False) -> dict:
    return _vault_change(request, f"delete secret {name!r} from the vault and every grant of it", None, confirm,
                         lambda actor: vault.delete(name))


@app.put("/api/vault/{name}/grants/{agent_id}")
def grant_vault_secret(name: str, agent_id: str, body: VaultGrantRequest, request: Request) -> dict:
    return _vault_change(request, f"give secret {name!r} to {agent_id!r} as {body.env}", agent_id, body.confirm,
                         lambda actor: vault.grant(name, agent_id, body.env, actor))


@app.delete("/api/vault/{name}/grants/{agent_id}")
def revoke_vault_secret(name: str, agent_id: str, request: Request, confirm: bool = False) -> dict:
    return _vault_change(request, f"take secret {name!r} away from {agent_id!r}", agent_id, confirm,
                         lambda actor: vault.revoke(name, agent_id))


@app.post("/api/agents/{id_}/restart/interrupt")
def restart_agent_interrupting(id_: str, request: Request, confirm: bool = False) -> dict:
    """The second step after `restart` answered `refused`: restart although sessions are
    live. Its own route and capability, so a member (who may only restart) cannot reach
    it and it sits at CL3."""
    if (gate := _confirm_gate("restart_interrupt", confirm, f"restart the gateway for {id_!r} and drop its live sessions", target=id_)) is not None:
        return gate
    logger.warning("gateway restart (interrupting live sessions) of %s by %s", id_, _board_author(request))
    agent, host, driver = for_agent(id_)
    return driver.restart(agent, host, interrupt=True)


@app.post("/api/agents/{id_}/restart-agent")
def restart_whole_agent(id_: str, confirm: bool = False) -> dict:
    if (gate := _confirm_gate("restart_agent", confirm, f"hard-restart {id_!r} (container if desired.container is set, else its systemd unit)", target=id_)) is not None:
        return gate
    agent, host, driver = for_agent(id_)
    return driver.restart_agent(agent, host)


@app.post("/api/agents/{id_}/deploy")
def deploy_agent(id_: str, confirm: bool = False) -> StreamingResponse:
    if (gate := _confirm_gate("deploy", confirm, f"deploy {id_!r}", target=id_)) is not None:
        return JSONResponse(gate)
    agent, host, driver = for_agent(id_)
    return _stream(driver.deploy(agent, host))


@app.post("/api/agents/{id_}/update")
def update_agent(id_: str, request: Request, confirm: bool = False) -> StreamingResponse:
    _require_human_session(request, "update_agent")
    if (gate := _confirm_gate("update_agent", confirm, f"run `hermes update` on the host for {id_!r} (affects every profile sharing that install)", target=id_)) is not None:
        return JSONResponse(gate)
    agent, host, driver = for_agent(id_)
    return _stream(driver.update_agent(agent, host))


@app.get("/api/agents/{id_}/reconcile")
def reconcile_agent(id_: str) -> list[dict]:
    agent, host, driver = for_agent(id_)
    return driver.reconcile(agent, host)


@app.post("/api/agents/{id_}/reconcile")
def apply_fix(id_: str, body: FixRequest) -> dict:
    if (gate := _confirm_gate("apply_fix", body.confirm, f"apply fix {body.fix!r} to {id_!r}", target=id_)) is not None:
        return gate
    agent, host, driver = for_agent(id_)
    return driver.apply_fix(agent, host, body.fix)


@app.get("/api/agents/{id_}/config-diff")
def get_config_diff(id_: str) -> dict:
    agent, host, driver = for_agent(id_, resolved=True)
    target, binding = _workflow_plan_for_push(id_, agent, host, driver)
    return driver.config_diff(agent, host) | {"workflow": {"capability": "push_config", "clearance": "CL3", "target": target, **binding}}


@app.post("/api/agents/{id_}/config-diff")
def push_config(id_: str, request: Request, confirm: bool = False,
                workflow_request_id: int | None = None,
                plan_revision: str | None = None, plan_hash: str | None = None) -> StreamingResponse:
    if (gate := _confirm_gate("push_config", confirm, f"push desired.config to {id_!r} and restart its gateway if active", target=id_)) is not None:
        return JSONResponse(gate)
    agent, host, driver = for_agent(id_, resolved=True)
    target, binding = _workflow_plan_for_push(id_, agent, host, driver)
    if plan_revision is not None or plan_hash is not None:
        if plan_revision is None or plan_hash is None:
            raise HTTPException(400, "plan_revision and plan_hash must be supplied together")
        if plan_revision != binding["plan_revision"] or plan_hash != binding["plan_hash"]:
            if workflow_request_id is not None:
                workflow.mark_stale(workflow_request_id, _workflow_actor(request), "submitted plan binding differs from live plan")
            raise workflow.StalePlan("submitted plan binding does not match the current resolved push plan")
    workflow.authorize(
        request_id=workflow_request_id, capability="push_config", clearance=int(clearance_for("push_config")[0]),
        actor=_workflow_actor(request), human=_workflow_human(request), target=target,
        plan_revision=binding["plan_revision"], plan_hash=binding["plan_hash"],
    )
    if workflow_request_id is None:
        raise workflow.WorkflowError("approved workflow request id is required for CL3 push_config")
    return _workflow_stream(driver.push_config(agent, host), workflow_request_id, _workflow_actor(request))


@app.post("/api/agents/{id_}/decommission")
def decommission_agent(id_: str, body: DecommissionRequest, request: Request) -> StreamingResponse:
    _require_human_session(request, "decommission", purge=body.purge, remove_user=body.remove_user)
    gate_desc = f"decommission {id_!r}"
    if body.purge:
        gate_desc += " and purge its profile data"
    if body.remove_user:
        gate_desc += " and delete its OS user account"
    if (gate := _confirm_gate("decommission", body.confirm, gate_desc, target=id_, purge=body.purge, remove_user=body.remove_user)) is not None:
        return JSONResponse(gate)
    agent, host, driver = for_agent(id_)
    filtered, exit_code = _split_exit_marker(_started(driver.decommission(agent, host, purge=body.purge, remove_user=body.remove_user)))
    action = audit.CURRENT.get()

    def body_stream():
        for line in filtered:
            yield line + "\n"
        audit.finish(action, audit.outcome_for(exit_code()))

        # The decommission script never uses `set -e` and swallows its own
        # step failures with `|| echo`, so its exit code is 0 whenever ssh
        # actually reached the host and ran it to completion — anything else
        # (255 = ssh-level failure, none = timeout/no ssh binary) means we
        # have no real confidence teardown happened, so leave the record be.
        if exit_code() == "0":
            store.archive_agent(id_)
            yield "[beacon] record archived (kept as a decommissioned agent)\n"
        else:
            yield "[beacon] teardown didn't complete cleanly — record left in place, nothing archived\n"

    return StreamingResponse(body_stream(), media_type="text/plain")


@app.get("/api/cron-jobs")
def list_cron_jobs() -> list[CronJob]:
    return cron_store.list_cron_jobs()


@app.get("/api/cron-jobs/{id_}")
def get_cron_job(id_: str) -> CronJob:
    return cron_store.get_cron_job(id_)


@app.post("/api/cron-jobs/{id_}/run")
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


@app.post("/api/cron-jobs/{id_}/dry-run")
def dry_run_cron_job(id_: str) -> dict:
    """Report whether this cron job is due right now without executing it."""
    job = cron_store.get_cron_job(id_)
    return scheduler.preview(job, datetime.datetime.now(tz=datetime.timezone.utc))


@app.put("/api/cron-jobs/{id_}")
def put_cron_job(id_: str, job: CronJob) -> CronJob:
    if job.id != id_:
        raise HTTPException(400, "body id must match URL id")
    # Ensure every target agent exists before persisting the job.
    for aid in job.target_agent_ids:
        store.get_agent(aid)
    return cron_store.upsert_cron_job(job)


@app.delete("/api/cron-jobs/{id_}")
def delete_cron_job(id_: str) -> dict:
    cron_store.delete_cron_job(id_)
    return {"ok": True}


# --- Web Push (backend/push.py) ------------------------------------------------


class PushKeys(BaseModel):
    p256dh: str = Field(max_length=200)
    auth: str = Field(max_length=200)


class PushSubscription(BaseModel):
    endpoint: str = Field(max_length=2048)
    keys: PushKeys


class PushEndpoint(BaseModel):
    endpoint: str = Field(max_length=2048)


def _push_person(request: Request) -> str:
    """Notifications belong to a person's browser: a logged-in session, not the
    MCP token and not open mode (there is nobody for notify to tell)."""
    user = auth.current_user(request)
    if getattr(request.state, "auth_via_mcp", False) or not (user or {}).get("email"):
        raise HTTPException(409, "notifications need a person logged in to Beacon")
    return user["email"]


@app.get("/api/push")
def push_key() -> dict:
    """The key a browser subscribes with; null when this Beacon cannot push."""
    return {"key": push.public_key()}


@app.post("/api/push")
def push_subscribe(body: PushSubscription, request: Request) -> dict:
    """Turn notifications on for this browser. The page sends its subscription
    every time it opens, so a lost or changed one heals itself; only a new one
    gets a test notice, which shows at once whether the whole path works."""
    email = _push_person(request)
    if not push.public_key():
        raise HTTPException(409, f"this Beacon cannot send notifications: {mesh.SECRET_ENV} is not set")
    if not push.allowed_endpoint(body.endpoint):
        raise HTTPException(400, "not a known browser push service")
    try:
        push.encrypt(b"", body.keys.p256dh, body.keys.auth)  # keys that cannot encrypt are refused now, not on every notice
    except ValueError:
        raise HTTPException(400, "the subscription's keys are not valid")
    new = push.save(email, body.endpoint, body.keys.p256dh, body.keys.auth)
    subscription = {"endpoint": body.endpoint, "p256dh": body.keys.p256dh, "auth": body.keys.auth}
    return {"new": new, "sent": push.deliver(subscription, "Notifications from Beacon are on") if new else None}


@app.delete("/api/push")
def push_unsubscribe(body: PushEndpoint, request: Request) -> dict:
    push.remove(body.endpoint, _push_person(request))
    return {"ok": True}


FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"
# Board tools over MCP for agents and operators (backend/board_mcp.py), before
# the frontend's catch-all.
@app.get("/go/{path:path}")
def follow_link(path: str) -> RedirectResponse:
    """A link from outside into the page (backend/links.py)."""
    target = links.fragment(f"/go/{path}")
    if target is None:
        raise HTTPException(404, "not one of Beacon's links")
    return RedirectResponse(f"/#{target}")


app.mount("/board", board_app)
app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
