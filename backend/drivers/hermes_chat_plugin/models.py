"""The agent's models, picked by its owner in Beacon (backend/chat.py: requests "models" and "set_model").

Everything goes through Hermes's own code. The list is what Hermes's own pickers show
(hermes_cli.inventory): the providers this profile holds a key or a login for, each with its curated
models, read from the disk cache so that a provider that hangs holds up nothing. A choice is saved the
way `/model --global` and `hermes model` save one, so that a route's old endpoint and key go with it;
a plain `config set model.provider` would leave them behind. Some of these are Hermes's private
functions: a Hermes that moved them answers with an error, and chat goes on.

Only the fields named here leave the host: a row of a custom endpoint also carries its key.
"""

import re

DEFAULT = "default"     # the main model; every other task is an auxiliary one (or delegation)
MAX_MODELS = 300
MAX_PROVIDERS = 60
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@/+-]{0,199}$")
NOT_FOR_TASKS = {"moa"}  # Hermes unwraps it to its aggregator for a task: a choice silently rewritten


class Refused(Exception):
    """Said to the owner as it is."""


def _one_profile() -> None:
    """Where one gateway serves several profiles, whose config this would be is not clear: refused."""
    try:
        from agent.secret_scope import is_multiplex_active
    except ImportError:
        return
    if is_multiplex_active():
        raise Refused("this gateway serves several profiles: pick the model on the host")


def _text(value, limit: int = 200) -> str:
    return str(value or "").strip()[:limit]


def _model_ids(models) -> list:
    out = []
    for model in models or []:
        name = model if isinstance(model, str) else (model.get("id") or model.get("name")) if isinstance(model, dict) else None
        if isinstance(name, str) and name.strip():
            out.append(name.strip()[:200])
    return out[:MAX_MODELS]


def _tasks() -> list:
    """(key, name, about) of every task with a model of its own, as `hermes model` lists them."""
    from hermes_cli.main_provider_setup import (
        _DELEGATION_TASK_DESC, _DELEGATION_TASK_KEY, _DELEGATION_TASK_NAME, _all_aux_tasks)
    return [*_all_aux_tasks(), (_DELEGATION_TASK_KEY, _DELEGATION_TASK_NAME, _DELEGATION_TASK_DESC)]


def catalog() -> dict:
    _one_profile()
    from hermes_cli.config import load_config
    from hermes_cli.inventory import build_models_payload, load_picker_context
    from hermes_cli.main_provider_setup import _aux_task_cfg

    config = load_config()
    context = load_picker_context(config=config)
    rows = build_models_payload(context, for_picker=True, probe_custom_providers=False,
                                non_blocking_catalogs=True, max_models=MAX_MODELS)["providers"]
    providers = [{
        "slug": _text(row.get("slug"), 100), "name": _text(row.get("name") or row.get("slug"), 100),
        "models": _model_ids(row.get("models")), "total": int(row.get("total_models") or 0),
        "login": bool(row.get("reauth_required")), "tasks": row.get("slug") not in NOT_FOR_TASKS,
    } for row in rows[:MAX_PROVIDERS] if row.get("slug")]
    tasks = []
    for key, name, about in _tasks():
        chosen = _aux_task_cfg(config, key)
        tasks.append({"task": _text(key, 64), "name": _text(name, 100), "about": _text(about),
                      "provider": _text(chosen.get("provider"), 100) or "auto", "model": _text(chosen.get("model")),
                      "custom": bool(_text(chosen.get("base_url")))})
    return {"provider": _text(context.current_provider, 100), "model": _text(context.current_model),
            "providers": providers, "tasks": tasks}


def choose(data: dict) -> dict:
    """Save one choice: the main model, or one task's. Answers with the catalog as it is now."""
    _one_profile()
    task, provider, model = _text(data.get("task"), 64), _text(data.get("provider"), 100), _text(data.get("model"))
    if model and not MODEL_RE.fullmatch(model):
        raise Refused("that is not a model name")
    known = {row["slug"] for row in catalog()["providers"]}
    warning = ""
    if task == DEFAULT:
        if provider not in known or not model:
            raise Refused("pick a provider this agent holds a key or a login for, and a model")
        from hermes_cli.inventory import load_picker_context
        from hermes_cli.model_switch import persist_model_selection, switch_model

        context = load_picker_context()
        result = switch_model(model, context.current_provider, context.current_model, context.current_base_url,
                              is_global=True, explicit_provider=provider, user_providers=context.user_providers,
                              custom_providers=context.custom_providers)
        if not result.success:
            raise Refused(_text(result.error_message, 300) or "Hermes would not switch to that model")
        persist_model_selection(result)
        warning = _text(result.warning_message, 300)
    else:
        if task not in {key for key, _, _ in _tasks()}:
            raise Refused("this Hermes has no such task")
        if provider != "auto" and (provider not in known or provider in NOT_FOR_TASKS):
            raise Refused("pick a provider this agent holds a key or a login for, or auto")
        from hermes_cli.main_provider_setup import _save_aux_choice
        _save_aux_choice(task, provider=provider, model="" if provider == "auto" else model)
    return {**catalog(), "warning": warning}
