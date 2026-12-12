"""Hour by hour: what was flagged in each hour, and what was done about it. Sits on top of the Control tower list."""

from datetime import date, timedelta

import altair as alt
import pandas as pd
import streamlit as st

import alerts_table
import store

PRIORITIES = {"P0": "#C62828", "P1": "#F2A33A", "P2": "#A9B0BC"}
ALL = "All regions"
CLOCK = "datum.value % 12 == 0 ? (datum.value == 0 ? '12 AM' : '12 PM') : (datum.value % 12) + (datum.value < 12 ? ' AM' : ' PM')"


def clock(h):
    return f"{h % 12 or 12} {'AM' if h % 24 < 12 else 'PM'}"


def by_hour(df):
    """One row per hour: alerts on, by priority and type, and how many are new or gone since the hour before. `df` has the day before too."""
    keys = {k: set(g.key) for k, g in df.groupby(["day", "hour"])}
    order = sorted(keys)
    last = df.drop_duplicates(["day", "hour", "key"], keep="last")          # an alert flagged in both half hours is one alert
    out = []
    for i, (day, hour) in enumerate(order):
        now, before = keys[day, hour], keys[order[i - 1]] if i else None
        g = last[(last.day == day) & (last.hour == hour)]
        out.append({"day": day, "hour": hour, "alerts": len(now), **g.priority.value_counts().reindex(PRIORITIES, fill_value=0).to_dict(),
                    "new": None if before is None else len(now - before), "gone": None if before is None else len(before - now)})
    return pd.DataFrame(out), last


