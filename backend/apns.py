"""Notifications to the native app through Apple's push service (APNs), next to Web Push (backend/push.py).

Why APNs and not only Web Push: a notification sent by APNs can carry actions (Approve, Reject) that
work from the lock screen, and the app decides what a tap opens. Safari's Web Push can do neither.

The same rule as Web Push: a notification holds only the notice's subject ("alpha needs your answer"),
never an agent's words, because whoever holds the phone reads its lock screen. What a request is about
travels as ids (`beacon` in the payload); the app fetches the rest after the person unlocks it.

One exception, chosen per device and only for chat: a device that made a preview key gets the start of
the message sealed with it (`beacon.preview`), which the app's notification extension opens on the
phone. Apple carries bytes it cannot read, and iOS's own "Show Previews" setting decides whether a
locked screen shows them.

Apple issues the signing key (a .p8 file), so unlike the VAPID key it cannot be derived from
BEACON_A2A_SECRET: four settings name it, and without all four Beacon sends no APNs and the app works
without notifications. Token auth (an ES256 JWT, pyjwt already installed) over HTTP/2, which APNs
requires: `httpx[http2]` brings `h2`.
"""

import base64
import logging
import os
import threading
import time
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

import httpx
import jwt
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import app_devices

logger = logging.getLogger("beacon")

KEY_FILE = os.environ.get("BEACON_APNS_KEY_FILE", "")
KEY_ID = os.environ.get("BEACON_APNS_KEY_ID", "")
TEAM_ID = os.environ.get("BEACON_APNS_TEAM_ID", "")
TOPIC = os.environ.get("BEACON_APNS_TOPIC", "")  # the app's bundle id
HOSTS = {"production": "api.push.apple.com", "sandbox": "api.sandbox.push.apple.com"}
TTL_SECONDS = 24 * 3600  # as for Web Push: a notice nobody could receive for a day is old news
# Apple refuses a provider token older than an hour and one renewed more often than every 20 minutes.
TOKEN_RENEW_SECONDS = 40 * 60
GONE = {"BadDeviceToken", "Unregistered", "DeviceTokenNotForTopic"}  # the token will never work again

_token: tuple[str, float] | None = None
_token_lock = threading.Lock()


def configured() -> bool:
    return bool(KEY_FILE and KEY_ID and TEAM_ID and TOPIC)


def _provider_token() -> str:
    global _token
    with _token_lock:
        if _token is None or time.time() - _token[1] > TOKEN_RENEW_SECONDS:
            now = time.time()
            key = Path(KEY_FILE).read_text()
            _token = (jwt.encode({"iss": TEAM_ID, "iat": int(now)}, key, algorithm="ES256",
                                 headers={"kid": KEY_ID}), now)
        return _token[0]


@lru_cache(maxsize=1)
def _client() -> httpx.Client:
    # One connection reused for every notice: APNs wants long-lived HTTP/2 connections, not one per push.
    return httpx.Client(http2=True, timeout=10)


def category(about: dict | None) -> str | None:
    """Which set of actions the notification shows (the app registers the same names).
    CL4/CL5 open the app, where Face ID signs the answer: a lock-screen action cannot ask for Face ID.
    Approvals and reviews up to CL3 can be answered from the lock screen. Other requests need words
    or a choice, so they open the app. CHAT has no actions: it keeps the title on a locked screen.
    HERMES (a command Hermes holds) can be denied from the lock screen; approving takes Face ID, so
    it opens the app. HERMES_Q (a question of its clarify tool) only opens it: options differ each time."""
    if about and about.get("question") is not None:
        return "HERMES_Q"
    if about and about.get("approval") is not None:
        return "HERMES"
    if about and about.get("thread") is not None:
        return "CHAT"
    if not about or about.get("workflow") is None:
        return None
    if about.get("clearance", 0) >= 4:
        return "WF_HUMAN"
    return "WF_APPROVE" if about.get("kind") in ("approval", "review") else "WF_OPEN"


def sound_kind(urgent: bool, about: dict | None) -> str | None:
    """Which of a device's chosen tones a notice takes (app_devices.Sounds); None: the system's."""
    if about and about.get("thread") is not None:
        return "chat"
    if urgent:
        return "urgent"
    return "requests" if about and about.get("workflow") is not None else None


