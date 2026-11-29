"""What the agent is doing while it works on a chat message, as one foldable entry.

Hermes's own tool lines arrive as ordinary messages, which nothing can tell apart from what the
agent says, so the host sync turns them off for this platform and this module reports tool calls
through Hermes's plugin hook instead, marked as activity. It must never slow or stop a tool: the
hook only queues, and one thread posts in order. Nothing here may raise into the agent."""

import logging
import queue
import threading
import uuid

logger = logging.getLogger("beacon-chat")

PREVIEW = 80
STEPS = 100
# Arguments that say what a call is about, first one found.
ABOUT = ("command", "query", "path", "file_path", "url", "pattern", "name", "agent", "title", "goal")


def redact(text: str) -> str:
    try:
        from agent.redact import redact_sensitive_text
        return redact_sensitive_text(text)
    except Exception:  # a Hermes without it: show the tool's name only
        return ""


def describe(tool_name: str, args) -> str:
    about = ""
    if isinstance(args, dict):
        about = next((str(args[k]) for k in ABOUT if isinstance(args.get(k), str) and args[k].strip()), "")
    lines = about.strip().splitlines()
    first = redact(lines[0]) if lines else ""
    if len(first) > PREVIEW or len(lines) > 1:
        first = first[:PREVIEW - 1] + "…"
    return f"{tool_name} · {first}" if first else tool_name


class Activity:
    """The open entry of each chat: a new one starts after the agent has said something."""

    def __init__(self, post):
        self.post = post  # post(event dict), blocking
        self.open: dict[str, dict] = {}
        self.lock = threading.Lock()
        self.queue: queue.Queue = queue.Queue(maxsize=500)
        self.worker = None

    def step(self, chat: str, line: str) -> None:
        with self.lock:
            entry = self.open.get(chat)
            first = entry is None
            if first:
                entry = self.open[chat] = {"id": uuid.uuid4().hex, "steps": []}
            if len(entry["steps"]) >= STEPS:
                return
            entry["steps"].append(line)
            event = {"type": "message" if first else "edit", "kind": "activity", "chat": chat,
                     "remote_id": entry["id"], "text": "\n".join(entry["steps"]), "final": False}
        self._send(event)

    def close(self, chat: str) -> None:
        with self.lock:
            entry = self.open.pop(chat, None)
            if entry is None:
                return
            event = {"type": "edit", "kind": "activity", "chat": chat, "remote_id": entry["id"],
                     "text": "\n".join(entry["steps"]), "final": True}
        self._send(event)

    def _send(self, event: dict) -> None:
        if self.worker is None or not self.worker.is_alive():
            self.worker = threading.Thread(target=self._run, name="beacon-chat-activity", daemon=True)
            self.worker.start()
        try:
            self.queue.put_nowait(event)
        except queue.Full:
            pass  # Beacon is away: losing a progress line is nothing

    def _run(self) -> None:
        while True:
            event = self.queue.get()
            try:
                self.post(event)
            except Exception as exc:
                logger.debug("beacon-chat: activity not sent: %s", exc)
            finally:
                self.queue.task_done()


def current_chat() -> str | None:
    """The Beacon chat this tool call works for, from the gateway's own session variables; None for
    any other platform, the command line or a scheduled job."""
    try:
        from gateway.session_context import get_session_env
        if get_session_env("HERMES_SESSION_PLATFORM", "") != "beacon":
            return None
        return get_session_env("HERMES_SESSION_CHAT_ID", "") or None
    except Exception:
        return None
