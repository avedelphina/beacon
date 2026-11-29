"""The agent's own display name and picture, from its environment: BEACON_PROFILE_NAME and
BEACON_PROFILE_AVATAR (a path to an image). Beacon's chat settings are written by the host sync;
these two are the agent's, and nothing of Beacon's changes them."""

import base64
import io
import logging
import os

logger = logging.getLogger("beacon-chat")

SIDE = 256
MAX_BYTES = 256 * 1024
MAX_SOURCE = 10 * 1024 * 1024


def picture(path: str) -> bytes | None:
    """A small square JPEG of the image at `path`; the file as it is where Pillow is missing and it
    is already small enough; None for anything that is not an image."""
    path = os.path.expanduser(path)
    if not os.path.isfile(path) or os.path.getsize(path) > MAX_SOURCE:
        return None
    with open(path, "rb") as handle:
        data = handle.read()
    if not (data.startswith(b"\x89PNG\r\n\x1a\n") or data.startswith(b"\xff\xd8\xff")):
        return None  # a PNG or a JPEG, never just any file that a setting points to
    try:
        from PIL import Image
    except ImportError:
        return data if len(data) <= MAX_BYTES else None
    try:
        image = Image.open(io.BytesIO(data)).convert("RGB")
        side = min(image.size)
        left, top = (image.width - side) // 2, (image.height - side) // 2
        image = image.crop((left, top, left + side, top + side)).resize((min(side, SIDE),) * 2)
        out = io.BytesIO()
        image.save(out, "JPEG", quality=85)
    except Exception as exc:
        logger.warning("beacon-chat: the profile picture could not be read: %s", exc)
        return None
    return out.getvalue()


def read(name: str, avatar_path: str) -> dict:
    data = picture(avatar_path) if avatar_path else None
    return {"name": name, "avatar": base64.b64encode(data).decode() if data else ""}
