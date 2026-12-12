"""The alerts: the latest half hour in deltalake.bronze.premise_actioning (loaded every half hour, the same rows as the
Actioning tab of the 'Partner Wise Actioning' sheet), and the hours before it. Read only. The table's Status column is not used.
Its times are India time even where they say +00:00."""

from datetime import datetime, timedelta

import pandas as pd
import streamlit as st

import store
from connectors.databricks import fetch

TABLE = "deltalake.bronze.premise_actioning"
EVERY = 300        # seconds between reads; the table itself moves every half hour


def _text(v):
    """Table values as the app keeps them: text, '' for nothing, 3.0 → '3'."""
    if v is None or (isinstance(v, float) and v != v):
        return ""
    return f"{v:g}" if isinstance(v, float) else str(v)


def _latest():
    """(window, rows) for the last half hour in the table. Yesterday is read too, for just after midnight."""
    df = fetch(f"""
        WITH recent AS (SELECT * FROM {TABLE} WHERE reportDate >= date_sub(current_date(), 1) AND deletedAt IS NULL)
        SELECT * FROM recent WHERE windowStart = (SELECT MAX(windowStart) FROM recent)""")
    if df.empty:
        return "", []
    return df.windowLabel.iloc[0], df.to_dict("records")


def _opened(window, at):
    """'Open since' is only a time, so one later than the window's own start belongs to the day before."""
    start = datetime.strptime(window[:16], "%Y-%m-%d %H:%M")
    try:
        t = datetime.strptime(f"{window[:10]} {at}", "%Y-%m-%d %H:%M")
    except ValueError:
        return start
    return t - timedelta(days=1) if t > start else t


@st.cache_data(ttl=EVERY, show_spinner=False)
def sync():
    """Bring the app up to date with the table. Returns '' or what went wrong."""
    try:
        window, rows = _latest()
    except Exception as e:
        return f"Couldn't read the alerts from Databricks ({type(e).__name__}). Showing the last alerts read."
    if not window:
        return "No alerts in Databricks since yesterday. Showing the last alerts read."
    store.sync(window, [{
        "code": _text(r["alertId"]), "key": _text(r["actionKey"]), "partner_id": _text(r["premiseId"]), "station": _text(r["premiseName"]).strip(),
        "region": _text(r["region"]), "alert": _text(r["action"]), "priority": _text(r["priority"]),
        "opened_at": _opened(window, _text(r["openSince"])).isoformat(), "details": _text(r["reasoning"]), "operators": _text(r["operatorToday"]),
        "sbd": _text(r["sbdL7"]), "send_qty": _text(r["sendQty"]), "pick_from": _text(r["pickFrom"]), "navigate_to": _text(r["navigateTo"]),
    } for r in rows if r["actionKey"]])
    return ""


# ---------------------------------------------------------------- history, for the hourly view
@st.cache_data(ttl=1800, max_entries=2, show_spinner="Reading today's alerts")
def history(window):
    """Every alert for the window's day and the day before, one row per alert and half hour. `window` only says when to read again."""
    since = f"{datetime.strptime(window[:10], '%Y-%m-%d') - timedelta(days=1):%Y-%m-%d}"
    df = fetch(f"""
        SELECT windowLabel AS window, priority, action AS alert, premiseId AS partner_id, premiseName AS station, region, actionKey AS key
        FROM {TABLE} WHERE reportDate >= '{since}' AND deletedAt IS NULL""")
    df = df.fillna("").astype(str)
    df = df[(df.key != "") & df.window.str.match(r"\d{4}-\d\d-\d\d \d\d:")]
    return df.assign(station=df.station.str.strip(), day=df.window.str[:10], hour=df.window.str[11:13].astype(int)).sort_values("window", kind="stable").reset_index(drop=True)