@st.fragment
def show(region):
    window = store.window()
    if not window:
        return
    try:
        df = alerts_table.history(window)
    except Exception as e:
        st.warning(f"Couldn't read the earlier hours from Databricks ({type(e).__name__}).", icon=":material/cloud_off:")
        return
    today = window[:10]
    yesterday = f"{date.fromisoformat(today) - timedelta(days=1)}"
    with st.container(horizontal=True, vertical_alignment="center"):
        st.markdown("##### Hour by hour", width="content")
        pick = st.segmented_control("Day", ["Today", "Yesterday"], default="Today", key="hr_day", required=True, label_visibility="collapsed")
        latest = st.empty()
    if region != ALL:
        df = df[df.region == region]
    day = today if pick == "Today" else yesterday
    hours, last = by_hour(df) if len(df) else (pd.DataFrame(columns=["day"]), df)
    hours, last = hours[hours.day == day].reset_index(drop=True), last[last.day == day]
    if hours.empty:
        st.info("No alerts for this day.", icon=":material/check_circle:")
        return

    acts = [a for a in store.work(day) if region in (ALL, a["region"])]
    at = lambda field: pd.Series([int(a[field][11:13]) for a in acts if a[field].startswith(day)], dtype=int).value_counts()
    hours["sent"], hours["done"] = hours.hour.map(at("sent_at")).fillna(0).astype(int), hours.hour.map(at("done_at")).fillna(0).astype(int)

    # ------------------------------------------------ the latest hour against the one before
    r, p = hours.iloc[-1], hours.iloc[-2] if len(hours) > 1 else None
    half = pick == "Today" and window.endswith(":30")           # only the first half of this hour is in the sheet yet
    span = f"{clock(r.hour)} to {f'{r.hour % 12 or 12}:30' if half else clock(r.hour + 1)}"
    latest.markdown(f":small[:gray[The boxes are for {span}]]", width="content")
    def change(c):
        """Against the hour before; left out while only half of this hour is in."""
        if p is None or half:
            return {}
        d = int(r[c] - p[c])
        return {"delta": f"{d:+d} from {clock(p.hour)}" if d else f"Same as {clock(p.hour)}", "delta_color": "inverse" if d else "off", "delta_arrow": "auto" if d else "off"}
    count = lambda v: "–" if pd.isna(v) else int(v)
    k = st.columns(6)
    k[0].metric("Alerts", r.alerts, **change("alerts"), border=True, height="stretch", help="Different alerts on at any time in the hour")
    k[1].metric("P0 alerts", r.P0, **change("P0"), border=True, height="stretch")
    k[2].metric("New", count(r.new), border=True, height="stretch", help="Not there in the hour before")
    k[3].metric("Gone", count(r.gone), border=True, height="stretch", help="There in the hour before, not any more")
    k[4].metric("Sent to teams", r.sent, border=True, height="stretch", help="Sent from this app to the Choking team, Field Ops or COCO-OPS")
    k[5].metric("Done by teams", r.done, border=True, height="stretch", help="Confirmed on a follow-up call, or message sent to drivers")

    # ------------------------------------------------ charts
    x = lambda: alt.X("hour:O", title=None, axis=alt.Axis(labelAngle=0, labelExpr=CLOCK, labelOverlap="greedy", ticks=False, domain=False, labelFlush=False, labelBound=False))
    left, right = st.columns([1, 1.25], gap="medium")
    hours["time"] = [f"{clock(h)} to {clock(h + 1)}" for h in hours.hour]
    long = hours.melt(["hour", "time", "alerts"], list(PRIORITIES), "priority", "n")
    bars = alt.Chart(long.assign(o=long.priority.str[1].astype(int))).mark_bar(stroke="#FBF9F4", strokeWidth=1.5).encode(
        x=x(), y=alt.Y("n:Q", title=None, axis=alt.Axis(grid=True, gridColor="#E9E5DB", domain=False, ticks=False, tickMinStep=1, tickCount=4)),
        color=alt.Color("priority:N", scale=alt.Scale(domain=list(PRIORITIES), range=list(PRIORITIES.values())), legend=alt.Legend(title=None, orient="top")), order=alt.Order("o:Q"),
        tooltip=[alt.Tooltip("time:N", title="Hour"), alt.Tooltip("priority:N", title="Priority"), alt.Tooltip("n:Q", title="Alerts"), alt.Tooltip("alerts:Q", title="All alerts")])
    totals = alt.Chart(hours).mark_text(dy=-7, fontSize=10, color="#344054").encode(x=x(), y="alerts:Q", text="alerts:Q")
    left.markdown("**Alerts each hour, by priority**")
    left.altair_chart((bars + totals).properties(height=270))

    kinds = last.groupby("alert").size().sort_values(ascending=False)
    heat = last.groupby(["alert", "hour"]).size().reindex(pd.MultiIndex.from_product([kinds.index, hours.hour], names=["alert", "hour"]), fill_value=0).rename("n").reset_index()
    heat["time"] = heat.hour.map(dict(zip(hours.hour, hours.time)))
    heat["share"] = heat.n / heat.groupby("alert").n.transform("max")
    base = alt.Chart(heat).encode(x=x(), y=alt.Y("alert:N", sort=list(kinds.index), title=None, axis=alt.Axis(ticks=False, domain=False, labelFlush=False, labelBound=False, labelLimit=180)),
                                  tooltip=[alt.Tooltip("alert:N", title="Alert"), alt.Tooltip("time:N", title="Hour"), alt.Tooltip("n:Q", title="Alerts")])
    cells = base.mark_rect(stroke="#FBF9F4", strokeWidth=2, cornerRadius=3).encode(color=alt.Color("share:Q", scale=alt.Scale(domain=[0, 1], range=["#EEF2FF", "#2f5bea"]), legend=None))
    words = base.transform_filter("datum.n > 0").mark_text(fontSize=10).encode(text="n:Q", color=alt.condition("datum.share > 0.6", alt.value("#FFFFFF"), alt.value("#344054")))
    right.markdown("**Alerts each hour, by type** &nbsp; :small[:gray[Darker: a busier hour for that alert]]")
    right.altair_chart((cells + words).properties(height=270))

    # ------------------------------------------------ tables
    with st.expander("Hour by hour in a table", icon="📋"):
        types = heat.pivot(index="hour", columns="alert", values="n")[list(kinds.index)].reset_index()
        t = hours.iloc[::-1].merge(types, on="hour").assign(hour=lambda d: d.time).drop(columns=["day", "time"])
        st.dataframe(t, hide_index=True, key="hr_table", column_config={"hour": "Hour", "alerts": "Alerts", "new": "New", "gone": "Gone", "sent": "Sent to teams", "done": "Done by teams"})
    with st.expander("Stations flagged in the most hours", icon="📋"):
        g = last.sort_values("hour").groupby("key")
        t = pd.DataFrame({"Partner ID": g.partner_id.last(), "Station": g.station.last(), "Alert": g.alert.last(), "Priority": g.priority.last(), "Hours": g.hour.nunique(),
                          "Last seen": g.hour.max()}).sort_values(["Hours", "Priority", "Last seen"], ascending=[False, True, False])
        t["Last seen"] = [f"{clock(h)} to {clock(h + 1)}" for h in t["Last seen"]]
        st.dataframe(t, hide_index=True, key="hr_stations", column_config={"Hours": st.column_config.NumberColumn("Hours", help=f"Out of {len(hours)} hours so far. Priority is from the last hour it was seen." if pick == "Today" else f"Out of {len(hours)} hours that day.")})
    st.space("small")
