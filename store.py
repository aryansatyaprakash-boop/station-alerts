"""Station Alerts: rules and storage (one SQLite file, shared by every open window).

Every change bumps a counter (`rev`) on the row it touches, and every click adds a row to `log`;
sync.py copies the rows with a new `rev` to Databricks and brings them back after a restart.
"""

import hashlib
import json
import math
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

HOME = Path(os.getenv("DATA_DIR") or Path(__file__).resolve().parent)     # the database and the Databricks pulls live here
DB = HOME / "station_alerts.db"

CHOKING, FIELD, COCO_OPS, CALLING = "Choking team", "Field Ops", "COCO-OPS", "Calling team"
TEAMS = (CHOKING, FIELD, COCO_OPS)

# Action -> (team, what the team does)
ACTIONS = {
    "Redirect drivers": (CHOKING, "Send drivers to another station"),
    "Send batteries now": (CHOKING, "Take charged batteries to the station"),
    "Send operator now": (COCO_OPS, "Get an operator to the station"),
    "Send technician now": (FIELD, "Check the equipment at the station"),
    "Assign to calling team": (CALLING, "Call the station"),
    "No action needed": ("", "Close the alert"),
    "Custom": ("", "Type what to do and pick a team"),
}
REDIRECT, BATTERIES, CALL, NONE, CUSTOM = "Redirect drivers", "Send batteries now", "Assign to calling team", "No action needed", "Custom"
# The choking team's steps for Send batteries now, clicked in this order. The first one also asks how many.
STEPS = ("Task created", "Battery on way", "Battery reached")
FORM, MESSAGE = "Form filled", "Message sent"          # Redirect drivers: after the station is selected
# What each team marks when its part is over; the calling team then calls the station to confirm. Redirect drivers goes straight to done.
END = {BATTERIES: STEPS[-1], "Send operator now": "Operator reached", "Send technician now": "Technician visited"}
TO_CONFIRM = "To confirm"
OPEN = f"('Assigned', '{TO_CONFIRM}')"
AFFECTED = ("1 to 4", "Around half", "All")
ALERT_TYPES = ("Send Operator", "Call Operator", "Send Batteries", "Navigate Drivers", "Infrastructure", "Swap Drop – Check Station", "Operator Behaviour", "Dormant Station")   # the sheet's own
# The sheet's Alert ID: AL-<date>-<half hour it was seen>-<partner ID>-<code below>. Typed in this app: HAND.
CODE = {"Call Operator": "CO", "Dormant Station": "DS", "Infrastructure": "INF", "Navigate Drivers": "ND", "Operator Behaviour": "OB",
        "Send Batteries": "SB", "Send Batteries + Navigate": "SBN", "Send Operator": "SO", "Swap Drop – Check Station": "SD"}
SMALL = ("Infrastructure", "Operator Behaviour", "Call Operator")      # a station with only these can still help another one

# Why a team couldn't do it. Proposed; Custom is always there too.
NOT_DONE = {
    REDIRECT: ("No station free within 2 km", "Drivers not reachable"),
    BATTERIES: ("No charged batteries to send", "No vehicle available"),
    "Send operator now": ("No operator available", "Operator not reachable"),
    "Send technician now": ("No technician available", "Part not available"),
    CALL: ("Operator not reachable",),
}

# What the calling team can hear when it calls to confirm. Proposed; NOT_YET is always there too.
NOT_CONFIRMED = {
    BATTERIES: ("Batteries not received", "Fewer batteries received"),
    "Send operator now": ("No operator at the station",),
    "Send technician now": ("Problem not fixed",),
}

NOT_YET = "Station says it isn't done"

