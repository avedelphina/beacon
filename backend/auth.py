"""OIDC login (authorization code + PKCE) against Zitadel, gating the GUI
and API behind a session cookie. Auth is only enforced when ZITADEL_ISSUER
and ZITADEL_CLIENT_ID are both set — unset, Beacon runs open, matching the
pre-auth local-dev workflow.
"""

import base64
import hashlib
import hmac
import os
import secrets
from functools import lru_cache
from urllib.parse import urlencode, urlparse

import httpx
import jwt
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.middleware.base import BaseHTTPMiddleware

from . import links

ZITADEL_ISSUER = os.environ.get("ZITADEL_ISSUER", "").rstrip("/")
ZITADEL_CLIENT_ID = os.environ.get("ZITADEL_CLIENT_ID", "")
AUTH_ENABLED = bool(ZITADEL_ISSUER and ZITADEL_CLIENT_ID)
ALLOWED_EMAILS = frozenset(
    email.strip().casefold()
    for email in os.environ.get("BEACON_ALLOWED_EMAILS", "").split(",")
    if email.strip()
)
if AUTH_ENABLED and not ALLOWED_EMAILS:
    raise RuntimeError("BEACON_ALLOWED_EMAILS must contain at least one email when OIDC auth is enabled")


def is_allowed_email(email: object) -> bool:
    return isinstance(email, str) and email.casefold() in ALLOWED_EMAILS


def role_for_email(email: object) -> str | None:
    """"operator" for the allowlist, "member" for anyone an operator named as
    the owner of an agent, else None. Asked on every request, not only at
    login, so taking an email off the list, or changing an agent's owner, ends
    that session's access at once."""
    if is_allowed_email(email):
        return "operator"
    if isinstance(email, str):
        from . import members
        if members.owns_any(email):
            return "member"
    return None


def admit(claims: dict) -> str | None:
    """The role to give a verified OIDC login, or None to refuse it. A member's
    email is only a name an operator typed into an agent record, so the provider
    must say it checked it: without that, anyone who could register that address
    there would be that person."""
    email = claims.get("email")
    role = role_for_email(email)
    if role == "member" and claims.get("email_verified") is not True:
        return None
    return role


# The same static token the MCP server requires of its own callers doubles
# as its credential for calling *this* API — a service has no browser to
# complete a PKCE redirect with, so it can't hold a session cookie the
# normal way. Bearer <this token> on any /api/* request stands in for one.
MCP_TOKEN = os.environ.get("BEACON_MCP_TOKEN")


def is_mcp_authorization(authorization: str | None) -> bool:
    return (
        isinstance(authorization, str)
        and MCP_TOKEN is not None
        and secrets.compare_digest(authorization, f"Bearer {MCP_TOKEN}")
    )


def agent_for_authorization(authorization: str | None) -> str | None:
    """Resolve an agent's own derived mesh token without widening bearer auth."""
    if not isinstance(authorization, str) or not authorization.startswith("Bearer "):
        return None
    from . import clients, mesh, store
    presented = authorization.removeprefix("Bearer ")
    if (own := clients.resolve(presented)) is not None:
        return own  # an operator's client: its own random token, revocable (backend/clients.py)
    try:
        for agent in store.list_agents():
            if agent.reach and hmac.compare_digest(presented, mesh.token(agent.id, mesh.BEACON_PEER)):
                return agent.id
    except mesh.MissingSecret:
        return None
    return None


SESSION_SECRET = os.environ.get("BEACON_SESSION_SECRET")
if not SESSION_SECRET:
    if AUTH_ENABLED:
        raise RuntimeError("BEACON_SESSION_SECRET must be set when ZITADEL_ISSUER/ZITADEL_CLIENT_ID are configured")
    SESSION_SECRET = secrets.token_urlsafe(32)  # dev-only, ephemeral — fine since nothing enforces it

# Explicitly opt into plain HTTP only for local development.
SESSION_HTTPS_ONLY = os.environ.get("BEACON_SESSION_HTTPS_ONLY", "true").casefold() not in {"0", "false", "no"}

if not AUTH_ENABLED:
    # Loud on purpose: every /api/* route (deploy, decommission, ...) is
    # unauthenticated in this mode. Fine for local dev on loopback; a real
    # problem the moment this process is reachable from anywhere else —
    # docker-compose.yml binds 127.0.0.1 by default for exactly this reason.
    print(
        "[beacon] WARNING: ZITADEL_ISSUER/ZITADEL_CLIENT_ID not set — running with NO AUTH. "
        "Every /api/* route is open to anyone who can reach this process. "
        "Do not expose this beyond localhost without configuring auth (see .env.example).",
        flush=True,
    )

