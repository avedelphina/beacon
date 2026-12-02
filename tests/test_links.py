"""Links into the page from outside: only Beacon's own paths, remembered across the login, and opening nothing
a person may not see."""

import pytest
from fastapi.testclient import TestClient

from backend import auth, links, mesh, notify
from backend.app import app


def test_only_beacons_own_paths_are_links():
    for path, opens in (("/go/card/12", "card/12"), ("/go/request/3", "request/3"), ("/go/project/7", "project/7"),
                        ("/go/agent/edge-01", "agent/edge-01"), ("/go/fleet/alpha_2", "fleet/alpha_2"), ("/go/board", "board"),
                        ("/go/cron-jobs", "cron-jobs")):
        assert links.fragment(path) == opens
    for path in ("/go/", "/go/card/abc", "/go/card/12/x", "/go/agent/../x", "/go/nowhere", "//evil.example/go/card/1",
                 "https://evil.example", "/go/agent/a%2F..", "/go/card/12\n", None, ""):
        assert links.fragment(path) is None, path


def test_a_link_opens_the_page_at_the_item(fleet):
    client = TestClient(app)
    found = client.get("/go/card/12", follow_redirects=False)
    assert found.status_code in (302, 307) and found.headers["location"] == "/#card/12"
    assert client.get("/go/card/abc", follow_redirects=False).status_code == 404


def test_a_link_followed_while_logged_out_is_remembered_through_the_login(fleet, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(auth, "ALLOWED_EMAILS", frozenset({"tom@example.com"}))
    monkeypatch.setattr(auth, "ZITADEL_ISSUER", "https://id.example.com")
    monkeypatch.setattr(auth, "ZITADEL_CLIENT_ID", "web")
    client = TestClient(app, base_url="https://testserver")

    sent = client.get("/go/project/7", follow_redirects=False)
    assert sent.headers["location"] == "/auth/login"
    away = client.get("/auth/login", follow_redirects=False)
    state = away.headers["location"].split("state=")[1].split("&")[0]

    class Reply:
        is_success = True

        def json(self):
            return {"id_token": "t"}

    monkeypatch.setattr(auth.httpx, "post", lambda *a, **k: Reply())
    monkeypatch.setattr(auth, "_jwks", lambda: type("K", (), {"get_signing_key_from_jwt": lambda self, t: type("S", (), {"key": "k"})()})())
    monkeypatch.setattr(auth.jwt, "decode", lambda *a, **k: {"sub": "1", "email": "tom@example.com", "email_verified": True})

    back = client.get(f"/auth/callback?code=c&state={state}", follow_redirects=False)
    assert back.headers["location"] == "/go/project/7"
    opened = client.get("/go/project/7", follow_redirects=False)
    assert opened.headers["location"] == "/#project/7"


def test_any_other_page_asked_for_while_logged_out_is_not_remembered(fleet, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    client = TestClient(app, base_url="https://testserver")
    assert client.get("/app.js", follow_redirects=False).headers["location"] == "/auth/login"
    assert "session" not in client.cookies


def test_notices_link_to_the_item(monkeypatch):
    monkeypatch.setenv(mesh.PUBLIC_URL_ENV, "https://beacon.example.com/")
    assert notify._open("card", 4) == "https://beacon.example.com/go/card/4"
    monkeypatch.delenv(mesh.PUBLIC_URL_ENV)
    assert notify._open("card", 4) == "your Beacon page" and links.url("board") == ""