SCHEMA = """
DROP TABLE IF EXISTS alerts; DROP TABLE IF EXISTS actions; DROP TABLE IF EXISTS meta;
CREATE TABLE alerts (id INTEGER PRIMARY KEY, code TEXT DEFAULT '', key TEXT, window TEXT DEFAULT '', partner_id TEXT, station TEXT, region TEXT, alert TEXT, priority TEXT DEFAULT '', opened_at TEXT,
    details TEXT DEFAULT '', operators TEXT DEFAULT '', sbd TEXT DEFAULT '', send_qty TEXT DEFAULT '', pick_from TEXT DEFAULT '', navigate_to TEXT DEFAULT '', status TEXT DEFAULT 'New',
    ticket_id TEXT DEFAULT '', affected TEXT DEFAULT '', remarks TEXT DEFAULT '', tried TEXT DEFAULT '', returned_at TEXT DEFAULT '', closed_at TEXT DEFAULT '', by_hand INTEGER DEFAULT 0);
CREATE INDEX alert_key ON alerts(key);
CREATE TABLE actions (id INTEGER PRIMARY KEY, alert_id INTEGER, action TEXT, team TEXT, station_id TEXT, status TEXT, sent_at TEXT, done_at TEXT,
    text TEXT DEFAULT '', note TEXT DEFAULT '', remarks TEXT DEFAULT '', live INTEGER DEFAULT 1,
    stage TEXT DEFAULT '', steps TEXT DEFAULT '{}', qty INTEGER, ended_at TEXT DEFAULT '');
-- one station can't be selected for two things at once, even if two people click together
CREATE UNIQUE INDEX one_use_per_station ON actions(station_id) WHERE live = 1 AND station_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS places (id TEXT PRIMARY KEY, name TEXT, region TEXT, lat REAL, lng REAL, parent TEXT, sbd REAL, charged INTEGER);
CREATE TABLE meta (version INTEGER, window TEXT, sheet TEXT);
INSERT INTO meta VALUES (1, '', '');
"""

# Copied to Databricks: table -> its key. Every row carries `rev`, the change counter when it was last touched.
SYNCED = {"alerts": "id", "actions": "id", "settings": "key", "log": "id"}

