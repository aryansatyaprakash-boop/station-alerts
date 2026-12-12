"""Databricks data for the Summary page and the team pages: active COCO stations, their tickets and who each ticket went to."""

import json
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import h3
import numpy as np
import pandas as pd
import streamlit as st
from scipy.cluster.hierarchy import fcluster, linkage
from scipy.spatial.distance import pdist

import store
from connectors import databricks

SNAP = store.HOME / "data"      # last pull, so the app opens without waiting
DAYS = 7                   # every ticket raised in these days
OLD_DAYS = 90              # and the ones still open from before, this far back
RES = 7                    # H3 cell size, the same one Network Planning uses
CLUSTER_KM = 5             # a cluster is never wider than this
CITIES = ["Bengaluru", "Mumbai", "Delhi", "Gurgaon", "Noida", "Ghaziabad"]      # the rest are grouped
OTHER = "Other cities"
REGION = {"Bengaluru": "Bangalore", "Delhi": "Delhi NCR", "Gurgaon": "Delhi NCR", "Noida": "Delhi NCR", "Ghaziabad": "Delhi NCR"}   # city -> the region the alerts sheet uses
MIN_SHARE = 0.15           # today's SBD isn't estimated until this much of a day's swaps is usually in (about 9 AM); before that it is too rough
AUDIT = ("Field-Team", "QSAT-Recon")        # raised by our own field audits and projects, not by the station
SOURCE = {"Inbound": "Station called in", "partnerApp": "Partner app", "Outbound": "Our outbound call", "Whatsapp": "WhatsApp", "Field-Team": "Field team", "QSAT-Recon": "Field audit"}
CLOSED = {"completed", "qc_started", "qc_passed", "qc_failed"}
OPEN = {"created", "assigned", "started", "rejected", "reattempt"}

# Health comes from the tickets open right now. Proposed cut-offs, per station (a cluster or city uses its average).
WATCH_OPEN, POOR_OPEN = 2, 5       # tickets open
WATCH_LATE, POOR_LATE = 1, 2       # of those, past TAT

# Which Databricks tickets each team sees. Databricks has no Choking or COCO-OPS team, so theirs go by what the ticket is about.
NOT_WAIVER = "Driver Waiver"       # refunds, handled by DSC
CHOKING_ISSUES = r"battery unavailable|batteries not available|battery preference unavailable|denied to provide charged|denied to provide the battery|^wait\b"
COCO_OPS_ISSUES = r"^station closed|station closed without|operator unavailable|operator found sleeping|^dsk closed|(?:swap|activation) denied by partner"
TEAM_RULE = {
    store.CHOKING: "Tickets about no charged batteries or waiting.",
    store.COCO_OPS: "Tickets about a closed station, a missing or sleeping operator, or a swap refused at the station.",
    store.FIELD: "Every other ticket assigned to F-Ops.",
}

ACTIVE = "p.status = 'active' AND p.deployedBatteries > 0 AND p.partnerType = 'bsSwapStation'"

# Batteries at each station now, and how many are above 80% SOC. Pings are stamped in IST but read as UTC, so "+ 270 minutes" is an hour ago.
CHARGE = """SELECT b.occupant, COUNT(*) AS here, COUNT_IF(i.soc > 80) AS charged
            FROM deltalake.bronze.batteries b
            LEFT JOIN deltalake.silver.iot_events_latest i ON i.deviceID = UPPER(b.iotDeviceNo) AND i.ts >= current_timestamp() + INTERVAL 270 MINUTES
            WHERE b.deletedAt IS NULL AND NOT COALESCE(b.isMisplaced, false) GROUP BY 1"""


def _fetch(sql):
    return databricks.fetch(sql)


def ist_now():
    return datetime.now(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None)


def _ist(s):
    return pd.to_datetime(s, utc=True).dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)


def _details(s):
    d = json.loads(s) if isinstance(s, str) and s.strip() else {}
    return ", ".join(d.get("team_tags") or []), re.sub(r"(?<=[a-z])(?=[A-Z])", " ", d.get("role") or "").lower()


def short_name(name):
    """'Swap Station Andheri East 2' -> 'Andheri East 2'."""
    n = re.sub(r"\(.*?\)|maas hub.*|-?\s*mas\d+.*", "", str(name), flags=re.I)
    n = re.sub(r"^[\s\-_:]*((smart|swap|battery smart)?\s*(swap|smart)?\s*(swapping)?\s*station|coco)?[\s\-_:]*(coco)?[\s\-_:]*", "", n, flags=re.I)
    n = re.sub(r"\s+", " ", n.replace("_", " ")).strip(" -,") or str(name).strip()
    return " ".join(w if re.fullmatch(r"[B-DF-HJ-NP-TV-Z]{2,3}|ITI|IIT|ESI|GM", w) else w[:1].upper() + w[1:].lower() if w.isupper() or w.islower() else w for w in n.split())


