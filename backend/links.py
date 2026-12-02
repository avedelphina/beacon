"""Links into Beacon's page that work from outside, such as a ticket or a pull request:
`<beacon>/go/card/12`, `/go/request/12`, `/go/project/12`, `/go/agent/<id>`, `/go/fleet/<id>`, or a
view, `/go/board`.

A path, not a `#fragment`: a fragment is lost on the way through the login, a path is remembered
(backend/auth.py) and opened afterwards. Beacon then sends the browser to `/#card/12`, which the page
opens. A link carries a number or an id and nothing else, and opening it grants nothing: what the person
may see is decided when the page asks for it.
"""

import re

from . import mesh

VIEWS = ("workflows", "board", "projects", "chat", "hosts", "agents", "fleet", "policy", "templates", "cron-jobs")
_PATH = re.compile(r"/go/((?:card|request|project)/\d{1,9}|(?:agent|fleet)/[A-Za-z0-9][A-Za-z0-9_-]{0,63}|(?:"
                   + "|".join(VIEWS) + r"))")


def fragment(path: str | None) -> str | None:
    """What the page opens for this path, or None if it is not one of Beacon's links. Only these are ever
    redirected to, so a link cannot send anyone elsewhere."""
    found = _PATH.fullmatch(path or "")
    return found[1] if found else None


def url(what: str, ref=None) -> str:
    """The link to write in a notice or hand to an agent. Empty without BEACON_PUBLIC_URL."""
    base = mesh.public_url()
    if not base:
        return ""
    return f"{base}/go/{what}" + ("" if ref is None else f"/{ref}")