TRACKING = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT, rev INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS log (id INTEGER PRIMARY KEY, at TEXT, who TEXT, what TEXT, alert_id INTEGER, action_id INTEGER, detail TEXT DEFAULT '', rev INTEGER DEFAULT 0, code TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS clock (n INTEGER);
INSERT INTO clock SELECT 0 WHERE NOT EXISTS (SELECT 1 FROM clock);
CREATE TABLE IF NOT EXISTS synced (n INTEGER);
INSERT INTO synced SELECT -1 WHERE NOT EXISTS (SELECT 1 FROM synced);
"""


def _trigger(table, key):
    tick = f"UPDATE clock SET n = n + 1; UPDATE {table} SET rev = (SELECT n FROM clock) WHERE {key} = NEW.{key};"
    return (f"CREATE TRIGGER IF NOT EXISTS {table}_rev_new AFTER INSERT ON {table} BEGIN {tick} END;"
            f"CREATE TRIGGER IF NOT EXISTS {table}_rev_change AFTER UPDATE ON {table} WHEN NEW.rev IS OLD.rev BEGIN {tick} END;")


class Refused(Exception):
    """A rule stopped the change; the message is shown to the user."""


def now():
    return datetime.now().replace(microsecond=0)


def make_code(opened_at, partner_id, alert, by_hand=False):
    """The same shape as the sheet's Alert ID, for an alert that has none: from the half hour it opened."""
    t = datetime.fromisoformat(opened_at)
    kind = "HAND" if by_hand else CODE.get(alert) or "".join(w[0] for w in alert.split() if w[:1].isalpha()).upper()
    return f"AL-{t:%Y%m%d}-{t.hour:02d}{30 * (t.minute // 30):02d}-{partner_id}-{kind}"


def who():
    """The signed-in person, for the log."""
    try:
        import streamlit as st
        return st.session_state.get("user_email") or "local"
    except Exception:
        return "system"


def _log(con, what, alert_id=None, action_id=None, detail=""):
    """One row per click, with the alert's ID (AL-...) when it is about an alert."""
    code = con.execute("SELECT code FROM alerts WHERE id = ?", (alert_id,)).fetchone() if alert_id else None
    con.execute("INSERT INTO log (at, who, what, alert_id, action_id, detail, code) VALUES (?,?,?,?,?,?,?)",
                (now().isoformat(), who(), what, alert_id, action_id, str(detail or "").strip(), code[0] if code else ""))


def _connect():
    con = sqlite3.connect(DB, timeout=10, isolation_level=None)
    con.row_factory = sqlite3.Row
    return con


@contextmanager
def _write(quiet=False):
    """quiet: saved, but other windows aren't redrawn for it."""
    con = _connect()
    try:
        con.execute("BEGIN IMMEDIATE")
        yield con
        if not quiet:
            con.execute("UPDATE meta SET version = version + 1")
        con.execute("COMMIT")
    except sqlite3.IntegrityError:
        con.execute("ROLLBACK")
        raise Refused("Someone has just selected that station. Pick another one.")
    except Exception:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise
    finally:
        con.close()


def _read(sql, *args):
    con = _connect()
    try:
        return [dict(r) for r in con.execute(sql, args)]
    finally:
        con.close()


def reset():
    """Forget everything done in the app; the sheet's alerts come back at the next read."""
    con = _connect()
    old = con.execute("SELECT version FROM meta").fetchone()[0] if con.execute("SELECT 1 FROM sqlite_master WHERE name = 'meta'").fetchone() else 0
    con.executescript(SCHEMA)
    con.execute("UPDATE meta SET version = ?", (old + 1,))
    con.close()


NEWER = {"stage": "TEXT DEFAULT ''", "steps": "TEXT DEFAULT '{}'", "qty": "INTEGER", "ended_at": "TEXT DEFAULT ''"}        # columns an older file doesn't have


def ensure():
    HOME.mkdir(parents=True, exist_ok=True)
    if not DB.exists() or "affected" not in {r["name"] for r in _read("PRAGMA table_info(alerts)")}:
        reset()
    if "code" not in {r["name"] for r in _read("PRAGMA table_info(alerts)")}:
        with _write(quiet=True) as con:
            con.execute("ALTER TABLE alerts ADD COLUMN code TEXT DEFAULT ''")
            for r in con.execute("SELECT id, opened_at, partner_id, alert, by_hand FROM alerts").fetchall():
                con.execute("UPDATE alerts SET code = ? WHERE id = ?", (make_code(r["opened_at"], r["partner_id"], r["alert"], r["by_hand"]), r["id"]))
    missing = NEWER.keys() - {r["name"] for r in _read("PRAGMA table_info(actions)")}
    if _read("SELECT 1 FROM actions WHERE team = 'RRT' LIMIT 1"):          # its old name
        with _write() as con:
            con.execute("UPDATE actions SET team = ? WHERE team = 'RRT'", (COCO_OPS,))
    if missing or not _read("SELECT 1 FROM sqlite_master WHERE name = 'settings'"):
        with _write() as con:
            for c in missing:
                con.execute(f"ALTER TABLE actions ADD COLUMN {c} {NEWER[c]}")
            con.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
            for r in con.execute("SELECT id FROM alerts WHERE status = 'With teams'").fetchall():
                _settle(con, r["id"])
    if _read("SELECT COUNT(*) n FROM sqlite_master WHERE type = 'trigger' AND name LIKE '%_rev_%'")[0]["n"] < 2 * len(SYNCED):
        con = _connect()
        try:
            con.executescript(TRACKING)
            for t, key in SYNCED.items():
                if "rev" not in {r["name"] for r in con.execute(f"PRAGMA table_info({t})")}:
                    con.execute(f"ALTER TABLE {t} ADD COLUMN rev INTEGER DEFAULT 0")
                con.executescript(_trigger(t, key))
        finally:
            con.close()
    if "code" not in {r["name"] for r in _read("PRAGMA table_info(log)")}:          # the log gained the alert ID
        with _write(quiet=True) as con:
            con.execute("ALTER TABLE log ADD COLUMN code TEXT DEFAULT ''")
            con.execute("UPDATE log SET code = COALESCE((SELECT code FROM alerts WHERE alerts.id = log.alert_id), '') WHERE alert_id IS NOT NULL")


def setting(key):
    r = _read("SELECT value FROM settings WHERE key = ?", key)
    return r[0]["value"] if r else ""


def save_setting(key, value):
    with _write() as con:
        con.execute("INSERT INTO settings (key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value.strip()))
        _log(con, "Setting saved", detail=f"{key}: {value.strip()}")


# ---------------------------------------------------------------- alerts from the sheet
def sync(window, rows):
    """Match the app to the sheet's latest half hour.
    An alert keeps the sheet's Alert ID from the first half hour it was seen (the sheet makes a new one every half hour).
    New in the sheet: added. Already here: its details are refreshed. Gone from the sheet before anyone touched it: cleared.
    An alert that was closed here stays closed until it leaves the sheet and comes back."""
    sheet = hashlib.md5(json.dumps([window, rows]).encode()).hexdigest()
    before = _read("SELECT * FROM meta")[0]
    if before["sheet"] == sheet:
        return
    start = lambda w: datetime.strptime(w[:16], "%Y-%m-%d %H:%M")
    running = {window} | ({before["window"]} if before["window"] and start(window) - start(before["window"]) <= timedelta(hours=1) else set())
    fields = ("station", "region", "priority", "details", "operators", "sbd", "send_qty", "pick_from", "navigate_to")
    for r in rows:
        r["code"] = r.get("code") or make_code(r["opened_at"], r["partner_id"], r["alert"])
    with _write() as con:
        for r in rows:
            a = con.execute("SELECT * FROM alerts WHERE key = ? ORDER BY id DESC LIMIT 1", (r["key"],)).fetchone()
            if a and (a["status"] in ("New", "With teams") or (a["status"] == "Cleared" and a["window"] in running)):
                con.execute(f"UPDATE alerts SET window = ?, code = IIF(code = '', ?, code), status = IIF(status = 'Cleared', 'New', status), {', '.join(f + ' = ?' for f in fields)} WHERE id = ?",
                            (window, r["code"], *(r[f] for f in fields), a["id"]))
            elif a and a["status"] == "Closed" and a["window"] in running:
                con.execute("UPDATE alerts SET window = ?, code = IIF(code = '', ?, code) WHERE id = ?", (window, r["code"], a["id"]))
            else:
                cols = ("code", "key", "partner_id", "alert", "opened_at", *fields)
                con.execute(f"INSERT INTO alerts (window, {', '.join(cols)}) VALUES (?{',?' * len(cols)})", (window, *(r[c] for c in cols)))
        con.execute("UPDATE alerts SET status = 'Cleared' WHERE status = 'New' AND by_hand = 0 AND window <> ? AND returned_at = '' AND ticket_id = '' AND affected = '' AND remarks = ''", (window,))
        con.execute("UPDATE meta SET window = ?, sheet = ?", (window, sheet))


def window():
    return _read("SELECT window FROM meta")[0]["window"]


def sheet_alerts():
    """The alerts on in the sheet's latest half hour, apart from the ones already done here."""
    return _read("SELECT * FROM alerts WHERE key <> '' AND window = (SELECT window FROM meta) AND status IN ('New', 'With teams') ORDER BY priority = '', priority, opened_at")


def in_sheet(al):
    """Whether the sheet's latest half hour still has this alert."""
    return bool(al["key"]) and al["window"] == window()


# ---------------------------------------------------------------- stations
def save_stations(df):
    """Every active COCO station, from the Summary page's pull: where it is, SBD and charged batteries."""
    from summary_data import REGION
    cell = lambda v: None if v != v else v          # NaN -> empty
    rows = [(r.id, r.name, REGION.get(r.city, r.zone if r.city == "Other cities" else r.city), r.latitude, r.longitude, r.parent if isinstance(r.parent, str) else "", cell(r.sbd7), None if r.charged != r.charged else int(r.charged))
            for r in df.drop(columns="full_name").itertuples(index=False)]
    ensure()
    with _write(quiet=True) as con:
        con.execute("DELETE FROM places")
        con.executemany("INSERT INTO places VALUES (?,?,?,?,?,?,?,?)", rows)


def all_stations():
    return {r["id"]: r for r in _read("SELECT * FROM places ORDER BY name")}


def nearby(alert, action_id=None):
    """Up to 8 stations within 2 km, nearest first, each with the reason it can't be selected ('' = free).
    Machines at the same site don't count as nearby. The action's own pick doesn't count against it."""
    places = all_stations()
    me = places.get(alert["partner_id"])
    if not me:
        return []
    used = {r["station_id"]: r for r in _read("SELECT a.id, a.station_id, a.action, a.alert_id, al.partner_id FROM actions a JOIN alerts al ON al.id = a.alert_id "
                                              "WHERE a.live = 1 AND a.station_id IS NOT NULL")}
    busy = {r["partner_id"]: r["alert"] for r in _read(f"SELECT partner_id, alert FROM alerts WHERE status IN ('New', 'With teams') AND alert NOT IN ({','.join('?' * len(SMALL))})", *SMALL)}
    out = []
    for r in places.values():
        a = math.sin(math.radians(r["lat"] - me["lat"]) / 2) ** 2 + math.cos(math.radians(me["lat"])) * math.cos(math.radians(r["lat"])) * math.sin(math.radians(r["lng"] - me["lng"]) / 2) ** 2
        km = 12742 * math.asin(math.sqrt(a))
        if not 0.05 < km <= 2 or r["id"] == me["parent"] or (r["parent"] or r["id"]) in (me["parent"], me["id"]):
            continue
        u, why = used.get(r["id"]), ""
        if u and u["id"] != action_id:
            why = f"Already selected for {u['action'] if u['alert_id'] == alert['id'] else u['partner_id']}"
        elif r["id"] in busy:
            why = f"Has an alert: {busy[r['id']]}"
        out.append({"id": r["id"], "name": r["name"], "km": round(km, 1), "sbd": r["sbd"], "charged": r["charged"], "why": why})
    return sorted(out, key=lambda s: s["km"])[:8]


def station_name(pid):
    r = _read("SELECT name FROM places WHERE id = ?", pid)
    return f"{pid} {r[0]['name']}" if r else pid


def station_alerts(pid):
    """This station's alerts that aren't done yet, each with what has been sent for it: the sheet's, the ones made by hand, and any a team still has."""
    rows = _read(f"SELECT * FROM alerts WHERE partner_id = ? AND (status = 'With teams' OR (status = 'New' AND (by_hand = 1 OR returned_at <> '' OR window = (SELECT window FROM meta)))) ORDER BY {_ORDER}", pid)
    return [(al, actions(al["id"])) for al in rows]


def station_log(pid, days=7):
    """This station's alerts that someone acted on, newest first, each with everything that was sent for it."""
    since = (now() - timedelta(days=days)).isoformat()
    rows = _read("SELECT * FROM alerts WHERE partner_id = ? AND opened_at >= ? AND (status <> 'New' OR by_hand = 1 OR returned_at <> '') AND status <> 'Cleared' ORDER BY opened_at DESC", pid, since)
    return [(al, _read("SELECT * FROM actions WHERE alert_id = ? ORDER BY id", al["id"])) for al in rows]


# ---------------------------------------------------------------- reading
def version():
    return _read("SELECT version FROM meta")[0]["version"]


_ORDER = "returned_at DESC, priority = '', priority, opened_at"        # sent back first, then P0, P1, P2, then the longest open


def alerts(status):
    return _read(f"SELECT * FROM alerts WHERE status = ? ORDER BY {'closed_at DESC' if status == 'Closed' else _ORDER}", status)


def calls():
    """The calling team's list: every alert from the sheet nobody has acted on, and the ones the control tower gave them. [(alert, task or None)]"""
    given = {r["alert_id"]: r for r in _read("SELECT * FROM actions WHERE team = ? AND status = 'Assigned' AND live = 1", CALLING)}
    rows = _read(f"SELECT * FROM alerts WHERE (status = 'New' AND by_hand = 0 AND returned_at = '') OR id IN ({','.join('?' * len(given))}) ORDER BY {_ORDER}", *given)
    return [(a, given.get(a["id"])) for a in rows]


def regions():
    return [r["region"] for r in _read("SELECT DISTINCT region FROM alerts WHERE region <> '' ORDER BY region")]


def status_counts():
    return {r["status"]: r["n"] for r in _read("SELECT status, COUNT(*) n FROM alerts GROUP BY status")}


def team_counts():
    n = {r["team"]: r["n"] for r in _read("SELECT team, COUNT(*) n FROM actions WHERE status = 'Assigned' AND live = 1 GROUP BY team")}
    return n | {CALLING: len(calls()) + len(to_confirm())}


def actions(alert_id, live=True):
    return _read("SELECT * FROM actions WHERE alert_id = ? AND live >= ? ORDER BY id", alert_id, int(live))


def work(day):
    """What was sent to the three teams that day, and what came back done: [(region, sent_at, done_at or '')]"""
    return _read(f"SELECT al.region, a.sent_at, IIF(a.status = 'Done', a.done_at, '') AS done_at FROM actions a JOIN alerts al ON al.id = a.alert_id "
                 f"WHERE a.team IN ({','.join('?' * len(TEAMS))}) AND (a.sent_at LIKE ? OR a.done_at LIKE ?)", *TEAMS, day + "%", day + "%")


def _with_alert(rows):
    return [(r, _read("SELECT * FROM alerts WHERE id = ?", r["alert_id"])[0]) for r in rows]


def tasks(team):
    return _with_alert(_read("SELECT * FROM actions WHERE team = ? AND status = 'Assigned' AND live = 1 ORDER BY sent_at", team))


def to_confirm():
    """What the teams have finished and the calling team still has to call the station about, longest waiting first."""
    return _with_alert(_read("SELECT * FROM actions WHERE status = ? AND live = 1 ORDER BY ended_at", TO_CONFIRM))


def in_progress():
    """The alerts a team is working on."""
    return _read(f"SELECT * FROM alerts WHERE id IN (SELECT alert_id FROM actions WHERE live = 1 AND status = 'Assigned' AND team IN ({','.join('?' * len(TEAMS))})) ORDER BY {_ORDER}", *TEAMS)


def state(a):
    """Where one sent action stands: the step it is on."""
    if a["status"] == "Assigned":
        return a["stage"] or ("Station selected" if a["action"] == REDIRECT and a["station_id"] else "Not started")
    return a["status"]


def board():
    """What is going on now: ([(alert type, region, where it stands, came back or not)], [(what was sent, region, where it stands)]). Done and Not done are today's."""
    today = now().date().isoformat() + "%"
    rows = _read("SELECT * FROM alerts WHERE status IN ('New', 'With teams') OR (status = 'Closed' AND closed_at LIKE ?)", today)
    busy = {}
    for r in _read(f"SELECT alert_id, status FROM actions WHERE live = 1 AND status IN {OPEN}"):
        busy.setdefault(r["alert_id"], set()).add(r["status"])
    stands = {"New": "Not started", "Closed": "Done"}
    on = [(r["alert"], r["region"], stands.get(r["status"]) or ("Follow-up call" if busy.get(r["id"]) == {TO_CONFIRM} else "In progress"), bool(r["returned_at"]) and r["status"] == "New") for r in rows]
    sent = _read(f"SELECT a.*, al.region FROM actions a JOIN alerts al ON al.id = a.alert_id WHERE a.team IN ({','.join('?' * len(TEAMS))}) AND ((a.live = 1 AND a.status IN {OPEN}) OR a.done_at LIKE ?)", *TEAMS, today)
    return on, [(a["action"], a["region"], state(a)) for a in sent]


def left_untouched():
    """Today's alerts that left the sheet before anyone acted."""
    return _read("SELECT COUNT(*) n FROM alerts WHERE status = 'Cleared' AND window LIKE ?", now().date().isoformat() + "%")[0]["n"]


# ---------------------------------------------------------------- changing
def item(action, team="", text=""):
    return {"action": action, "team": team if action == CUSTOM else ACTIONS[action][0], "text": text.strip()}


def note(alert_id, field, value):
    """The calling team's own columns, saved as they are filled in."""
    if field not in ("ticket_id", "affected", "remarks"):
        raise ValueError(field)
    with _write(quiet=True) as con:
        con.execute(f"UPDATE alerts SET {field} = ? WHERE id = ?", ((value or "").strip(), alert_id))
        _log(con, f"Filled {field}", alert_id, detail=value)


def _send(con, alert_id, items):
    """items: [item(...)]. Runs inside the caller's transaction."""
    al = con.execute("SELECT * FROM alerts WHERE id = ?", (alert_id,)).fetchone()
    if al["status"] in ("Closed", "Cleared"):
        raise Refused("This alert is already closed.")
    open_now = {(r["action"], r["text"]) for r in con.execute("SELECT action, text FROM actions WHERE alert_id = ? AND live = 1 AND status IN ('Assigned', 'To confirm')", (alert_id,))}
    closing = [i for i in items if i["action"] == NONE or (i["action"] == CUSTOM and not i["team"])]
    if any(i["action"] == CUSTOM and not i["text"] for i in items):
        raise Refused("Type the custom response first.")
    if closing:
        if len(items) > 1 or open_now:
            raise Refused("The alert can't be closed while something else is being done.")
        if closing[0]["text"]:
            con.execute("INSERT INTO actions (alert_id, action, team, text, status, sent_at, done_at) VALUES (?,?,'Control tower',?,'Done',?,?)",
                        (alert_id, CUSTOM, closing[0]["text"], now().isoformat(), now().isoformat()))
        _close(con, alert_id)
        _log(con, "Closed", alert_id, detail=closing[0]["text"] or closing[0]["action"])
        return
    for i in items:
        if (i["action"], i["text"]) in open_now:
            raise Refused(f"{i['text'] or i['action']} has already been sent for this alert.")
        cur = con.execute("INSERT INTO actions (alert_id, action, team, text, status, sent_at) VALUES (?,?,?,?,'Assigned',?)",
                          (alert_id, i["action"], i["team"], i["text"], now().isoformat()))
        _log(con, "Sent", alert_id, cur.lastrowid, f"{i['text'] or i['action']} to {i['team']}")
    con.execute("UPDATE alerts SET status = 'With teams', returned_at = '' WHERE id = ?", (alert_id,))


def _close(con, alert_id):
    con.execute("UPDATE actions SET live = 0 WHERE alert_id = ?", (alert_id,))
    con.execute("UPDATE alerts SET status = 'Closed', tried = '', closed_at = ? WHERE id = ?", (now().isoformat(), alert_id))


def _settle(con, alert_id):
    """Once nothing is left to do or to confirm, the alert is done."""
    al = con.execute("SELECT status FROM alerts WHERE id = ?", (alert_id,)).fetchone()
    if al["status"] == "With teams" and not con.execute(f"SELECT 1 FROM actions WHERE alert_id = ? AND live = 1 AND status IN {OPEN}", (alert_id,)).fetchone():
        _close(con, alert_id)


def _task(con, action_id, status="Assigned"):
    r = con.execute("SELECT * FROM actions WHERE id = ? AND live = 1 AND status = ?", (action_id, status)).fetchone()
    if not r:
        raise Refused("This task has already been finished.")
    return r


def new_alert(partner_id, alert, details=""):
    """An entry made by hand."""
    al = all_stations().get(partner_id)
    if not al or not alert.strip():
        raise Refused("Pick a station and an alert.")
    with _write() as con:
        if con.execute("SELECT 1 FROM alerts WHERE partner_id = ? AND alert = ? AND status IN ('New', 'With teams')", (partner_id, alert.strip())).fetchone():
            raise Refused(f"{partner_id} already has an open alert for this.")
        cur = con.execute("INSERT INTO alerts (code, key, partner_id, station, region, alert, opened_at, details, sbd, by_hand) VALUES (?,'',?,?,?,?,?,?,?,1)",
                          (make_code(now().isoformat(), partner_id, alert, True), partner_id, al["name"], al["region"], alert.strip(), now().isoformat(), details.strip(), "" if al["sbd"] is None else f"{al['sbd']:g}"))
        _log(con, "Alert added by hand", cur.lastrowid, detail=f"{partner_id}: {alert.strip()}")


def send(alert_id, items):
    with _write() as con:
        _send(con, alert_id, items)


def send_after_call(alert_id, task_id, items):
    """The calling team redirects the alert. task_id: the control tower's task for them, if there is one."""
    with _write() as con:
        al = con.execute("SELECT * FROM alerts WHERE id = ?", (alert_id,)).fetchone()
        if task_id:
            _task(con, task_id)
            con.execute("UPDATE actions SET status = 'Done', done_at = ?, remarks = ? WHERE id = ?", (now().isoformat(), al["remarks"], task_id))
            _log(con, "Called the station", alert_id, task_id)
        elif al["status"] != "New":
            raise Refused("The control tower has already sent this alert.")
        _send(con, alert_id, items)


def _steps(con, task, **changes):
    """Record the steps a team has clicked: {name: time}, or None to take one back."""
    steps = {k: v for k, v in (json.loads(task["steps"]) | changes).items() if v}
    con.execute("UPDATE actions SET steps = ?, stage = ? WHERE id = ?", (json.dumps(steps), list(steps)[-1] if steps else "", task["id"]))
    return steps


def _over(con, task, remarks=""):
    """A team's part is over: the calling team confirms it next, except for redirecting drivers, which is done."""
    if task["action"] == REDIRECT:
        con.execute("UPDATE actions SET status = 'Done', ended_at = ?, done_at = ?, remarks = ? WHERE id = ?", (now().isoformat(), now().isoformat(), remarks.strip(), task["id"]))
        _settle(con, task["alert_id"])
    else:
        con.execute("UPDATE actions SET status = ?, ended_at = ?, remarks = ? WHERE id = ?", (TO_CONFIRM, now().isoformat(), remarks.strip(), task["id"]))


def select_station(action_id, station):
    """The Choking team chooses where to redirect drivers, or where to take batteries from. The station is held from this moment."""
    with _write() as con:
        task = _task(con, action_id)
        if task["action"] not in (REDIRECT, BATTERIES):
            raise Refused("This task doesn't need a station.")
        if task["action"] == BATTERIES and task["stage"]:
            raise Refused("The task has already been created, so the station can't be changed.")
        if station:
            al = dict(con.execute("SELECT * FROM alerts WHERE id = ?", (task["alert_id"],)).fetchone())
            match = [s for s in nearby(al, action_id) if s["id"] == station]
            if not match or match[0]["why"]:
                raise Refused("That station isn't free any more. Pick another one.")
        con.execute("UPDATE actions SET station_id = ? WHERE id = ?", (station, action_id))
        _log(con, "Station selected" if station else "Station cleared", task["alert_id"], action_id, station)
        _steps(con, task, **{FORM: None})          # the form was for the station before


def step(action_id, name, qty=None):
    """Send batteries now: the next step, in order."""
    with _write() as con:
        task = _task(con, action_id)
        clicked = json.loads(task["steps"])
        if task["action"] != BATTERIES or name != STEPS[len(clicked)]:
            raise Refused("The steps go in order.")
        if name == STEPS[0]:
            if not task["station_id"]:
                al = con.execute("SELECT * FROM alerts WHERE id = ?", (task["alert_id"],)).fetchone()
                if any(not x["why"] for x in nearby(dict(al), action_id)):
                    raise Refused("Select the station to take batteries from first.")
            if not qty or qty < 1:
                raise Refused("Write how many batteries are being sent.")
            con.execute("UPDATE actions SET qty = ? WHERE id = ?", (int(qty), action_id))
        _steps(con, task, **{name: now().isoformat()})
        _log(con, name, task["alert_id"], action_id, f"{int(qty)} batteries" if name == STEPS[0] else "")
        if name == STEPS[-1]:
            _over(con, task)


def form_filled(action_id, yes):
    with _write() as con:
        task = _task(con, action_id)
        if yes and not task["station_id"]:
            raise Refused("Select a station first.")
        _steps(con, task, **{FORM: now().isoformat() if yes else None})
        _log(con, FORM if yes else "Form unticked", task["alert_id"], action_id)


def finish(action_id, remarks=""):
    """The team's end stage."""
    with _write() as con:
        task = _task(con, action_id)
        if task["action"] == BATTERIES:
            raise Refused("Click the steps in order.")
        if task["action"] == REDIRECT:
            if not task["station_id"]:
                raise Refused("Select a station first.")
            if FORM not in json.loads(task["steps"]):
                raise Refused("Fill the form first.")
            _steps(con, task, **{MESSAGE: now().isoformat()})
        _over(con, task, remarks)
        _log(con, MESSAGE if task["action"] == REDIRECT else END.get(task["action"], "Finished"), task["alert_id"], action_id, remarks)


def confirm(action_id, remarks=""):
    """The calling team called the station and it has been done."""
    with _write() as con:
        task = _task(con, action_id, TO_CONFIRM)
        con.execute("UPDATE actions SET status = 'Done', done_at = ?, note = ? WHERE id = ?", (now().isoformat(), remarks.strip(), action_id))
        _log(con, "Follow-up: done", task["alert_id"], action_id, remarks)
        _settle(con, task["alert_id"])


def not_done(action_id, reason, status="Assigned"):
    """The team couldn't do it, or the calling team called and it isn't done: the alert goes back to the top of New. Other teams carry on with theirs."""
    if not reason.strip():
        raise Refused("Say why it wasn't done.")
    with _write() as con:
        task = _task(con, action_id, status)
        con.execute("UPDATE actions SET status = 'Not done', done_at = ?, note = ?, station_id = NULL WHERE id = ?", (now().isoformat(), reason.strip(), action_id))
        con.execute("UPDATE alerts SET status = 'New', returned_at = ? WHERE id = ?", (now().isoformat(), task["alert_id"]))
        _log(con, "Follow-up: not done" if status == TO_CONFIRM else "Not done", task["alert_id"], action_id, reason)
