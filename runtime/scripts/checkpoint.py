"""Single-host coordinator journal. No external action inside a transaction."""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import time

HOME = Path(__file__).resolve().parents[2] / ".pstack-local"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def connect(home=HOME, readonly=False):
    path = home / "journal.sqlite3"
    if readonly:
        return sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(
        not home.is_symlink()
        and home.stat().st_uid == os.getuid()
        and not home.stat().st_mode & 0o077
        and not path.is_symlink(),
        "检查点目录必须私有",
    )
    db = sqlite3.connect(path)
    db.executescript("""
    CREATE TABLE IF NOT EXISTS intake(source TEXT PRIMARY KEY, coordinator TEXT, created INTEGER);
    CREATE TABLE IF NOT EXISTS origins(source TEXT PRIMARY KEY, item INTEGER UNIQUE NOT NULL);
    CREATE TABLE IF NOT EXISTS history(item INTEGER, version INTEGER, stamp INTEGER,
       event TEXT, body TEXT, PRIMARY KEY(item,version));
    CREATE TABLE IF NOT EXISTS receipts(ref TEXT PRIMARY KEY, item INTEGER);
    """)
    return db


def latest(db, item):
    row = db.execute(
        "SELECT body FROM history WHERE item=? ORDER BY version DESC LIMIT 1", (item,)
    ).fetchone()
    return json.loads(row[0]) if row else None


def lookup(source, home=HOME):
    if not (home / "journal.sqlite3").exists():
        return None
    with closing(connect(home, True)) as db:
        row = db.execute("SELECT item FROM origins WHERE source=?", (source,)).fetchone()
        return row[0] if row else None


def save(state, expected, event, receipt=None, home=HOME):
    item = state["item"]
    with closing(connect(home)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        old = latest(db, item)
        require(
            type(expected) is int and expected == (old["version"] if old else 0),
            "检查点已更新，重新读取，禁止重发",
        )
        if old is None:
            pending = db.execute(
                "SELECT coordinator FROM intake WHERE source=?", (state["source"],)
            ).fetchone()
            require(not pending or pending[0] == state["coordinator"], "已有其他协调者")
            db.execute("INSERT INTO origins VALUES (?,?)", (state["source"], item))
        else:
            require(all(old[k] == state[k] for k in ("source", "coordinator", "run")), "任务归属变化")
        # Resource ownership survives pause and uncertain launches across local Items.
        if event in ("claim", "retry"):
            occupied = {n["resource"] for n in state["nodes"].values() if n["state"] == "intent"}
            for (other,) in db.execute("SELECT item FROM origins WHERE item<>?", (item,)):
                current = latest(db, other)
                require(
                    not any(
                        n["state"] in ("running", "intent") and n["resource"] in occupied
                        for n in current["nodes"].values()
                    ),
                    "另一个事项仍占用该资源",
                )
        if receipt:
            db.execute("INSERT INTO receipts VALUES (?,?)", (receipt, item))
        saved = dict(state, version=expected + 1, updated=int(time.time()))
        db.execute(
            "INSERT INTO history VALUES (?,?,?,?,?)",
            (item, expected + 1, saved["updated"], event, json.dumps(saved, ensure_ascii=False)),
        )
    with closing(connect(home, True)) as db:
        require(latest(db, item) == saved, "回读冲突，先对账")
    return saved


def intake(source, coordinator, home=HOME):
    # Reserve before creating an Orca Item. Unknown outcomes require reconciliation.
    with closing(connect(home)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT item FROM origins WHERE source=?", (source,)).fetchone()
        if row:
            return dict(create=False, item=row[0])
        changed = db.execute(
            "INSERT OR IGNORE INTO intake VALUES (?,?,?)", (source, coordinator, int(time.time()))
        ).rowcount
        return dict(
            create=changed == 1,
            coordinator=db.execute(
                "SELECT coordinator FROM intake WHERE source=?", (source,)
            ).fetchone()[0],
        )
