"""An agent's display name and picture.

Two sources: what the agent says about itself (`BEACON_PROFILE_NAME` and `BEACON_PROFILE_AVATAR` in
its environment, sent by the chat plugin) and what its owner or an operator sets here. A person's
choice wins; clearing it falls back to the agent's own.

Presentation only. The agent's id stays what everything else goes by (policy, "@name", audit), and is
shown beside the name wherever a person decides something: a friendly name must not disguise who asks.
"""

import time
import unicodedata

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from . import auth, members, opstore, store

NAME_CHARS = 40
MAX_AVATAR = 256 * 1024
TAKEN = frozenset({"beacon", "owner", "human", "system"})
TYPES = {b"\x89PNG\r\n\x1a\n": "image/png", b"\xff\xd8\xff": "image/jpeg"}


class ProfileError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


def image_type(data: bytes) -> str | None:
    """PNG or JPEG by their first bytes; nothing else (an SVG can carry script)."""
    return next((kind for magic, kind in TYPES.items() if data.startswith(magic)), None)


def clean_name(value: str | None) -> str | None:
    """One line of visible text, or None. Invisible and direction-changing characters go: they can
    make a name read as another."""
    text = "".join(c for c in (value or "") if c == " " or unicodedata.category(c)[0] in "LMNPS")
    return " ".join(text.split())[:NAME_CHARS] or None


def _name_taken(db, agent_id: str, name: str) -> bool:
    wanted = name.casefold()
    if wanted in TAKEN or "@" in name:
        return True
    if any(a.id.casefold() == wanted for a in store.list_agents() if a.id != agent_id):
        return True
    return any((r["name"] or r["agent_name"] or "").casefold() == wanted
               for r in db.execute("SELECT * FROM agent_profiles WHERE agent != ?", (agent_id,)))


def _row(db, agent_id: str):
    db.execute("INSERT OR IGNORE INTO agent_profiles (agent, updated_at) VALUES (?, ?)", (agent_id, time.time()))
    return db.execute("SELECT * FROM agent_profiles WHERE agent = ?", (agent_id,)).fetchone()


def _write(db, agent_id: str, **columns) -> None:
    sets = ", ".join(f"{name} = ?" for name in columns)
    db.execute(f"UPDATE agent_profiles SET {sets}, updated_at = ? WHERE agent = ?",
               (*columns.values(), time.time(), agent_id))


def view(row) -> dict:
    """What clients show: the name, and the picture's version (to cache by) or None."""
    has = row["avatar"] is not None or row["agent_avatar"] is not None
    return {"name": row["name"] or row["agent_name"], "avatar": int(row["updated_at"] * 1000) if has else None,
            "set_here": row["name"] is not None or row["avatar"] is not None}


def all_profiles(only: set[str] | None = None) -> dict[str, dict]:
    known = {a.id for a in store.list_agents()}
    with opstore.connect() as db:
        return {r["agent"]: view(r) for r in db.execute("SELECT * FROM agent_profiles")
                if r["agent"] in known and (only is None or r["agent"] in only)}


def display_name(agent_id: str) -> str:
    """The name, or the id where it has none."""
    return all_profiles({agent_id}).get(agent_id, {}).get("name") or agent_id


def avatar(agent_id: str) -> tuple[bytes, str] | None:
    with opstore.connect() as db:
        row = db.execute("SELECT * FROM agent_profiles WHERE agent = ?", (agent_id,)).fetchone()
    if row is None:
        return None
    if row["avatar"] is not None:
        return row["avatar"], row["avatar_type"]
    return (row["agent_avatar"], row["agent_avatar_type"]) if row["agent_avatar"] is not None else None


def _check_avatar(data: bytes) -> str:
    if len(data) > MAX_AVATAR:
        raise ProfileError(413, f"a picture is at most {MAX_AVATAR // 1024} KB: shrink it first")
    kind = image_type(data)
    if kind is None:
        raise ProfileError(400, "a picture is a PNG or a JPEG")
    return kind


