"""Hermes's command approvals, passed to the owner in Beacon (backend/hermes_approvals.py).

Hermes holds a dangerous command and asks in whatever conversation it is in. Where Beacon says so
(`relay_approvals` in the poll), the same question goes to the owner, and their "once" or "deny"
settles Hermes's own wait. Whoever answers first wins. Only the gateway's approvals: a prompt in a
terminal cannot be answered from outside. Nothing here may raise into the agent or hold it up."""

import logging
import threading
import time

logger = logging.getLogger("beacon-chat")

STEP = 2       # how often to look whether Hermes still waits
CHOICES = {"once": "approved", "deny": "denied"}  # never "session" or "always"


def shown(command: str) -> str | None:
    """The command with secrets taken out; None where this Hermes cannot, and then it is not sent."""
    try:
        from agent import redact
        make = getattr(redact, "redact_approval_display", None) or redact.redact_sensitive_text
        return make(command, force=True)
    except Exception:
        return None


def _where(session_key: str) -> tuple[str, str]:
    """(platform, who or which chat) of the conversation that asks."""
    try:
        from gateway.session_context import get_session_env
        platform = get_session_env("HERMES_SESSION_PLATFORM", "") or ""
        who = get_session_env("HERMES_SESSION_USER_NAME", "") or get_session_env("HERMES_SESSION_CHAT_NAME", "") or ""
    except Exception:
        platform, who = "", ""
    if not platform:  # "agent:main:<platform>:..."
        parts = session_key.split(":")
        platform = parts[2] if len(parts) > 2 else ""
    return platform, who


def _timeout() -> float:
    for module in ("tools.approval_context", "tools.approval"):
        try:
            return float(__import__(module, fromlist=["_get_approval_timeout"])._get_approval_timeout())
        except Exception:
            continue
    return 300.0


class Approvals:
    def __init__(self, post):
        self.post = post  # post(event dict), blocking
        self.on = False   # Beacon's word, from the last poll
        self.pending: dict[str, str] = {}  # request id -> session key
        self.answered: dict[str, str] = {}
        self.lock = threading.Lock()

    def asked(self, command: str = "", description: str = "", session_key: str = "", surface: str = "", **_) -> None:
        """Hermes's pre_approval_request hook: it only listens; Hermes goes on to ask as usual."""
        try:
            if not self.on or surface != "gateway" or not session_key:
                return
            from tools.approval import list_gateway_approvals
            # The hook does not say which wait this is; it is already queued, with its id.
            entry = next((e for e in reversed(list_gateway_approvals(session_key)) if e.get("command") == command), None)
            request_id = (entry or {}).get("request_id")
            text = shown(command) if request_id else None
            if not text:
                return
            platform, who = _where(session_key)
            seconds = _timeout()
            with self.lock:
                if request_id in self.pending:
                    return  # an identical command waiting on the same answer
                self.pending[request_id] = session_key
            event = {"type": "approval", "remote_id": request_id, "text": text,
                     "data": {"reason": shown(description) or "", "platform": platform, "asked_by": who,
                              "seconds": seconds}}
            threading.Thread(target=self._watch, args=(request_id, session_key, event, seconds),
                             name="beacon-chat-approval", daemon=True).start()
        except Exception as exc:
            logger.debug("beacon-chat: approval not passed on: %s", exc)

    def answer(self, request_id: str, choice: str) -> None:
        """What the owner chose, from the poll."""
        with self.lock:
            session_key = self.pending.get(request_id)
        if session_key is None or choice not in CHOICES:
            self._tell(request_id, "elsewhere")  # settled already, or the gateway restarted since
            return
        try:
            from tools.approval import resolve_gateway_approval
            self.answered[request_id] = CHOICES[choice]  # before: the watcher looks as soon as it is gone
            if not resolve_gateway_approval(session_key, choice, request_id=request_id):
                self.answered[request_id] = "elsewhere"
        except Exception as exc:
            self.answered.pop(request_id, None)
            logger.warning("beacon-chat: could not answer an approval: %s", exc)

    def _watch(self, request_id: str, session_key: str, event: dict, seconds: float) -> None:
        """Tell Beacon, wait until Hermes no longer waits, then say how it ended."""
        started = time.monotonic()
        try:
            self.post(event)
            from tools.approval import list_gateway_approvals
            while any(e.get("request_id") == request_id for e in list_gateway_approvals(session_key)):
                time.sleep(STEP)
            late = time.monotonic() - started >= seconds - STEP
            self._tell(request_id, self.answered.get(request_id) or ("expired" if late else "elsewhere"))
        except Exception as exc:
            logger.debug("beacon-chat: approval not followed: %s", exc)
        finally:
            with self.lock:
                self.pending.pop(request_id, None)
            self.answered.pop(request_id, None)

    def _tell(self, request_id: str, outcome: str) -> None:
        try:
            self.post({"type": "approval_settled", "remote_id": request_id, "text": outcome})
        except Exception as exc:
            logger.debug("beacon-chat: approval outcome not sent: %s", exc)