def cluster_name(station):
    """The station's locality: up to three words, without its machine number ('Andheri East 2' -> 'Andheri East', but 'Sector 52' stays)."""
    out = []
    for w in re.sub(r"^station\s+|\s+coco\b.*", "", station.split(",")[0], flags=re.I).replace("-", " ").split():
        numbered = bool(out) and out[-1].lower().rstrip(".") in ("sec", "sector", "phase", "no", "block")
        if len(out) == 3 and not numbered or (w.isdigit() and not numbered):
            break
        out.append(w)
    return " ".join(out) or station


def _clusters(s):
    """Neighbouring H3 cells grouped so no cluster is wider than CLUSTER_KM; named after its most central station."""
    s["hex"] = [h3.latlng_to_cell(a, b, RES) for a, b in zip(s.latitude, s.longitude)]
    s["cluster"] = ""
    for city, g in s.groupby("city"):
        km = np.c_[g.latitude * 111.3, g.longitude * 111.3 * np.cos(np.radians(g.latitude))]
        hexes = g.assign(y=km[:, 0], x=km[:, 1]).groupby("hex")[["y", "x"]].mean()
        label = fcluster(linkage(pdist(hexes), "complete"), CLUSTER_KM, "distance") if len(hexes) > 1 else np.ones(1, int)
        group = g["hex"].map(dict(zip(hexes.index, label)))
        used = set()
        for c in sorted(group.unique()):
            at = group[group == c].index
            pts = pd.DataFrame(km, index=g.index).loc[at]
            order = ((pts - pts.mean()) ** 2).sum(axis=1).sort_values().index
            names = [cluster_name(s.at[i, "name"]) for i in order]
            name = next((n for n in names if n not in used), f"{names[0]} 2")
            used.add(name)
            s.loc[at, "cluster"] = name
    return s


@st.cache_data(ttl=600, show_spinner="Getting stations and tickets, about a minute")
def load():
    """(stations, tickets, who each ticket went to, time pulled). Pulled again once it is an hour old."""
    files = [SNAP / f"{n}.parquet" for n in ("stations", "tickets", "moves")]
    if all(f.exists() for f in files) and "sbdx" in pd.read_parquet(files[0]).columns and (pulled := datetime.fromtimestamp(files[-1].stat().st_mtime, ZoneInfo("Asia/Kolkata")).replace(tzinfo=None)) > ist_now() - timedelta(hours=1):
        out = [pd.read_parquet(f) for f in files]
        if not store.all_stations():          # a new database: the Choking team's nearby stations come from here
            store.save_stations(out[0])
        return *out, pulled
    out = _pull(ist_now())
    SNAP.mkdir(exist_ok=True)
    for f, d in zip(files, out):
        d.to_parquet(f)
    store.save_stations(out[0])
    return *out, ist_now()


@st.cache_data(ttl=300, show_spinner="Getting batteries")
def batteries():
    """(charged, here and deployed for every station, time read). Read again every 5 minutes."""
    b = _fetch(f"SELECT p.id, COALESCE(b.charged, 0) AS charged, COALESCE(b.here, 0) AS here, p.deployedBatteries AS deployed FROM deltalake.bronze.partners p LEFT JOIN ({CHARGE}) b ON b.occupant = p.id WHERE {ACTIVE}")
    return b.set_index("id").astype(int), ist_now()


def refresh():
    batteries.clear()
    for f in SNAP.glob("*.parquet"):
        f.unlink()
    load.clear()


@st.cache_data(ttl=120, show_spinner=False)
def ticket(ticket_id):
    """A ticket typed by the calling team, as it stood at the last pull (None: not there)."""
    f, n = SNAP / "tickets.parquet", ticket_id.strip().upper().rsplit("-", 1)[-1]
    if not f.exists() or len(n) < 5:
        return None
    t = pd.read_parquet(f)
    hit = t[t.slug.str.endswith("-" + n)]
    return hit.iloc[0].to_dict() if len(hit) else None