def set_name(agent_id: str, name: str | None) -> dict:
    """A person's choice; None takes it back."""
    name = clean_name(name)
    with opstore.connect() as db:
        if name and _name_taken(db, agent_id, name):
            raise ProfileError(409, f"{name!r} is another agent's name or one Beacon keeps for itself")
        _row(db, agent_id)
        _write(db, agent_id, name=name)
        return view(_row(db, agent_id))


def set_avatar(agent_id: str, data: bytes | None) -> dict:
    kind = _check_avatar(data) if data is not None else None
    with opstore.connect() as db:
        _row(db, agent_id)
        _write(db, agent_id, avatar=data, avatar_type=kind)
        return view(_row(db, agent_id))


def from_agent(agent_id: str, name: str | None, picture: bytes | None) -> None:
    """What the agent says about itself. A name it may not have, or a picture that is none, is left
    out rather than refused: it must not keep the agent from chatting."""
    name = clean_name(name)
    try:
        kind = _check_avatar(picture) if picture else None
    except ProfileError:
        picture = kind = None
    with opstore.connect() as db:
        if name and _name_taken(db, agent_id, name):
            name = None
        row = _row(db, agent_id)
        if (row["agent_name"], row["agent_avatar"]) != (name, picture or None):
            _write(db, agent_id, agent_name=name, agent_avatar=picture or None, agent_avatar_type=kind)


# --- routes -------------------------------------------------------------------

router = APIRouter()


class Name(BaseModel):
    name: str | None = Field(None, max_length=200)


def _member_email(request: Request) -> str | None:
    """The member asking, or None for an operator (or open mode)."""
    return getattr(request.state, "member", None)


def _visible(request: Request) -> set[str] | None:
    email = _member_email(request)
    return None if email is None else members.owned_ids(email) | members.assignable_ids(email)


def _may_change(request: Request, agent_id: str) -> None:
    """An operator, or the agent's owner. Never an AI client."""
    if getattr(request.state, "auth_via_mcp", False):
        raise HTTPException(403, "an agent's name and picture are set by a person")
    try:
        agent = store.get_agent(agent_id)
    except (store.NotFound, store.InvalidId):
        raise HTTPException(404, "no such agent")
    email = _member_email(request) or (auth.current_user(request) or {}).get("email")
    if _member_email(request) and not members.owns(email, agent):
        raise HTTPException(404, "no such agent")


def _answer(work):
    try:
        return work()
    except ProfileError as exc:
        raise HTTPException(exc.status, exc.detail)


@router.get("/api/profiles")
def list_profiles(request: Request) -> dict:
    return all_profiles(_visible(request))


@router.get("/api/profiles/{agent_id}/avatar")
def get_avatar(agent_id: str, request: Request) -> Response:
    only = _visible(request)
    found = avatar(agent_id) if only is None or agent_id in only else None
    if found is None:
        raise HTTPException(404, "no picture")
    return Response(found[0], media_type=found[1], headers={"X-Content-Type-Options": "nosniff",
                                                           "Cache-Control": "private, max-age=86400"})


@router.put("/api/profiles/{agent_id}")
def put_name(agent_id: str, body: Name, request: Request) -> dict:
    _may_change(request, agent_id)
    return _answer(lambda: set_name(agent_id, body.name))


@router.put("/api/profiles/{agent_id}/avatar")
async def put_avatar(agent_id: str, request: Request) -> dict:
    """The body is the picture."""
    _may_change(request, agent_id)
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_AVATAR:
            raise HTTPException(413, f"a picture is at most {MAX_AVATAR // 1024} KB: shrink it first")
    return _answer(lambda: set_avatar(agent_id, bytes(data)))


@router.delete("/api/profiles/{agent_id}/avatar")
def delete_avatar(agent_id: str, request: Request) -> dict:
    _may_change(request, agent_id)
    return _answer(lambda: set_avatar(agent_id, None))
