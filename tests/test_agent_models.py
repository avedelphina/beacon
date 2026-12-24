"""An owner picks their agent's models through its chat plugin (backend/agent_models.py)."""

import pytest

from backend import audit, chat
from tests.test_app_devices import secured  # noqa: F401 (fixture)
from tests.test_chat import ANN, MCP, TOM, browser, chatting, start  # noqa: F401 (fixture)

CATALOG = {"provider": "openrouter", "model": "a/b",
           "providers": [{"slug": "openrouter", "name": "OpenRouter", "models": ["a/b", "c/d"], "total": 2,
                          "login": False, "tasks": True, "api_key": "sk-never-shown", "api_url": "https://x"},
                         {"slug": "custom:my box", "name": "My box", "models": [], "total": 0}],
           "tasks": [{"task": "vision", "name": "Vision", "about": "images", "provider": "auto", "model": ""},
                     {"task": "Bad Task", "name": "?"}]}


@pytest.fixture
def plugin(chatting, monkeypatch):
    """The agents' plugins are new enough and answer at once; `asked` holds what Beacon asked."""
    for agent in ("tombot", "annsbot"):
        chat.seen(agent, "1.12.0", "1.0.8")
    chatting.asked = []

    async def ask(agent, kind, session="", chat_="", timeout=None, data=None):
        chatting.asked.append((agent.id, kind, data))
        return CATALOG

    monkeypatch.setattr(chat, "ask", ask)
    return chatting


def test_the_owner_sees_the_list_without_anything_the_plugin_should_not_have_sent(plugin):
    answer = plugin.get("/api/chat/agents/annsbot/models", headers=browser(plugin, ANN)).json()
    assert [p["slug"] for p in answer["providers"]] == ["openrouter", "custom:my box"]
    assert "sk-never-shown" not in str(answer) and "api_url" not in answer["providers"][0]
    assert [p["chat"] for p in answer["providers"]] == [True, False]  # a name /model cannot carry
    assert [t["task"] for t in answer["tasks"]] == ["vision"]
    assert plugin.asked == [("annsbot", "models", None)]
    assert plugin.get("/api/chat/agents", headers=browser(plugin, ANN)).json()[0]["models"] is True


def test_only_the_owner_and_never_an_ai_client(plugin):
    assert plugin.get("/api/chat/agents/annsbot/models", headers=browser(plugin, TOM)).status_code == 404
    assert plugin.get("/api/chat/agents/annsbot/models", headers=MCP).status_code == 403
    assert plugin.put("/api/chat/agents/tombot/models", headers=MCP,
                      json={"task": "default", "provider": "openrouter", "model": "a/b", "confirm": True}).status_code == 403
    assert plugin.asked == []


def test_an_older_plugin_is_told_to_update(plugin):
    chat.seen("annsbot", "1.11.0", "1.0.8")
    answer = plugin.get("/api/chat/agents/annsbot/models", headers=browser(plugin, ANN))
    assert answer.status_code == 409 and "1.12" in answer.json()["detail"]
    assert plugin.get("/api/chat/agents", headers=browser(plugin, ANN)).json()[0]["models"] is False


def test_a_choice_is_confirmed_then_set_by_the_plugin_and_recorded(plugin):
    choice = {"task": "default", "provider": "openrouter", "model": "c/d"}
    gate = plugin.put("/api/chat/agents/annsbot/models", json=choice, headers=browser(plugin, ANN)).json()
    assert gate["would_run"] is True and plugin.asked == []
    done = plugin.put("/api/chat/agents/annsbot/models", json={**choice, "confirm": True}, headers=browser(plugin, ANN))
    assert done.status_code == 200 and done.json()["model"] == "a/b"
    assert plugin.asked == [("annsbot", "set_model", choice)]
    [row] = audit.recent(target="annsbot")
    assert row["capability"] == "set_model" and row["actor"] == ANN


@pytest.mark.parametrize("choice", [
    {"task": "default", "provider": "auto", "model": "a/b"},          # the default needs a real provider
    {"task": "default", "provider": "openrouter", "model": ""},
    {"task": "vision", "provider": "openrouter", "model": "a b --global"},
    {"task": "../x", "provider": "openrouter", "model": "a/b"},
    {"task": "vision", "provider": "--yolo", "model": ""},
])
def test_what_is_not_a_choice_never_reaches_the_agent(plugin, choice):
    answer = plugin.put("/api/chat/agents/annsbot/models", json={**choice, "confirm": True}, headers=browser(plugin, ANN))
    assert answer.status_code == 400 and plugin.asked == []


@pytest.mark.parametrize("text, ok", [
    ("/model anthropic/claude-sonnet-5.5 --provider openrouter --session", True),
    ("/model reset", True),
    ("/model a/b --provider openrouter --global", False),
    ("/model a/b --provider openrouter", False),
    ("/model a/b --provider openrouter --session --yolo", False),
    ("/model --provider openrouter --session", False),
    ("/model", False),
])
def test_in_a_conversation_only_a_model_for_that_conversation(chatting, text, ok):
    thread = start(chatting).json()
    answer = chatting.post(f"/api/chat/threads/{thread['id']}/messages", json={"text": text}, headers=browser(chatting, TOM))
    assert (answer.status_code == 200) is ok, answer.text


def test_the_capability_is_registered():
    from backend.clearances import clearance_for
    assert clearance_for("set_model")[0].name == "CL2"