def _pull(now):
    start = now - timedelta(days=DAYS)
    utc = lambda t: f"{t - timedelta(minutes=330):%Y-%m-%d %H:%M:%S}"
    today = f"{now:%Y-%m-%d}"

    s = _fetch(f"""
        SELECT p.id, p.name AS full_name, p.latitude, p.longitude, p.parentPartnerId AS parent, z.name AS zone, c.name AS city,
               x.swaps / g.deployed AS sbd0, g.sbd1, g.sbd7, w.wait, b.charged
        FROM deltalake.bronze.partners p
        LEFT JOIN deltalake.bronze.zones z ON z.id = p.zoneId
        LEFT JOIN deltalake.bronze.cities c ON c.id = z.cityId
        LEFT JOIN (SELECT partnerId, SUM(Swaps) / SUM(actualBatteries) AS sbd7, MAX(actualBatteries) FILTER (WHERE d = 1) AS deployed, MAX(SBD) FILTER (WHERE d = 1) AS sbd1
                   FROM (SELECT *, DATEDIFF('{today}', CAST(date AS DATE)) AS d FROM deltalake.silver.partner_growth_raw WHERE date >= DATE_SUB('{today}', 7) AND date < '{today}')
                   WHERE actualBatteries > 0 GROUP BY 1) g ON g.partnerId = p.id
        LEFT JOIN (SELECT partnerId, SUM(swaps) AS swaps FROM deltalake.bronze.transactions WHERE date = '{today}' AND deletedAt IS NULL GROUP BY 1) x ON x.partnerId = p.id
        LEFT JOIN (SELECT partnerId, percentile(sec, 0.5) / 60 AS wait
                   FROM (SELECT partnerId, txnId, MAX(chokingDuration) AS sec FROM deltalake.silver.transaction_waiting_time WHERE createdAt >= DATE_SUB('{today}', 7) GROUP BY 1, 2)
                   GROUP BY 1) w ON w.partnerId = p.id
        LEFT JOIN ({CHARGE}) b ON b.occupant = p.id
        WHERE {ACTIVE} AND p.latitude IS NOT NULL""")
    assert s.id.is_unique, "duplicate station rows: a join fanned out"
    s["name"] = s.full_name.map(short_name)
    s["city"] = s.city.mask(s.zone == "South Delhi", "Delhi")
    s["city"] = s.city.where(s.city.isin(CITIES), OTHER)
    s[["latitude", "longitude"]] = s[["latitude", "longitude"]].astype(float)
    # today's SBD for the full day: so far, scaled by how much of a day's swaps the city usually has by this time
    s["sbdx"], s["sbd_at"] = np.nan, pd.NaT
    second = "unix_timestamp(createdAt) + 19800 - unix_timestamp(CAST(date AS TIMESTAMP))"
    at = _fetch(f"SELECT MAX({second}) AS sec FROM deltalake.bronze.transactions WHERE date = '{today}' AND deletedAt IS NULL").sec.iloc[0]
    if pd.notna(at):
        d = _fetch(f"""SELECT partnerId AS id, SUM(swaps) AS full, SUM(swaps) FILTER (WHERE {second} <= {int(at)}) AS upto FROM deltalake.bronze.transactions
                       WHERE date >= DATE_SUB('{today}', 7) AND date < '{today}' AND deletedAt IS NULL GROUP BY 1""").set_index("id").astype(float)
        d = d[d.index.isin(s.id)].assign(city=lambda x: x.index.map(s.set_index("id").city))
        by_city = d.groupby("city")[["full", "upto"]].sum()
        share = s.city.map(by_city.upto / by_city.full).mask(s.city == OTHER, d.upto.sum() / d.full.sum())       # too few stations there
        s["sbdx"] = (pd.to_numeric(s.sbd0).astype(float) / share).where(share >= MIN_SHARE)
        s["sbd_at"] = pd.Timestamp(today) + timedelta(seconds=int(at))
    for c in ("sbd0", "sbd1", "sbd7", "sbdx", "wait"):
        s[c] = pd.to_numeric(s[c]).astype(float).round(1)
    s = _clusters(s)

    # tickets about the station: raised by it, or by a rider about it
    t = _fetch(f"""
        SELECT t.slug, t.task_id, p.id AS partner_id, t.complainant_type = 1 AS by_rider, t.source, t.created_at, t.tat, c.name AS category, i.name AS issue,
               o.status, o.completed_at, o.assignee_employee_id AS who, o.assignee_details
        FROM deltalake.bronze.tickets t
        JOIN deltalake.bronze.partners p ON p.id = IF(t.complainant_type = 0, t.complainant_id, t.partner_id) AND {ACTIVE}
        LEFT JOIN deltalake.bronze.ops_tasks o ON o.id = t.task_id
        LEFT JOIN deltalake.bronze.issues i ON i.id = t.issue_id
        LEFT JOIN deltalake.bronze.issue_categories c ON c.id = i.issue_category_id
        WHERE t.complainant_type IN (0, 1) AND t.deleted_at IS NULL AND t.created_at >= '{utc(now - timedelta(days=OLD_DAYS))}'
          AND (t.created_at >= '{utc(start)}' OR o.status IN ({', '.join(f"'{x}'" for x in sorted(OPEN))}))""")
    assert t.slug.is_unique, "duplicate ticket rows: a join fanned out"
    for c in ("created_at", "tat", "completed_at"):
        t[c] = _ist(t[c])
    t["issue"], t["category"] = t.issue.fillna("Not recorded").str.strip(), t.category.fillna("").str.strip()
    t["team"], t["role"] = zip(*t.assignee_details.map(_details))
    t["status"] = t.status.fillna("not recorded")          # a ticket so new that its task isn't in Databricks yet
    t["closed_at"] = t.completed_at.where(t.status.isin(CLOSED))
    t["is_open"] = t.status.isin(OPEN)
    t["late"] = t.closed_at.fillna(pd.Timestamp(now)).gt(t.tat) & (t.is_open | t.closed_at.notna())
    t["over"] = t.is_open & t.late          # open now and past TAT
    t["audit"] = t.source.isin(AUDIT)
    waiver = t.category.eq(NOT_WAIVER)
    t["ours"] = np.select([~waiver & t.issue.str.contains(CHOKING_ISSUES, case=False), ~waiver & t.issue.str.contains(COCO_OPS_ISSUES, case=False), t.team.str.contains(r"\bF-Ops\b")],
                          [store.CHOKING, store.COCO_OPS, store.FIELD], default="")

    ids = ", ".join(str(int(x)) for x in t.task_id.dropna().unique()) or "NULL"
    # only these days: going further back in the log takes minutes
    moves = _fetch(f"""
        SELECT l.loggable_id AS task_id, l.to_value AS who, l.created_at AS at FROM deltalake.bronze.logs l
        WHERE l.loggable_type = 'Task' AND l.attr = 'Assignee' AND l.to_value IS NOT NULL AND l.date >= '{start:%Y-%m-%d}'
          AND l.loggable_id IN ({ids})""")
    moves["at"] = _ist(moves["at"])
    moves = moves.sort_values("at", kind="stable")
    moves = moves[moves.who.ne(moves.groupby("task_id").who.shift())]       # the same person twice in a row is one step

    people = {w: (a, b) for w, a, b in zip(t.who, t.team, t.role) if a}
    missing = sorted(set(moves.who) - set(people))
    if missing:
        ids = ", ".join("'" + re.sub(r"[^A-Za-z0-9\-]", "", m) + "'" for m in missing)
        more = _fetch(f"""SELECT o.assignee_employee_id AS who, MAX(o.assignee_details) AS d FROM deltalake.bronze.tickets t JOIN deltalake.bronze.ops_tasks o ON o.id = t.task_id
                          WHERE t.created_at >= current_timestamp() - INTERVAL 60 DAYS AND o.assignee_employee_id IN ({ids}) GROUP BY 1""")
        people |= {w: _details(d) for w, d in zip(more.who, more.d)}
    moves["team"] = [people.get(w, ("", ""))[0] for w in moves.who]
    moves["role"] = [people.get(w, ("", ""))[1] for w in moves.who]
    return s, t.drop(columns=["assignee_details"]), moves


