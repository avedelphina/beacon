"""Message text in chat notifications: per device, off until asked, sealed for that device (backend/apns.py)."""

import base64
import json
import os
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from backend import apns, app_devices, chat, notify, store
from tests.test_app_devices import ANN, logged_in, secured  # noqa: F401 (fixture)

KEY = base64.b64encode(os.urandom(32)).decode()


class _Now:
    """threading.Thread that runs at start."""
    def __init__(self, target, args=(), daemon=True):
        self.start = lambda: target(*args)


def _open(sealed: str, thread: int) -> str:
    raw = base64.b64decode(sealed)
    return AESGCM(base64.b64decode(KEY)).decrypt(raw[:12], raw[12:], f"chat:{thread}".encode()).decode()


def _phones(client, monkeypatch):
    """Ann's two phones, the first with previews on; what each was sent."""
    store.upsert_agent(store.get_agent("annsbot").model_copy(update={
        "reach": store.get_agent("annsbot").reach.model_copy(update={"chat": True})}))
    first, second = logged_in(client, email=ANN), logged_in(client, email=ANN)
    for device, token in ((first, "a" * 64), (second, "b" * 64)):
        client.put("/api/app/devices/self/apns", json={"token": token, "env": "sandbox"}, headers=device.headers())
    sent = {}
    monkeypatch.setattr(apns, "configured", lambda: True)
    monkeypatch.setattr(apns, "deliver", lambda device, body, priority: sent.update({device["apns_token"][0]: body}))
    monkeypatch.setattr(apns, "threading", type("T", (), {"Thread": _Now}))
    return first, sent


def test_only_the_device_that_asked_gets_the_words_and_only_sealed(secured, monkeypatch):
    first, sent = _phones(secured, monkeypatch)
    assert secured.put("/api/app/devices/self/preview", json={"key": KEY}, headers=first.headers()).status_code == 200
    thread, owner, _ = chat.agent_says(store.get_agent("annsbot"), "home", "The key\nexpires  Friday.", "r1", True)
    notify.chat_message("annsbot", owner, thread)
    assert _open(sent["a"]["beacon"]["preview"], thread) == "The key expires Friday."
    assert "preview" not in sent["b"]["beacon"]
    assert "Friday" not in str(sent) and sent["a"]["aps"]["alert"] == {"title": "annsbot sent you a message"}
    assert secured.put("/api/app/devices/self/preview", json={"key": None}, headers=first.headers()).status_code == 200
    sent.clear()
    notify.chat_message("annsbot", owner, thread)
    assert "preview" not in sent["a"]["beacon"]


def test_a_streamed_answer_is_waited_for_and_not_told_once_read(secured, monkeypatch):
    first, sent = _phones(secured, monkeypatch)
    secured.put("/api/app/devices/self/preview", json={"key": KEY}, headers=first.headers())
    agent = store.get_agent("annsbot")
    thread, owner, _ = chat.agent_says(agent, "home", "Let", "r1", False)
    monkeypatch.setattr(notify.threading, "Thread", _Now)
    monkeypatch.setattr(notify.time, "sleep", lambda s: chat.agent_edits(agent, "r1", "Let me explain.", True))
    notify.chat_message("annsbot", owner, thread)
    assert _open(sent["a"]["beacon"]["preview"], thread) == "Let me explain."
    sent.clear()
    chat.agent_says(agent, "home", "And", "r2", False)
    monkeypatch.setattr(notify.time, "sleep", lambda s: chat.read(ANN, thread))
    notify.chat_message("annsbot", owner, thread)
    assert sent == {}


def test_a_preview_key_is_32_bytes_and_a_devices_own(secured):
    member = logged_in(secured, email=ANN)
    for wrong in ("short", base64.b64encode(b"x" * 16).decode(), "!" * 44):
        assert secured.put("/api/app/devices/self/preview", json={"key": wrong}, headers=member.headers()).status_code in (400, 422)
    assert secured.put("/api/app/devices/self/preview", json={"key": KEY},
                       headers={"Authorization": "Bearer mcp-secret"}).status_code == 409


def test_the_vector_the_app_opens_is_one_beacons_format_opens():
    """apps/contract/preview-v1.json: the app's tests open the same bytes (ContractTests.swift)."""
    vector = json.loads((Path(__file__).resolve().parent.parent / "apps" / "contract" / "preview-v1.json").read_text())
    for sealed in (vector["sealed"], apns.seal(vector["key"], vector["text"], vector["thread"])):
        raw = base64.b64decode(sealed)
        opened = AESGCM(base64.b64decode(vector["key"])).decrypt(raw[:12], raw[12:], f"chat:{vector['thread']}".encode())
        assert opened.decode() == vector["text"]
