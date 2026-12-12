"""Keeps a copy of the app's data in Databricks, so a restart or a redeploy loses nothing.

- Every SYNC_EVERY_SECONDS (5 min), the rows changed since the last copy (alerts, actions, settings and the
  click log) are merged into Databricks, one table each: <SYNC_SCHEMA>.<SYNC_TABLE_PREFIX>_<table>.
- When the app starts with an empty database (a new pod), it loads everything back from those tables first.
- It also copies once more when the app shuts down, so normally nothing is lost; after a crash, at most the
  last 5 minutes are.

Off unless SYNC_TABLE_PREFIX is set. Use a different prefix for each environment (prod, dev1, a laptop).
"""

import atexit
import logging
import os
import re
import threading
import time
from datetime import datetime

import store

PREFIX = os.getenv("SYNC_TABLE_PREFIX", "").strip()
SCHEMA = os.getenv("SYNC_SCHEMA", "deltalake.sandbox").strip()
EVERY = int(os.getenv("SYNC_EVERY_SECONDS", "300"))
BATCH = 50          # rows per MERGE
TYPES = {"INTEGER": "BIGINT", "REAL": "DOUBLE"}         # SQLite -> Databricks; everything else is STRING

log = logging.getLogger(__name__)
_lock = threading.Lock()
status = {"at": None, "error": "", "restored": 0}        # shown in the sidebar


def on():
    return bool(PREFIX)


def _name(table):
    if not re.fullmatch(r"[A-Za-z0-9_]+", PREFIX) or not re.fullmatch(r"[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)?", SCHEMA):
        raise ValueError("SYNC_TABLE_PREFIX / SYNC_SCHEMA may only use letters, digits and _")
    return f"{SCHEMA}.{PREFIX}_{table}"


def _columns(con, table):
    """[(name, Databricks type)] of a local table."""
    return [(r[1], TYPES.get((r[2] or "").upper(), "STRING")) for r in con.execute(f"PRAGMA table_info({table})")]


def _ensure_remote(con):
    """Make the Databricks tables, and add any column the app has gained since."""
    from connectors import databricks
    for t in store.SYNCED:
        cols = _columns(con, t)
        name = _name(t)
        databricks.run(f"CREATE TABLE IF NOT EXISTS {name} ({', '.join(f'`{c}` {ty}' for c, ty in cols)}) "
                       f"COMMENT 'Station Alerts app: {t}, copied from the app every few minutes (sync.py)'")
        have = set(databricks.fetch(f"SELECT * FROM {name} LIMIT 0").columns)
        extra = [(c, ty) for c, ty in cols if c not in have]
        if extra:
            databricks.run(f"ALTER TABLE {name} ADD COLUMNS ({', '.join(f'`{c}` {ty}' for c, ty in extra)})")


def push():
    """Copy the rows changed since the last copy. Returns how many rows went."""
    if not on():
        return 0
    from connectors import databricks
    with _lock:
        con = store._connect()
        try:
            clock = con.execute("SELECT n FROM clock").fetchone()[0]
            done = con.execute("SELECT n FROM synced").fetchone()[0]
            if clock == done:
                status.update(at=datetime.now(), error="")
                return 0
            if done < 0 or not status.get("tables_checked"):
                _ensure_remote(con)          # once per start: the app may have gained a column since
                status["tables_checked"] = True
            sent = 0
            for t, key in store.SYNCED.items():
                cols = _columns(con, t)
                rows = con.execute(f"SELECT {', '.join(c for c, _ in cols)} FROM {t} WHERE rev > ? ORDER BY rev", (done,)).fetchall()
                for i in range(0, len(rows), BATCH):
                    part = rows[i:i + BATCH]
                    params = {f"p{r}_{c}": v for r, row in enumerate(part) for c, v in enumerate(row)}
                    values = ", ".join("(" + ", ".join(f":p{r}_{c}" for c in range(len(cols))) + ")" for r in range(len(part)))
                    typed = ", ".join(f"CAST(`{c}` AS {ty}) AS `{c}`" for c, ty in cols)
                    names = ", ".join(f"`{c}`" for c, _ in cols)
                    databricks.run((f"MERGE INTO {_name(t)} AS d USING (SELECT {typed} FROM VALUES {values} AS v({names})) AS s "
                                    f"ON d.`{key}` = s.`{key}` WHEN MATCHED THEN UPDATE SET * WHEN NOT MATCHED THEN INSERT *", params))
                    sent += len(part)
            con.execute("UPDATE synced SET n = ?", (clock,))
            status.update(at=datetime.now(), error="")
            return sent
        except Exception as e:
            status["error"] = f"{type(e).__name__}: {str(e)[:160]}"
            if "TABLE_OR_VIEW_NOT_FOUND" in str(e) or "cannot be found" in str(e):
                con.execute("UPDATE synced SET n = -1")          # a table was dropped: make them again and send everything
            raise
        finally:
            con.close()


def restore():
    """A new, empty database: load everything back from Databricks. Returns how many rows came back."""
    if not on():
        return 0
    from connectors import databricks
    with _lock:
        con = store._connect()
        try:
            if con.execute("SELECT EXISTS (SELECT 1 FROM alerts) OR EXISTS (SELECT 1 FROM log)").fetchone()[0]:
                return 0
            back = 0
            con.execute("BEGIN IMMEDIATE")
            for t in store.SYNCED:
                try:
                    df = databricks.fetch(f"SELECT * FROM {_name(t)}")
                except Exception as e:
                    if "TABLE_OR_VIEW_NOT_FOUND" in str(e) or "cannot be found" in str(e):
                        continue          # nothing copied yet
                    raise
                local = [c for c, _ in _columns(con, t)]
                df = df[[c for c in local if c in df.columns]]
                df = df.astype(object).where(df.notna(), None)
                con.executemany(f"INSERT INTO {t} ({', '.join(df.columns)}) VALUES ({', '.join('?' * len(df.columns))})", df.itertuples(index=False, name=None))
                back += len(df)
            # Everything here is already in Databricks: start counting from here.
            con.execute("UPDATE synced SET n = (SELECT n FROM clock)")
            con.execute("UPDATE meta SET version = version + 1")
            con.execute("COMMIT")
            status["restored"] = back
            return back
        except Exception:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise
        finally:
            con.close()


def _loop():
    while True:
        time.sleep(EVERY)
        try:
            push()
        except Exception as e:
            log.warning("Copy to Databricks failed, will try again: %s", e)


def _at_exit():
    try:
        push()
    except Exception as e:
        log.warning("Last copy to Databricks failed: %s", e)


def start():
    """Once per process: bring the data back if this is a new database, then copy every few minutes."""
    if not on():
        return
    try:
        restore()
    except Exception as e:
        status["error"] = f"Couldn't load the data back from Databricks: {type(e).__name__}: {str(e)[:160]}"
        raise
    threading.Thread(target=_loop, name="databricks-sync", daemon=True).start()
    atexit.register(_at_exit)