# ---------------------------------------------------------------- health
def level(open_, late):
    if late >= POOR_LATE or open_ >= POOR_OPEN:
        return "Poor"
    return "Watch" if late >= WATCH_LATE or open_ >= WATCH_OPEN else "Good"


def without_rir(t):
    """RIR tickets are left out of Summary."""
    return t[~(t.issue.str.contains(r"\bRIR\b") | t.category.str.contains(r"\bRIR\b"))]


def station_table(s, t, now, audits, alerts):
    """One row per station: tickets open now, past TAT, raised in 7 days, health, and its alerts in the sheet now."""
    t = t if audits else t[~t.audit]
    week = t[t.created_at >= now - timedelta(days=7)].groupby("partner_id")
    g = t.groupby("partner_id")
    out = s.set_index("id").assign(open=g.is_open.sum(), late=g.over.sum(), l7=week.size(), top=week.issue.agg(lambda x: x.value_counts().index[0]))
    n = pd.Series([a["partner_id"] for a in alerts], dtype=object).value_counts()
    p0 = pd.Series([a["partner_id"] for a in alerts if a["priority"] == "P0"], dtype=object).value_counts()
    out["alerts"], out["p0"] = out.index.map(n), out.index.map(p0)
    out[["open", "late", "l7", "alerts", "p0"]] = out[["open", "late", "l7", "alerts", "p0"]].fillna(0).astype(int)
    out["top"] = out.top.fillna("")
    out["health"] = [level(o, l) for o, l in zip(out.open, out.late)]
    return out


def rollup(st_rows, by):
    g = st_rows.groupby(by)
    out = g.agg(stations=("open", "size"), open=("open", "sum"), late=("late", "sum"), l7=("l7", "sum"), alerts=("alerts", "sum"), p0=("p0", "sum"), lat=("latitude", "mean"), lng=("longitude", "mean"))
    for h in ("Poor", "Watch", "Good"):
        out[h] = g.health.agg(lambda x, h=h: int((x == h).sum()))
    out["open_avg"], out["late_avg"] = out.open / out.stations, out.late / out.stations
    out["health"] = [level(o, l) for o, l in zip(out.open_avg, out.late_avg)]
    return out
