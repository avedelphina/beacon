"""A link to a browser terminal that someone else runs, such as Teleport's web UI.

Beacon opens no shell and grants nothing: who may log in there, and as whom, is that
service's to decide. Why not a terminal of our own: Beacon reaches hosts with one
identity, often as root, so a shell served from here would be a root shell for the
whole fleet.
"""

import os
from urllib.parse import quote

from . import members, store
from .drivers.hermes import OS_USER_RE
from .schemas import Agent, Host

# e.g. https://teleport.example.com/web/cluster/example/console/node/{node}/{login}
URL_ENV = "BEACON_TERMINAL_URL"


def _login(agent: Agent, host: Host) -> str | None:
    return agent.desired.get("os_user") or (host.ssh.user if host.ssh else None)


def _only_theirs(agent: Agent, host: Host, email: str) -> bool:
    """Whether a shell as the agent's user shows this member nothing of anyone else's. It reads
    everything that user can, API keys included, so: the agent's own user, not root, not a
    container (that user is the host's), and no other person's agent running as it."""
    user = agent.desired.get("os_user")
    if not user or user == "root" or agent.desired.get("container"):
        return False
    return all(members.owns(email, other)
               for other in (store.get_agent(a.id, resolved=True) for a in store.list_agents() if a.host == host.id)
               if _login(other, host) == user)


def url(agent_id: str, member: str | None) -> str | None:
    """Where to open a shell as this agent's user, or None. `member`: the email of a member asking
    (backend/members.py has already checked that the agent is theirs); None for an operator."""
    template = os.environ.get(URL_ENV, "").strip()
    if not template.startswith("https://"):
        return None
    agent = store.get_agent(agent_id, resolved=True)
    host = store.get_host(agent.host)
    login = _login(agent, host)
    if not host.terminal_node or not login or not OS_USER_RE.match(login):
        return None
    if member and not _only_theirs(agent, host, member):
        return None
    return template.replace("{node}", quote(host.terminal_node, safe="")).replace("{login}", quote(login, safe=""))
