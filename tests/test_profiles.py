"""Agents' display names and pictures (backend/profiles.py)."""

import base64

import pytest

from backend import profiles
from tests.test_app_devices import ANN, TOM, logged_in, secured  # noqa: F401 (fixtures)
from tests.test_chat import MCP, agent_headers, browser, chatting, post  # noqa: F401

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 100
JPEG = b"\xff\xd8\xff" + b"y" * 100


def mine(client, email=TOM):
    return client.get("/api/profiles", headers=browser(client, email)).json()


def name(client, agent, value, email=TOM):
    return client.put(f"/api/profiles/{agent}", json={"name": value}, headers=browser(client, email))


def from_agent(client, agent="tombot", name="Tombo", picture=PNG):
    return post(client, agent, type="profile", data={"name": name, "avatar": base64.b64encode(picture).decode()})


def test_the_agents_own_until_a_person_says_otherwise(chatting):
    assert from_agent(chatting).status_code == 200
    seen = mine(chatting)["tombot"]
    assert seen["name"] == "Tombo" and seen["avatar"] and not seen["set_here"]
    got = chatting.get("/api/profiles/tombot/avatar", headers=browser(chatting, TOM))
    assert got.content == PNG and got.headers["content-type"] == "image/png"

    assert name(chatting, "tombot", "Chosen").json()["name"] == "Chosen"
    chatting.put("/api/profiles/tombot/avatar", content=JPEG, headers=browser(chatting, TOM))
    from_agent(chatting, name="Changed My Mind")
    assert mine(chatting)["tombot"]["name"] == "Chosen"
    assert chatting.get("/api/profiles/tombot/avatar", headers=browser(chatting, TOM)).content == JPEG

    name(chatting, "tombot", None)  # taken back: the agent's own again
    chatting.delete("/api/profiles/tombot/avatar", headers=browser(chatting, TOM))
    seen = mine(chatting)["tombot"]
    assert seen["name"] == "Changed My Mind" and not seen["set_here"]
    assert chatting.get("/api/profiles/tombot/avatar", headers=browser(chatting, TOM)).content == PNG


@pytest.mark.parametrize("taken", ["annsbot", "ANNSBOT", "Beacon", "owner", "me@example.com"])
def test_no_name_may_pose_as_someone_else(chatting, taken):
    assert name(chatting, "tombot", taken).status_code == 409
    from_agent(chatting, name=taken)
    assert mine(chatting)["tombot"]["name"] is None  # ignored, and the picture still arrives
    assert mine(chatting)["tombot"]["avatar"]


def test_two_agents_do_not_share_a_name_and_names_are_cleaned(chatting):
    name(chatting, "tombot", "Alfa")
    assert name(chatting, "annsbot", "alfa", email=ANN).status_code == 409
    assert profiles.clean_name("  A‮b\n c​ ") == "Ab c" and profiles.clean_name("​ ") is None
    assert len(profiles.clean_name("x" * 100)) == 40


def test_a_picture_is_a_small_png_or_jpeg(chatting):
    tom = browser(chatting, TOM)
    assert chatting.put("/api/profiles/tombot/avatar", content=b"<svg onload=alert(1)>", headers=tom).status_code == 400
    big = PNG + b"x" * profiles.MAX_AVATAR
    assert chatting.put("/api/profiles/tombot/avatar", content=big, headers=tom).status_code == 413
    assert from_agent(chatting, picture=b"GIF89a....").status_code == 200 and mine(chatting)["tombot"]["avatar"] is None


def test_owners_change_their_own_and_see_only_what_they_may(chatting):
    assert name(chatting, "annsbot", "Annie", email=ANN).status_code == 200
    assert name(chatting, "tombot", "Mine Now", email=ANN).status_code == 404
    name(chatting, "tombot", "Tombo")
    assert set(mine(chatting, ANN)) == {"annsbot"} and set(mine(chatting)) == {"annsbot", "tombot"}
    assert chatting.get("/api/profiles/tombot/avatar", headers=browser(chatting, ANN)).status_code == 404
    assert chatting.put("/api/profiles/tombot", json={"name": "X"}, headers=MCP).status_code == 403
    assert chatting.put("/api/profiles/nobody", json={"name": "X"}, headers=browser(chatting, TOM)).status_code == 404


def test_only_the_agent_itself_reports_its_profile(chatting):
    wrong = chatting.post("/mesh/tombot/chat", json={"type": "profile", "data": {"name": "X"}}, headers=agent_headers("annsbot"))
    assert wrong.status_code == 401
