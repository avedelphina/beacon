"""What Hermes waits on, passed to the owner in Beacon (backend/hermes_approvals.py): command
approvals, and the questions of its `clarify` tool.

Hermes holds a dangerous command and asks in whatever conversation it is in. Where Beacon says so
(`relay_approvals` in the poll), the same question goes to the owner, and their "once" or "deny"
settles Hermes's own wait. Whoever answers first wins. Only the gateway's approvals: a prompt in a
terminal cannot be answered from outside. Nothing here may raise into the agent or hold it up.

A question works the same way. Hermes 0.21 has no hook for it, so the tool's start (pre_tool_call) is
the sign to look for the waiting entry with Hermes's own public lookup. A question asked in a Beacon
conversation is always passed on: it puts buttons under the owner's own chat."""

import json
import logging
import threading
import time

from . import guests

logger = logging.getLogger("beacon-chat")

STEP = 2       # how often to look whether Hermes still waits
CHOICES = {"once": "approved", "deny": "denied"}  # never "session" or "always"
IDLE = 30      # how long to look for a (next) question: a clarify call may ask several in turn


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


def _session_key() -> str:
    for module in ("tools.approval_context", "tools.approval"):
        try:
            return __import__(module, fromlist=["get_current_session_key"]).get_current_session_key(default="")
        except Exception:
            continue
    return ""


class Questions:
    def __init__(self, post):
        self.post = post  # post(event dict), blocking
        self.on = False   # other conversations too: Beacon's word, from the last poll
        self.pending: dict[str, tuple[list, bool]] = {}  # clarify id -> (Hermes's own options, multi)
        self.answered: set[str] = set()
        self.watching: dict[str, float] = {}  # session key -> look until
        self.lock = threading.Lock()

    def asked(self, tool_name: str = "", **_) -> None:
        """Hermes's pre_tool_call hook: returns nothing, so it neither blocks nor changes the call."""
        try:
            if tool_name != "clarify":
                return
            key = _session_key()
            if not key:
                return
            platform, who = _where(key)
            if not (self.on or platform == "beacon"):
                return
            chat = ""
            if platform == "beacon":
                from gateway.session_context import get_session_env
                chat = get_session_env("HERMES_SESSION_CHAT_ID", "") or ""
            if guests.is_guest(chat) and not guests.HELP.helping(chat):
                return  # the call is refused (guests.guard): nothing waits on anyone
            with self.lock:
                running = key in self.watching
                self.watching[key] = time.monotonic() + IDLE
            if not running:
                threading.Thread(target=self._watch, args=(key, {"platform": platform, "asked_by": who, "chat": chat}),
                                 name="beacon-chat-question", daemon=True).start()
        except Exception as exc:
            logger.debug("beacon-chat: question not passed on: %s", exc)

    def _entry(self, session_key: str):
        from tools.clarify_gateway import get_pending_for_session
        entry = get_pending_for_session(session_key, include_choice_prompts=True)
        return None if entry is None or entry.event.is_set() else entry

    def _watch(self, session_key: str, where: dict) -> None:
        seen = set()
        try:
            while time.monotonic() < self.watching.get(session_key, 0):
                entry = self._entry(session_key)
                if entry is None or entry.clarify_id in seen:
                    time.sleep(STEP / 4)
                    continue
                seen.add(entry.clarify_id)
                self._relay(session_key, entry, where)
                self.watching[session_key] = time.monotonic() + IDLE
        except Exception as exc:
            logger.debug("beacon-chat: question not followed: %s", exc)
        finally:
            with self.lock:
                self.watching.pop(session_key, None)

    def _relay(self, session_key: str, entry, where: dict) -> None:
        """Tell Beacon of one question, wait until Hermes no longer waits, then say how it ended."""
        choices = list(entry.choices or [])
        question, options = shown(entry.question), [shown(str(c)) for c in choices]
        if not question or not all(options):
            return
        try:
            from tools.clarify_gateway import get_clarify_timeout
            seconds = float(get_clarify_timeout())
        except Exception:
            seconds = 90.0
        seconds = seconds if seconds > 0 else 24 * 3600  # unlimited
        cid, started = entry.clarify_id, time.monotonic()
        multi = bool(getattr(entry, "multi_select", False))
        self.pending[cid] = (choices, multi)
        try:
            self.post({"type": "question", "remote_id": cid, "text": question,
                       "data": {**where, "choices": options or None, "multi": multi, "seconds": seconds}})
            while (waiting := self._entry(session_key)) is not None and waiting.clarify_id == cid:
                time.sleep(STEP)
            late = time.monotonic() - started >= seconds - STEP
            outcome = "answered" if cid in self.answered else "expired" if late else "elsewhere"
            self.post({"type": "approval_settled", "remote_id": cid, "text": outcome})
        finally:
            self.pending.pop(cid, None)
            self.answered.discard(cid)

    def answer(self, given: dict) -> None:
        """What the owner chose, from the poll: option numbers, own words, or skip."""
        cid = given.get("request_id", "")
        known = self.pending.get(cid)
        try:
            from tools import clarify_gateway
            value = None
            if known:
                choices, multi = known
                if given.get("skip"):
                    # 0.23 has a mark for it; an older one is told the word.
                    value = getattr(clarify_gateway, "SKIPPED", "skip")
                elif given.get("text"):
                    value = str(given["text"])
                else:
                    picked = [choices[i] for i in given.get("picked") or [] if 0 <= i < len(choices)]
                    if picked:
                        value = json.dumps(picked, ensure_ascii=False) if multi else picked[0]
            if value is not None:
                self.answered.add(cid)  # before: the watcher looks as soon as it is gone
                if clarify_gateway.resolve_gateway_clarify(cid, value):
                    return
                self.answered.discard(cid)
            else:
                self.post({"type": "approval_settled", "remote_id": cid, "text": "elsewhere"})
        except Exception as exc:
            self.answered.discard(cid)
            logger.warning("beacon-chat: could not answer a question: %s", exc)
