import asyncio
import contextlib
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.sessions import SessionMiddleware
from . import agent_models, app_devices, audit, auth, availability, bus, chat, fleet, hermes_approvals, mesh, notify, policy, profiles, projects, store, workflow, workhours, yolo
from .board_mcp import board_app
from .drivers import NoSSH
from .schemas import SecretError
from .clearances import CLEARANCE_LABELS, CAPABILITY_CLEARANCES
from .routes.support import (FRONTEND_DIR, VERSION, _error_handler, logger)
from .routes import access, agent_ops, comms, records, work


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


app = FastAPI(title="Beacon", version=VERSION, lifespan=lifespan, dependencies=[Depends(_record_actor), Depends(_check_app_signature)])


app.include_router(auth.router)


app.include_router(app_devices.router)


app.include_router(chat.router)
app.include_router(agent_models.router)


app.include_router(profiles.router)


app.include_router(hermes_approvals.router)


app.include_router(yolo.router)
app.include_router(records.router)
app.include_router(access.router)
app.include_router(agent_ops.router)
app.include_router(work.router)
app.include_router(comms.router)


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


app.mount("/board", board_app)


app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
