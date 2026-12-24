"""What more than one router needs: the confirm gate, the request models and helpers they share."""

import logging
from pathlib import Path
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from .. import audit, auth, mesh, store, yolo
from ..clearances import CLEARANCE_LABELS, requires_confirm, clearance_for

logger = logging.getLogger("beacon")


VERSION = "0.72.0"


def _app_unverified(request: Request) -> bool:
    """An app device's request without its Face ID signature: a person up to CL3, not at CL4/CL5."""
    return bool(getattr(request.state, "app_device", None)) and not getattr(request.state, "app_verified", False)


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


def _error_handler(status_code: int):
    def handler(_request, exc: Exception) -> JSONResponse:
        return JSONResponse(status_code=status_code, content={"detail": str(exc)})
    return handler


def _member(request: Request) -> str | None:
    """The email of the member making this request, None for anyone else.
    Set by the auth middleware, which let only a member's few routes through."""
    return getattr(request.state, "member", None)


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


def _board_author(request: Request) -> str:
    """Who is changing the board from the UI or REST: the logged-in person,
    else "beacon" (MCP bearer, or open mode). Agents use /board/mcp."""
    user = auth.current_user(request)
    return (user or {}).get("email") or mesh.BEACON_PEER


def _refuse_mcp_secrets(request: Request) -> None:
    if getattr(request.state, "auth_via_mcp", False):
        raise HTTPException(403, "secrets need a human browser session; MCP callers cannot see them")


FRONTEND_DIR = Path(__file__).resolve().parent.parent.parent / "frontend"
