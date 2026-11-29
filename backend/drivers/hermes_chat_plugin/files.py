"""Files between the agent and its owner (Beacon: backend/chat.py).

The agent's: Hermes asks the adapter to send a file it was told about, which it does for any file
path an answer mentions. Nothing is uploaded then: the plugin notes the file as offered and tells
Beacon its name and size. Only when the owner asks is it read, after Hermes's own delivery check
once more, and only a file that was offered can be asked for.

The owner's: fetched from Beacon and put in Hermes's media cache, as any platform's attachment is."""

import json
import logging
import os
import threading
import time
import uuid
from pathlib import Path

from gateway.platforms import base as hermes

logger = logging.getLogger("beacon-chat")

MAX_BYTES = 10 * 1024 * 1024
KEPT = 500  # offers remembered
IMAGES = {".jpg", ".jpeg", ".png", ".gif", ".webp"}


class Refused(Exception):
    pass


def _home() -> Path:
    try:
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home())
    except ImportError:
        return Path(os.environ.get("HERMES_HOME") or "~/.hermes").expanduser()


class Offers:
    """What was offered, kept across restarts: {offer id: {path, at}}."""

    def __init__(self):
        self.lock = threading.Lock()

    def _path(self) -> Path:
        return _home() / "beacon-chat-offers.json"

    def _load(self) -> dict:
        try:
            return json.loads(self._path().read_text())
        except (OSError, ValueError):
            return {}

    def add(self, path: str) -> str:
        with self.lock:
            offers = self._load()
            offer = uuid.uuid4().hex
            offers[offer] = {"path": path, "at": time.time()}
            kept = dict(sorted(offers.items(), key=lambda item: item[1]["at"])[-KEPT:])
            target = self._path()
            target.touch(mode=0o600)
            target.write_text(json.dumps(kept))
            return offer

    def path(self, offer: str) -> str | None:
        with self.lock:
            return (self._load().get(offer) or {}).get("path")


OFFERS = Offers()


def checked(path: str) -> str:
    """The file's real path if Hermes would still deliver it, else Refused."""
    safe = hermes.BasePlatformAdapter.validate_media_delivery_path(path)
    if not safe:
        raise Refused("this file can no longer be sent: it is gone, or Hermes does not allow it")
    return safe


def offer(file_path: str, name: str | None = None) -> dict:
    safe = checked(file_path)
    return {"offer": OFFERS.add(safe), "name": name or os.path.basename(safe), "size": os.path.getsize(safe)}


def read(offer_id: str) -> bytes:
    path = OFFERS.path(offer_id)
    if path is None:
        raise Refused("the agent no longer knows this file")
    with open(checked(path), "rb") as handle:
        data = handle.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise Refused("the file is larger than 10 MB")
    return data


async def keep(data: bytes, name: str) -> str:
    """The owner's file in Hermes's cache; its path."""
    extension = os.path.splitext(name)[1].lower()
    if extension in IMAGES:
        try:
            return await hermes.cache_image_from_bytes_async(data, extension)
        except ValueError:  # named like a picture, is not one
            pass
    return await hermes.cache_document_from_bytes_async(data, name)
