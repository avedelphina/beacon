"""Backup and restore of Beacon's database, and its schema version."""
import hashlib
import sqlite3
import stat

import pytest

from backend import db, opstore


def _meta(value=None):
    with opstore.connect() as conn:
        if value is not None:
            conn.execute("CREATE TABLE IF NOT EXISTS probe (v TEXT)")
            conn.execute("DELETE FROM probe")
            conn.execute("INSERT INTO probe VALUES (?)", (value,))
        return conn.execute("SELECT v FROM probe").fetchone()["v"]


def _set_version(path, version):
    conn = sqlite3.connect(path)
    conn.execute(f"PRAGMA user_version = {version}")
    conn.commit()
    conn.close()


def test_a_backup_can_be_put_back_and_what_it_replaced_is_kept(fleet, tmp_path):
    _meta("before")
    copy = db.backup(tmp_path / "copy.db")
    assert stat.S_IMODE(copy.stat().st_mode) == 0o600 and not (tmp_path / "copy.db-wal").exists()
    with pytest.raises(ValueError, match="exists already"):
        db.backup(copy)

    _meta("after")
    # with another connection open, as a Beacon that was not stopped would have
    open_one = sqlite3.connect(opstore.STATE_DIR / "beacon.db")
    previous = db.restore(copy)
    open_one.close()
    assert _meta() == "before"
    assert db.main(["restore", str(previous)]) == 0
    assert _meta() == "after"


def test_a_newer_database_is_refused_and_left_alone_but_can_be_rolled_back(fleet, tmp_path):
    _meta("old")
    copy = db.backup(tmp_path / "copy.db")
    live = opstore.STATE_DIR / "beacon.db"
    _set_version(live, opstore.SCHEMA_VERSION + 1)
    with pytest.raises(opstore.SchemaTooNew):
        _meta()
    newer = db.backup(tmp_path / "newer.db")
    with pytest.raises(ValueError, match="newer than this Beacon"):
        db.restore(newer)
    db.restore(copy)  # the way back from a failed upgrade
    assert _meta() == "old"


def test_what_is_not_a_sound_beacon_database_is_not_restored(fleet, tmp_path):
    _meta("kept")
    (tmp_path / "text.db").write_text("not a database " * 100)
    other = sqlite3.connect(tmp_path / "other.db")
    other.execute("CREATE TABLE t (x)")
    other.commit()
    other.close()
    for name in ("text.db", "other.db", "absent.db"):
        assert db.main(["restore", str(tmp_path / name)]) == 1
    assert _meta() == "kept"


def test_the_schema_version_moves_with_the_schema(fleet):
    """Changed a table or column? Raise opstore.SCHEMA_VERSION and record the new pair here."""
    with opstore.connect() as conn:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
        shape = [(t, sorted(r[1] for r in conn.execute(f"PRAGMA table_info({t})"))) for t in tables]
        assert conn.execute("PRAGMA user_version").fetchone()[0] == opstore.SCHEMA_VERSION
    digest = hashlib.sha256(repr(shape).encode()).hexdigest()[:16]
    assert (opstore.SCHEMA_VERSION, digest) == (2, "1ecd34fc51cd1ad5")
