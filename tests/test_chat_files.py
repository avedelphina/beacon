"""Files in chat (backend/chat.py): the owner's wait on disk until the agent takes them; the agent's
stay on its host until the owner asks."""

import time

import pytest

from backend import chat, opstore
from tests.test_app_devices import ANN, TOM, logged_in, secured  # noqa: F401 (fixtures)
from tests.test_chat import MCP, agent_headers, browser, chatting, messages, post, pull  # noqa: F401


def upload(client, data=b"hello", name="notes.txt", email=TOM, agent="tombot", thread=None, text=""):
    params = {"agent": agent, "name": name, "text": text} | ({"thread": thread} if thread else {})
    return client.post("/api/chat/files", params=params, content=data, headers=browser(client, email))


def kept():
    folder = opstore.STATE_DIR / "chat-files"
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


def take(client, message_id, agent="tombot"):
    return client.get(f"/mesh/{agent}/chat/file/{message_id}", headers=agent_headers(agent))


def test_the_owners_file_waits_for_the_agent_and_is_gone_once_taken(chatting):
    thread = upload(chatting, b"\x00\x01binary", name="../../etc/Report Q3.pdf", text="Read this").json()
    assert thread["title"] == "Read this" and thread["last"] == "File: Report Q3.pdf"
    [queued] = pull(chatting)
    assert queued["file"] == {"name": "Report Q3.pdf", "size": 8, "mime": "application/pdf"} and queued["text"] == "Read this"
    assert kept() == [str(queued["id"])]
    assert (opstore.STATE_DIR / "chat-files" / str(queued["id"])).stat().st_mode & 0o077 == 0
    assert take(chatting, queued["id"]).content == b"\x00\x01binary"
    post(chatting, type="receipt", ids=[queued["id"]])
    assert kept() == [] and take(chatting, queued["id"]).status_code == 404
    [sent] = messages(chatting, thread["id"])["messages"]
    assert sent["kind"] == "file" and sent["state"] == "delivered" and sent["file"]["name"] == "Report Q3.pdf"


def test_only_the_agent_it_is_for_takes_it(chatting):
    upload(chatting)
    [queued] = pull(chatting)
    assert take(chatting, queued["id"], agent="annsbot").status_code == 404
    assert chatting.get(f"/mesh/tombot/chat/file/{queued['id']}", headers=agent_headers("annsbot")).status_code == 401
    assert chatting.get(f"/mesh/tombot/chat/file/{queued['id']}", headers=browser(chatting, TOM)).status_code == 401


@pytest.mark.parametrize("how", ["cancel", "expire", "delete the thread"])
def test_a_file_nobody_will_take_is_deleted(chatting, how):
    thread = upload(chatting).json()
    [queued] = pull(chatting)
    tom = browser(chatting, TOM)
    if how == "cancel":
        chatting.delete(f"/api/chat/messages/{queued['id']}", headers=tom)
    elif how == "expire":
        with opstore.connect() as db:
            db.execute("UPDATE chat_messages SET expires_at = ?", (time.time() - 1,))
        chat.purge()
    else:
        chatting.delete(f"/api/chat/threads/{thread['id']}", headers=tom)
    assert kept() == []


def test_what_is_refused(chatting, monkeypatch):
    monkeypatch.setattr(chat, "MAX_FILE", 10)
    assert upload(chatting, b"x" * 11).status_code == 413
    assert upload(chatting, b"").status_code == 400
    assert upload(chatting, text="/approve").status_code == 400
    assert upload(chatting, agent="annsbot").status_code == 404
    assert chatting.post("/api/chat/files", params={"agent": "tombot", "name": "a"}, content=b"x", headers=MCP).status_code == 403
    assert kept() == []


def test_an_app_device_needs_the_grant_for_files_too(chatting):
    device = logged_in(chatting)
    refused = chatting.post("/api/chat/files", params={"agent": "tombot", "name": "a"}, content=b"x", headers=device.headers())
    assert refused.status_code == 423


def test_names_are_only_names():
    assert chat.clean_name("/etc/passwd") == "passwd" and chat.clean_name("a\\b\\c.txt") == "c.txt"
    assert chat.clean_name("..") == "file" and chat.clean_name("x\r\ny.txt") == "xy.txt"
    long = chat.clean_name("n" * 300 + ".tar.gz")
    assert len(long) <= 120 and long.endswith(".gz")


def offered(client, thread=None):
    post(client, type="message", kind="file", chat=f"t{thread}" if thread else "home", text="/home/x/../secret report.pdf",
         remote_id="f1", offer="abc123", size=2048)
    [home] = client.get("/api/chat/threads", headers=browser(client, TOM)).json()
    return home, messages(client, home["id"])["messages"][-1]


def test_an_agents_file_is_only_a_name_until_the_owner_asks(chatting, monkeypatch):
    home, message = offered(chatting)
    assert message["file"] == {"name": "secret report.pdf", "size": 2048, "mime": "application/pdf"}  # no path, no offer id
    assert home["unread"] == 1 and home["last"] == "File: secret report.pdf" and kept() == [] and len(chatting.told) == 1

    real = chat.asyncio.sleep

    async def agent_answers(seconds):
        for request in chatting.get("/mesh/tombot/chat", headers=agent_headers("tombot")).json()["requests"]:
            assert (request["kind"], request["session"]) == ("file", "abc123")
            chatting.post(f"/mesh/tombot/chat/file/{request['id']}", content=b"PDF!", headers=agent_headers("tombot"))
        await real(0)

    monkeypatch.setattr(chat.asyncio, "sleep", agent_answers)
    got = chatting.get(f"/api/chat/messages/{message['id']}/file", headers=browser(chatting, TOM))
    assert got.content == b"PDF!" and got.headers["content-disposition"].startswith("attachment")
    assert got.headers["content-type"] == "application/octet-stream" and kept() == []


def test_only_the_owner_asks_and_only_an_asked_agent_sends(chatting, monkeypatch):
    monkeypatch.setattr(chat, "FILE_SECONDS", 0.3)
    _, message = offered(chatting)
    assert chatting.get(f"/api/chat/messages/{message['id']}/file", headers=browser(chatting, ANN)).status_code == 404
    assert chatting.get(f"/api/chat/messages/{message['id']}/file", headers=MCP).status_code == 403
    assert chatting.get(f"/api/chat/messages/{message['id']}/file", headers=browser(chatting, TOM)).status_code == 504
    assert chatting.post("/mesh/tombot/chat/file/nothing", content=b"x", headers=agent_headers("tombot")).status_code == 404
