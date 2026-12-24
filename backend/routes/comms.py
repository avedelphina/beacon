"""How agents reach Beacon and each other: A2A, the mesh sync, the mailbox and intake."""

import base64
import hmac
import uuid
from fastapi import APIRouter, BackgroundTasks, HTTPException, Header, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ValidationError
from starlette.concurrency import run_in_threadpool
from .. import asks, availability, board, bus, chat, gitea_intake, intake, inventory, mailbox, mesh, notify, policy, projects, store, vault
from .support import (_app_unverified, _board_author, _workflow_human, logger)

router = APIRouter()


@router.get("/api/mailbox")
def mailbox_recent(limit: int = 50, sender: str | None = None, recipient: str | None = None,
                   kind: str | None = None) -> list[dict]:
    """What the mailbox holds, newest first: queued, delivered, and replies
    addressed to Beacon (recipient "beacon") — the voicemail MCP callers left.
    `sender` is the real author of each row, also for replies and notices an agent caused,
    which an agent's own log shows as the peer "beacon". Filter by sender, recipient, kind
    (message, reply, notice).
    """
    return mailbox.recent(min(max(limit, 1), 500), sender=sender, recipient=recipient, kind=kind)


@router.get("/api/mailbox/tasks/{task_id}")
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


@router.get("/api/intake/visibility")
def intake_visibility() -> dict:
    return intake.visibility()


@router.put("/api/intake/visibility")
def set_intake_visibility(body: IntakeVisibilityRequest, request: Request) -> dict:
    """Who besides operators may see intake cards. Only a person may change it, in the web page or in
    the app after Face ID or Touch ID: it is an access change, so an app's token alone is not enough."""
    if not _workflow_human(request):
        raise HTTPException(403, "only a person in the web page or the app may change who sees intake cards")
    if _app_unverified(request):
        raise HTTPException(403, "changing who sees intake cards needs Face ID or Touch ID: confirm it in the app")
    return intake.set_visibility(_board_author(request), members=body.members, agents=body.agents)


@router.post("/intake/gitea")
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


@router.post("/intake/{source}")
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


@router.post("/a2a/{id_}")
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


@router.get("/a2a/{id_}/.well-known/agent-card.json")
@router.get("/a2a/{id_}/.well-known/agent.json")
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


@router.get("/mesh/{id_}")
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


@router.post("/mesh/{id_}/secrets/{transfer_id}")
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


@router.post("/mesh/{id_}/inventory")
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


@router.get("/mesh/{id_}/sync.py")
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


@router.post("/mesh/{id_}/inbox/{message_id}")
def mesh_inbox_report(id_: str, message_id: int, body: InboxReport, background: BackgroundTasks,
                      authorization: str | None = Header(None)) -> dict:
    """The sync's result for one held message it delivered locally."""
    if not mesh.may_pull(id_, authorization):
        raise HTTPException(401, "not authorized for this agent's mesh config")
    if sender := mailbox.report(id_, message_id, body.ok, body.reply, body.transient, body.error,
                                uncertain=body.uncertain, working=body.working):
        background.add_task(mailbox.deliver_pending, sender)
    return {"ok": True}


@router.post("/a2a/{id_}/push/{message_id}")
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
