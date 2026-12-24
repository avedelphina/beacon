"""An owner picks their agent's models: the provider and default model, and each auxiliary task's.

Asked of the agent's chat plugin while it is connected (chat.ask), never of the host over SSH: the
plugin runs inside Hermes and uses Hermes's own pickers and its own way of saving a choice
(hermes_chat_plugin/models.py), so Hermes's config stays the one truth and Beacon stores none of it.
That is also why an admin who wants the same model everywhere still writes `desired.config` and
pushes it: this is the owner's remote control, not intent in the fleet record.

What the plugin answers is trimmed here to a fixed shape: it is what the web page and the apps decode
(apps/contract/agent-models.json), whatever a plugin sends.

In a conversation the owner picks a model for that conversation only: a `/model … --session` message,
which chat.check_text lets through in exactly that form.
"""

import asyncio
import re

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from . import chat, opstore
from .chat import ChatError
from .routes.support import _confirm_gate

router = APIRouter()

SET_SECONDS = 45          # below the app's 60 s; Hermes checks the route of a new main model, which may ask the provider
TASK_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
PROVIDER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@/-]{0,99}$")


class ModelChoice(BaseModel):
    task: str = Field(max_length=64)          # "default", or an auxiliary task (`delegation` too)
    provider: str = Field(max_length=100)     # a task also takes "auto"
    model: str = Field("", max_length=200)
    confirm: bool = False


def _text(value, limit: int = 200) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


def view(data: dict) -> dict:
    providers = [{
        "slug": _text(p.get("slug"), 100), "name": _text(p.get("name"), 100) or _text(p.get("slug"), 100),
        "models": [_text(m) for m in (p.get("models") or [])[:300] if _text(m)],
        "total": p["total"] if isinstance(p.get("total"), int) else 0,
        "login": p.get("login") is True, "tasks": p.get("tasks") is not False,
        # A provider whose name the `/model` command cannot carry is offered in the settings only.
        "chat": bool(PROVIDER_RE.fullmatch(_text(p.get("slug"), 100))),
    } for p in (data.get("providers") or [])[:60] if isinstance(p, dict) and _text(p.get("slug"), 100)]
    tasks = [{
        "task": _text(t.get("task"), 64), "name": _text(t.get("name"), 100), "about": _text(t.get("about")),
        "provider": _text(t.get("provider"), 100) or "auto", "model": _text(t.get("model")),
        "custom": t.get("custom") is True,
    } for t in (data.get("tasks") or [])[:60] if isinstance(t, dict) and TASK_RE.fullmatch(_text(t.get("task"), 64))]
    return {"provider": _text(data.get("provider"), 100), "model": _text(data.get("model")),
            "providers": providers, "tasks": tasks, "warning": _text(data.get("warning"), 300)}


def supported(agent_id: str) -> bool:
    with opstore.connect() as db:
        row = db.execute("SELECT plugin FROM chat_seen WHERE agent = ?", (agent_id,)).fetchone()
    return row is not None and chat._version(row["plugin"]) >= chat.MODELS_PLUGIN


async def _agent(request: Request, agent_id: str):
    email = await asyncio.to_thread(chat._person, request)
    agent = await asyncio.to_thread(chat._agent_for, email, agent_id)
    if not await asyncio.to_thread(supported, agent.id):
        raise ChatError(409, "picking models needs chat plugin 1.12 on the agent (its host sync updates the plugin)")
    return agent


@router.get("/api/chat/agents/{agent_id}/models")
async def models(agent_id: str, request: Request) -> dict:
    try:
        agent = await _agent(request, agent_id)
        return view(await chat.ask(agent, "models"))
    except ChatError as exc:
        raise HTTPException(exc.status, exc.detail)


@router.put("/api/chat/agents/{agent_id}/models")
async def choose(agent_id: str, body: ModelChoice, request: Request) -> dict:
    task, provider, model = body.task.strip(), body.provider.strip(), body.model.strip()
    if not TASK_RE.fullmatch(task) or not PROVIDER_RE.fullmatch(provider):
        raise HTTPException(400, "not a task or a provider")
    if model and not chat.MODEL_RE.fullmatch(model):
        raise HTTPException(400, "that is not a model name")
    if task == "default" and (provider == "auto" or not model):
        raise HTTPException(400, "the default model needs a provider and a model")
    try:
        agent = await _agent(request, agent_id)
        what = "the default model" if task == "default" else f"the model for {task}"
        gate = _confirm_gate("set_model", body.confirm, f"set {what} of {agent.id} to {provider} {model}".strip(),
                             agent.id)
        if gate:
            return gate
        return view(await chat.ask(agent, "set_model", timeout=SET_SECONDS,
                                   data={"task": task, "provider": provider, "model": model}))
    except ChatError as exc:
        raise HTTPException(exc.status, exc.detail)
