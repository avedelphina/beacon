"""Backing up and restoring Beacon's own database (state/beacon.db).

    python -m backend.db backup [file]     # a consistent copy, while Beacon runs
    python -m backend.db restore <file>    # put a copy back; stop Beacon first

Both go through SQLite's backup API, so neither reads a half-written file. They
use plain connections, not opstore.connect: restoring an older copy over a newer
database is how a failed upgrade is undone, and the older code that does it must
not have to open the newer database first.

A copy holds everything Beacon knows (mail, chats, who may sign in from which
device), so it is written for its owner only. Files sent in chat
(state/chat-files) are not in it.
"""

import argparse
import os
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from . import opstore


def _database() -> Path:
    return opstore.STATE_DIR / "beacon.db"


def _check(path: Path) -> int:
    """The schema version of a sound Beacon database at `path`, or ValueError saying what is wrong."""
    if not path.is_file():
        raise ValueError(f"{path}: no such file")
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as conn:
            sound = conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            ours = conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'fleet_records'").fetchone()
            version = conn.execute("PRAGMA user_version").fetchone()[0]
    except sqlite3.DatabaseError as exc:
        raise ValueError(f"{path}: not a readable database ({exc})") from None
    if not sound:
        raise ValueError(f"{path}: damaged (integrity check failed)")
    if not ours:
        raise ValueError(f"{path}: not a Beacon database")
    return version


def _copy(source: Path, target: Path) -> None:
    with closing(sqlite3.connect(source, timeout=30)) as src, closing(sqlite3.connect(target, timeout=30)) as dst:
        src.backup(dst)


def backup(dest: Path | None = None, label: str = "beacon") -> Path:
    """Write a copy to `dest` (default: a dated file under state/backups). Never overwrites."""
    if not _database().is_file():
        raise ValueError(f"{_database()}: nothing to back up")
    if dest is None:
        # to the microsecond: two copies in one second must not collide
        dest = opstore.STATE_DIR / "backups" / f"{label}-{datetime.now(timezone.utc):%Y%m%d-%H%M%S-%f}.db"
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.close(os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except FileExistsError:
        raise ValueError(f"{dest}: exists already; name another file") from None
    try:
        _copy(_database(), dest)
        with closing(sqlite3.connect(dest)) as conn:
            conn.execute("PRAGMA journal_mode=DELETE")  # one file, nothing beside it to forget
        _check(dest)
    except (sqlite3.Error, ValueError):
        dest.unlink(missing_ok=True)  # a copy that cannot be trusted is not kept
        raise
    return dest


def restore(source: Path) -> Path | None:
    """Replace the database with `source`. The database it replaces is copied aside
    first; returns where, or None when there was none."""
    version = _check(source)
    if version > opstore.SCHEMA_VERSION:
        raise ValueError(f"{source}: schema version {version} is newer than this Beacon supports "
                         f"({opstore.SCHEMA_VERSION}); restore it with the version that wrote it")
    previous = backup(label="before-restore") if _database().is_file() else None
    opstore.STATE_DIR.mkdir(parents=True, exist_ok=True)
    _copy(source, _database())
    return previous


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.db", description="Back up or restore Beacon's database.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("backup").add_argument("file", nargs="?", type=Path)
    commands.add_parser("restore").add_argument("file", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "backup":
            print(f"backed up to {backup(args.file)}")
        else:
            previous = restore(args.file)
            print(f"restored {args.file}" + (f"; what was there is in {previous}" if previous else ""))
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
