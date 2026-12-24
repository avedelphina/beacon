"""What is done to an agent on its host: status, logs, restart, deploy, config, secrets, decommission."""

import hashlib
from collections.abc import Callable, Iterator
from pathlib import Path
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field, field_validator
from .. import audit, availability, bus, inventory, mailbox, members, mesh, secret_pipe, store, terminal, workflow
from ..drivers import NoSSH, for_agent
from ..schemas import SecretError
from ..clearances import clearance_for
from .support import (_board_author, _confirm_gate, _member, _refuse_mcp_secrets, _require_human_session, _workflow_actor, _workflow_human, logger)

router = APIRouter()


class FixRequest(BaseModel):
    fix: str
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


@router.post("/api/agents/{id_}/call")
def call_agent(id_: str, body: CallAgentRequest) -> dict:
    """One agent calls another by name. Auth is the same session or MCP
    bearer as every other /api route; the hop itself is A2A SendMessage.
    """
    if body.queue_if_offline:
        return {"agent": id_, **mailbox.send(mesh.BEACON_PEER, id_, body.message, body.context_id)}
    return {"agent": id_, **bus.call(store.get_agent(id_), body.message, body.context_id)}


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


@router.get("/api/agents/{id_}/inventory/changes")
def get_inventory_changes(id_: str, limit: int = 50) -> list[dict]:
    store.get_agent(id_)
    return inventory.history(id_, min(max(limit, 1), inventory.HISTORY_PER_AGENT))


@router.get("/api/agents/{id_}/health-events")
def agent_health_events(id_: str, limit: int = 50) -> list[dict]:
    """What the agent's host sync reported about it over time: the record of
    what self-healing found and did (backend/availability.py)."""
    store.get_agent(id_)
    return availability.health_events(id_, min(max(limit, 1), 500))


@router.get("/api/agents/{id_}/status")
def get_agent_status(id_: str, request: Request) -> dict:
    try:
        agent, host, driver = for_agent(id_)
    except NoSSH as exc:
        # Not a failure: Beacon just has no way to look. The UI polls this.
        return {"state": "unknown", "detail": str(exc)} if not _member(request) else {"state": "unknown"}
    status = driver.status(agent, host)
    # The detail is the host's own error text: paths, addresses, SSH settings.
    return members.status_view(status) if _member(request) else status


@router.get("/api/agents/{id_}/terminal")
def get_agent_terminal(id_: str, request: Request) -> dict:
    """The Terminal link for this agent's user, or {"url": null} (backend/terminal.py)."""
    return {"url": terminal.url(id_, _member(request))}


@router.get("/api/agents/{id_}/logs")
def get_agent_logs(id_: str, lines: int = 200) -> dict:
    agent, host, driver = for_agent(id_)
    return {"text": driver.logs(agent, host, lines=lines)}


@router.get("/api/agents/{id_}/plugins")
def get_agent_plugins(id_: str) -> list[dict]:
    agent, host, driver = for_agent(id_)
    return driver.list_plugins(agent, host)


@router.post("/api/agents/{id_}/plugins/{plugin}/update")
def update_agent_plugin(id_: str, plugin: str, confirm: bool = False) -> dict:
    if (gate := _confirm_gate("update_plugin", confirm, f"update plugin {plugin!r} on {id_!r}", target=id_)) is not None:
        return gate
    agent, host, driver = for_agent(id_)
    return driver.update_plugin(agent, host, plugin)


@router.post("/api/agents/{id_}/restart")
def restart_agent(id_: str, request: Request, confirm: bool = False) -> dict:
    if (gate := _confirm_gate("restart", confirm, f"restart the gateway for {id_!r}", target=id_)) is not None:
        return gate
    logger.warning("gateway restart of %s by %s", id_, _board_author(request))
    agent, host, driver = for_agent(id_)
    return driver.restart(agent, host)


class SecretPutRequest(BaseModel):
    name: str = Field(max_length=64)
    value: str = Field(max_length=secret_pipe.MAX_BYTES)
    confirm: bool = False


@router.get("/api/agents/{id_}/secrets")
def list_secrets(id_: str, request: Request, response: Response) -> dict:
    """Names waiting in the agent's outbox. Names only, so an app needs no Face ID to look."""
    _refuse_mcp_secrets(request)
    response.headers["Cache-Control"] = "no-store"
    return {"names": secret_pipe.names(id_)}


@router.post("/api/agents/{id_}/secrets")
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


@router.post("/api/agents/{id_}/secrets/{name}/reveal")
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


@router.post("/api/agents/{id_}/restart/interrupt")
def restart_agent_interrupting(id_: str, request: Request, confirm: bool = False) -> dict:
    """The second step after `restart` answered `refused`: restart although sessions are
    live. Its own route and capability, so a member (who may only restart) cannot reach
    it and it sits at CL3."""
    if (gate := _confirm_gate("restart_interrupt", confirm, f"restart the gateway for {id_!r} and drop its live sessions", target=id_)) is not None:
        return gate
    logger.warning("gateway restart (interrupting live sessions) of %s by %s", id_, _board_author(request))
    agent, host, driver = for_agent(id_)
    return driver.restart(agent, host, interrupt=True)


@router.post("/api/agents/{id_}/restart-agent")
def restart_whole_agent(id_: str, confirm: bool = False) -> dict:
    if (gate := _confirm_gate("restart_agent", confirm, f"hard-restart {id_!r} (container if desired.container is set, else its systemd unit)", target=id_)) is not None:
        return gate
    agent, host, driver = for_agent(id_)
    return driver.restart_agent(agent, host)


@router.post("/api/agents/{id_}/deploy")
def deploy_agent(id_: str, confirm: bool = False) -> StreamingResponse:
    if (gate := _confirm_gate("deploy", confirm, f"deploy {id_!r}", target=id_)) is not None:
        return JSONResponse(gate)
    agent, host, driver = for_agent(id_)
    return _stream(driver.deploy(agent, host))


@router.post("/api/agents/{id_}/update")
def update_agent(id_: str, request: Request, confirm: bool = False) -> StreamingResponse:
    _require_human_session(request, "update_agent")
    if (gate := _confirm_gate("update_agent", confirm, f"run `hermes update` on the host for {id_!r} (affects every profile sharing that install)", target=id_)) is not None:
        return JSONResponse(gate)
    agent, host, driver = for_agent(id_)
    return _stream(driver.update_agent(agent, host))


@router.get("/api/agents/{id_}/reconcile")
def reconcile_agent(id_: str) -> list[dict]:
    agent, host, driver = for_agent(id_)
    return driver.reconcile(agent, host)


@router.post("/api/agents/{id_}/reconcile")
def apply_fix(id_: str, body: FixRequest) -> dict:
    if (gate := _confirm_gate("apply_fix", body.confirm, f"apply fix {body.fix!r} to {id_!r}", target=id_)) is not None:
        return gate
    agent, host, driver = for_agent(id_)
    return driver.apply_fix(agent, host, body.fix)


@router.get("/api/agents/{id_}/config-diff")
def get_config_diff(id_: str) -> dict:
    agent, host, driver = for_agent(id_, resolved=True)
    target, binding = _workflow_plan_for_push(id_, agent, host, driver)
    return driver.config_diff(agent, host) | {"workflow": {"capability": "push_config", "clearance": "CL3", "target": target, **binding}}


@router.post("/api/agents/{id_}/config-diff")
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


@router.post("/api/agents/{id_}/decommission")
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