def payload(subject: str, urgent: bool = False, about: dict | None = None, sounds: dict | None = None,
            badge: int | None = None) -> dict:
    cat = category(about)
    aps: dict = {"alert": {"title": subject}}
    tone = (sounds or {}).get(sound_kind(urgent, about), "default")
    if tone != "none":  # a file in the app's bundle, or "default"
        aps["sound"] = tone if tone == "default" else f"{tone}.wav"
    if badge is not None:
        aps["badge"] = badge  # how many things wait on this person; the app sets it again when opened
    if cat:
        aps["category"] = cat
        # Time Sensitive breaks through Focus: for what needs a person now, not for every notice.
        aps["interruption-level"] = "time-sensitive" if urgent or cat in ("WF_HUMAN", "HERMES", "HERMES_Q") else "active"
    if about and about.get("card") is not None:
        aps["thread-id"] = f"card-{about['card']}"
    if cat == "CHAT":
        aps["thread-id"] = f"chat-{about['thread']}"
        aps["mutable-content"] = 1  # the app's extension adds the agent's name and picture, and any preview
    body = {"aps": aps}
    if about:
        body["beacon"] = {k: about[k] for k in ("workflow", "clearance", "kind", "card", "cards", "agent", "project", "thread", "from", "approval", "question")
                          if about.get(k) is not None}
    return body


def seal(key: str, text: str, thread: int) -> str:
    """AES-256-GCM, base64 of nonce, ciphertext and tag (CryptoKit's `combined`), tied to its conversation."""
    nonce = os.urandom(12)
    return base64.b64encode(nonce + AESGCM(base64.b64decode(key)).encrypt(nonce, text.encode(), f"chat:{thread}".encode())).decode()


def deliver(device: dict, body: dict, priority: int) -> int | str:
    """Send one notice now. APNs's HTTP status, or the error text."""
    # A held command is refused after minutes: telling of it tomorrow helps nobody.
    # (A question is skipped after an hour at the latest, by Hermes's default.)
    about = body.get("beacon") or {}
    ttl = 300 if about.get("approval") is not None else 3600 if about.get("question") is not None else TTL_SECONDS
    global _token
    host = HOSTS.get(device["apns_env"], HOSTS["production"])
    try:
        response = _client().post(f"https://{host}/3/device/{device['apns_token']}", json=body, headers={
            "authorization": f"bearer {_provider_token()}", "apns-topic": TOPIC, "apns-push-type": "alert",
            "apns-priority": str(priority), "apns-expiration": str(int(time.time()) + ttl)})
    except (httpx.HTTPError, OSError, ValueError) as exc:  # OSError: the key file; ValueError: a key that is not one
        logger.warning("APNs notice to device %s not sent: %s", device["id"], exc)
        return str(exc)
    if response.is_success:
        return response.status_code
    try:
        reason = response.json().get("reason", "")
    except ValueError:
        reason = ""
    if response.status_code == 410 or reason in GONE:
        app_devices.drop_apns(device["apns_token"])
    elif reason == "ExpiredProviderToken":
        with _token_lock:
            _token = None  # renewed on the next notice
    logger.warning("APNs refused a notice to device %s: %s %s", device["id"], response.status_code, reason)
    return response.status_code


def send(people: set[str], subject: str, urgent: bool = False, about: dict | None = None,
         badge: Callable[[str], int] | None = None, preview: str | None = None) -> None:
    """Every app device these people have, in the background, as push.send does for browsers."""
    if not people or not configured():
        return
    devices = app_devices.apns_targets(people)
    if not devices:
        return
    # 10 = now; 5 = when it suits the phone's power. A request waiting on someone should not wait more.
    priority = 10 if urgent or category(about) else 5
    def run() -> None:
        counts: dict[str, int | None] = {}
        for d in devices:
            email = d["email"]
            if email not in counts:
                try:
                    counts[email] = badge(email) if badge else None
                except Exception:  # a notice matters more than its number
                    logger.exception("could not count what waits on someone")
                    counts[email] = None
            # Built per device: each has its own choice of tones.
            body = payload(subject, urgent, about, d.get("sounds"), counts[email])
            if preview and d.get("preview_key") and about and about.get("thread") is not None:
                body["beacon"]["preview"] = seal(d["preview_key"], preview, about["thread"])
            deliver(d, body, priority)

    threading.Thread(target=run, daemon=True).start()
