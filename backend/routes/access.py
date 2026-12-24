"""Who may do what: the access policy, clients, the vault and push subscriptions."""

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import AliasChoices, BaseModel, Field
from .. import audit, auth, clients, mesh, policy, push, store, vault
from ..schemas import Agent, AgentClient
from .support import (VERSION, _board_author, _confirm_gate, _refuse_mcp_secrets, _require_human_session, logger)

router = APIRouter()


class PolicyText(BaseModel):
    text: str


class PolicySave(BaseModel):
    text: str
    # The hash of the text the editor loaded. If the file changed since, the
    # save is refused rather than overwriting someone else's edit.
    base_hash: str
    confirm: bool = False


@router.get("/api/policy")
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


@router.post("/api/policy/preview")
def preview_policy(body: PolicyText) -> dict:
    """What saving this text would do, without saving it. Read-only."""
    return policy.preview(body.text, store.list_agents())


@router.put("/api/policy")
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


@router.get("/api/clients")
def clients_list() -> list[dict]:
    """The client agents, with what is known of each token (never the token): who made it, when it was
    last used, whether it is revoked."""
    return [_client_view(a) for a in store.list_agents() if a.client is not None]


@router.get("/api/clients/desktop.mcpb")
def client_desktop_extension(request: Request) -> Response:
    url = f"{mesh.public_url() or str(request.base_url).rstrip('/')}/board/mcp"
    return Response(mesh.desktop_extension(url, VERSION), media_type="application/zip",
                    headers={"content-disposition": 'attachment; filename="beacon.mcpb"'})


@router.post("/api/clients")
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


@router.post("/api/clients/{id_}/tokens")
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


@router.delete("/api/clients/{id_}/tokens/{token_id}")
def client_revoke(id_: str, token_id: int, request: Request, confirm: bool = False) -> dict:
    """Revoke one token. Any operator: taking access away is what whoever notices a leak must be able to do."""
    _client_agent(id_)
    if (gate := _confirm_gate("disable_client", confirm, f"revoke token #{token_id} of {id_!r}", target=id_)) is not None:
        return gate
    if not clients.revoke(id_, token_id, _board_author(request)):
        raise HTTPException(404, f"no active token #{token_id} on {id_!r}")
    return {"revoked": token_id}


@router.patch("/api/clients/{id_}")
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


@router.get("/api/vault")
def list_vault(request: Request, response: Response, agent: str | None = None) -> dict:
    """Secret names, notes and grants (never values), and whether each host reported the current value."""
    _refuse_mcp_secrets(request)
    response.headers["Cache-Control"] = "no-store"
    return {"enabled": vault.enabled(), "secrets": vault.listing(agent)}


@router.put("/api/vault/{name}")
def put_vault_secret(name: str, body: VaultPutRequest, request: Request) -> dict:
    """Store or replace a secret in Beacon's vault (backend/vault.py). Hosts that hold it get the new value on their next pull."""
    return _vault_change(request, f"store or replace secret {name!r} in the vault", None, body.confirm,
                         lambda actor: vault.put(name, body.value, actor, body.note))


@router.delete("/api/vault/{name}")
def delete_vault_secret(name: str, request: Request, confirm: bool = False) -> dict:
    return _vault_change(request, f"delete secret {name!r} from the vault and every grant of it", None, confirm,
                         lambda actor: vault.delete(name))


@router.put("/api/vault/{name}/grants/{agent_id}")
def grant_vault_secret(name: str, agent_id: str, body: VaultGrantRequest, request: Request) -> dict:
    return _vault_change(request, f"give secret {name!r} to {agent_id!r} as {body.env}", agent_id, body.confirm,
                         lambda actor: vault.grant(name, agent_id, body.env, actor))


@router.delete("/api/vault/{name}/grants/{agent_id}")
def revoke_vault_secret(name: str, agent_id: str, request: Request, confirm: bool = False) -> dict:
    return _vault_change(request, f"take secret {name!r} away from {agent_id!r}", agent_id, confirm,
                         lambda actor: vault.revoke(name, agent_id))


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


@router.get("/api/push")
def push_key() -> dict:
    """The key a browser subscribes with; null when this Beacon cannot push."""
    return {"key": push.public_key()}


@router.post("/api/push")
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


@router.delete("/api/push")
def push_unsubscribe(body: PushEndpoint, request: Request) -> dict:
    push.remove(body.endpoint, _push_person(request))
    return {"ok": True}
