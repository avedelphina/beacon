"""The three lock files pin one version of every package they share.

CI tests with the dev and MCP locks, and the Beacon image installs requirements.lock: when they drifted
(the image kept an older Starlette than the one every test ran on), the tests no longer described what ran.
Fix a failure by regenerating the lock that is behind, constrained to the versions of the others."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCKS = ("requirements.lock", "requirements-dev.lock", "mcp/requirements.lock")


def _pins(name: str) -> dict[str, str]:
    return dict(re.findall(r"^([A-Za-z0-9_.\-]+)==([^\s\\]+)", (ROOT / name).read_text(), re.M))


def test_the_lock_files_agree_on_every_shared_package():
    pins = {name: _pins(name) for name in LOCKS}
    differing = {package: {lock: found[package] for lock, found in pins.items() if package in found}
                 for package in set().union(*pins.values())
                 if len({found[package] for found in pins.values() if package in found}) > 1}
    assert not differing, differing