router = APIRouter()


@lru_cache(maxsize=1)
def _jwks() -> jwt.PyJWKClient:
    return jwt.PyJWKClient(f"{ZITADEL_ISSUER}/oauth/v2/keys")


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


@router.get("/auth/login")
def login(request: Request):
    verifier, challenge = _pkce_pair()
    state = secrets.token_urlsafe(24)
    # Held in the session cookie between the redirect out and the callback
    # landing — there's no user identity yet at this point to key anything
    # server-side on, so the cookie itself is the only place to put it.
    request.session["pending"] = {"verifier": verifier, "state": state}

    params = {
        "client_id": ZITADEL_CLIENT_ID,
        "redirect_uri": str(request.url_for("auth_callback")),
        "response_type": "code",
        "scope": "openid profile email",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    return RedirectResponse(f"{ZITADEL_ISSUER}/oauth/v2/authorize?{urlencode(params)}")


@router.get("/auth/callback", name="auth_callback")
def callback(request: Request, code: str = "", state: str = "", error: str = ""):
    if error:
        raise HTTPException(400, f"Zitadel returned an error: {error}")

    pending = request.session.pop("pending", None)
    if not pending or not secrets.compare_digest(pending["state"], state):
        raise HTTPException(400, "invalid or expired login state — try logging in again")

    token_resp = httpx.post(
        f"{ZITADEL_ISSUER}/oauth/v2/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": str(request.url_for("auth_callback")),
            "client_id": ZITADEL_CLIENT_ID,
            "code_verifier": pending["verifier"],
        },
        timeout=15,
    )
    if not token_resp.is_success:
        # Keep IdP response details out of the browser; they may contain
        # implementation details or sensitive diagnostics.
        print(f"[beacon] OIDC token exchange failed: {token_resp.text}", flush=True)
        raise HTTPException(400, "token exchange failed")
    tokens = token_resp.json()

    signing_key = _jwks().get_signing_key_from_jwt(tokens["id_token"])
    claims = jwt.decode(
        tokens["id_token"], signing_key.key, algorithms=["RS256"],
        audience=ZITADEL_CLIENT_ID, issuer=ZITADEL_ISSUER,
    )

    email = claims.get("email")
    if admit(claims) is None:
        raise HTTPException(403, "this Beacon instance is not configured to admit that account")

    request.session["user"] = {
        "sub": claims["sub"],
        "email": email,
        "name": claims.get("name") or claims.get("preferred_username") or claims.get("email"),
    }
    # The link that sent them to log in (backend/links.py). Checked again: only Beacon's own paths.
    wanted = request.session.pop("next", None)
    return RedirectResponse(wanted if links.fragment(wanted) else "/")


@router.post("/auth/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/", status_code=303)


def current_user(request: Request) -> dict | None:
    """The person behind this request: a device logged in through the app (set by AuthMiddleware,
    backend/app_devices.py), else the browser session's. Every "who is this" goes through here,
    so an answer from the app is recorded under the person, not as Beacon."""
    app_user = getattr(request.state, "app_user", None)
    if app_user:
        return app_user
    return request.session.get("user") if "session" in request.scope else None


def _app_user(device: dict) -> dict:
    return {"email": device["email"], "name": device["name"], "device": device["id"]}


@router.get("/auth/me")
def me(request: Request) -> dict:
    # /auth/* passes the middleware untouched, so the app's bearer is resolved here.
    from . import app_devices
    authorization = request.headers.get("authorization") or ""
    device = app_devices.resolve(authorization.removeprefix("Bearer ")) if AUTH_ENABLED else None
    user = _app_user(device) if device else request.session.get("user")
    if not user:
        raise HTTPException(401, "not logged in")
    return user | {"role": role_for_email(user.get("email"))}


def same_origin_request(request: Request) -> bool:
    """Require an Origin or Referer matching the request host for browser mutations."""
    origin = request.headers.get("origin")
    if origin:
        parsed = urlparse(origin)
        return parsed.scheme in {"http", "https"} and parsed.netloc == request.headers.get("host")
    referer = request.headers.get("referer")
    if referer:
        return urlparse(referer).netloc == request.headers.get("host")
    return False


class CSRFMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if (
            AUTH_ENABLED
            and request.method in {"POST", "PUT", "PATCH", "DELETE"}
            and (request.url.path.startswith("/api/") or request.url.path == "/auth/logout")
            and request.session.get("user")
            and not getattr(request.state, "auth_via_mcp", False)
            and not same_origin_request(request)
        ):
            return JSONResponse({"detail": "missing or invalid same-origin request marker"}, status_code=403)
        return await call_next(request)


# What installs the page as an app, served without a session: a browser fetches
# the manifest without cookies, and checks the service worker for updates on
# its own, where a redirect to the login page would fail the update. The tab
# icon is here so the login page shows it too. They are static files with
# nothing in them about the fleet.
PWA_FILES = frozenset({"/manifest.json", "/sw.js", "/icon-192.png", "/icon-512.png", "/apple-touch-icon.png", "/favicon.svg"})


class AuthMiddleware(BaseHTTPMiddleware):
    """Gates every request except /auth/*, /mesh/*, /a2a/*, /board/*, /enroll/* and /intake/* behind a logged-in
    session, or a device logged in through the app (`Bearer bk_app_…`, backend/app_devices.py).
    A member's session reaches only the few routes in backend/members.py.
    JSON API paths get a 401; anything else (the GUI) gets redirected to
    /auth/login — a plain GET to `/` shouldn't have to know it needs auth,
    it should just land on the login page.
    """

    async def dispatch(self, request: Request, call_next):
        # /mesh/*, /a2a/* and /board/* authenticate each agent with its own
        # token themselves (backend/mesh.py, mailbox.py, board_mcp.py) — a
        # session must not unlock them. /enroll/* is a single-use code that
        # a person minted (backend/onboarding.py): the host fetching it has no session.
        # /intake/* is signed per request with BEACON_INTAKE_SECRET (backend/intake.py): a forge has no session.
        if request.url.path.startswith(("/auth/", "/mesh/", "/a2a/", "/board/", "/enroll/", "/intake/")):
            return await call_next(request)
        # /healthz/tick says only whether the scheduler tick runs, for an outside monitor.
        if request.url.path in PWA_FILES or request.url.path == "/healthz/tick":
            return await call_next(request)
        if is_mcp_authorization(request.headers.get("authorization")):
            # Keep the service credential distinct from a browser-session
            # operator so CL4/CL5 endpoints can require a real human session.
            request.state.auth_via_mcp = True
            return await call_next(request)
        from . import app_devices
        authorization = request.headers.get("authorization")
        if AUTH_ENABLED and isinstance(authorization, str) and authorization.startswith("Bearer " + app_devices.PREFIX):
            # A device logged in through the app. Checked before agent tokens, which cost an
            # HMAC per agent; the prefix tells them apart.
            device = app_devices.resolve(authorization.removeprefix("Bearer "))
            if device is None:
                return JSONResponse({"detail": "this device is logged out: log in again in the app"}, status_code=401)
            request.state.app_device = device
            request.state.app_user = user = _app_user(device)
            return await self._as_person(request, call_next, user, app=True)
        agent = agent_for_authorization(authorization)
        if agent and (
            request.url.path.startswith("/api/workflows")
            or (request.url.path.startswith("/api/board/cards/") and request.url.path.endswith("/workflows"))
        ):
            from . import mesh, store
            record = store.get_agent(agent)
            if not mesh.has_board(record):
                return JSONResponse({"detail": "agent is not authorized for workflow board access"}, status_code=403)
            request.state.workflow_agent = agent
            return await call_next(request)
        if not AUTH_ENABLED:
            return await call_next(request)
        user = request.session.get("user")
        if user:
            return await self._as_person(request, call_next, user, app=False)
        return self._refuse(request)

    async def _as_person(self, request: Request, call_next, user: dict, app: bool):
        """The same rules for a browser session and an app device: the role read now, from the email."""
        role = role_for_email(user.get("email"))
        if role == "operator":
            return await call_next(request)
        if role == "member":
            from . import members
            denied = members.check(request.method, request.url.path, user["email"])
            if denied is not None:
                return JSONResponse({"detail": denied[1]}, status_code=denied[0])
            request.state.member = user["email"].casefold()
            return await call_next(request)
        if not app:
            request.session.clear()  # taken off the lists since it logged in
        # An app device stays registered: if the person is named again, it works again (until idle expiry).
        return self._refuse(request)

    @staticmethod
    def _refuse(request: Request):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": "not authenticated"}, status_code=401)
        if request.method == "GET" and links.fragment(request.url.path):
            request.session["next"] = request.url.path  # a link followed while logged out: open it after
        return RedirectResponse("/auth/login")
