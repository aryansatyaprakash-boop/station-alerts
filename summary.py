"""Summary page: city, then cluster, then partner station health from the tickets open now, and a station's ticket log. Also each team's own tickets."""

import math
from datetime import datetime, timedelta

import altair as alt
import pandas as pd
import pydeck as pdk
import streamlit as st

import alerts_table
import store
import summary_data as data

RGB = {"Good": [46, 125, 50], "Watch": [249, 168, 37], "Poor": [198, 40, 40]}        # the colours Network Planning uses
HEX = {k: "#%02x%02x%02x" % tuple(v) for k, v in RGB.items()}
INK = {"Good": "green", "Watch": "orange", "Poor": "red"}
LEVELS = ("Poor", "Watch", "Good")


PRIORITY = {"P0": "red", "P1": "orange", "P2": "gray"}


def alert_badge(a):
    """'P0 Send Batteries'"""
    return (f":{PRIORITY[a['priority']]}-badge[{a['priority']}] " if a["priority"] in PRIORITY else "") + a["alert"]


def badge(h):
    return f":{INK[h]}-badge[{h}]"


def mix_bar(row):
    """Share of stations in poor, watch and good health."""
    parts = "".join(f"<div style='width:{row[h] / row.stations:.1%};background:{HEX[h]}'></div>" for h in LEVELS if row[h])
    st.html(f"<div style='display:flex;gap:2px;height:8px;border-radius:4px;overflow:hidden'>{parts}</div>")


def counts(row):
    return " · ".join(f":{INK[h]}[{row[h]} {h.lower()}]" for h in LEVELS)


def when(t):
    return f"{t:%-d %b, %-I:%M %p}"


def span(td):
    m = max(0, int(td.total_seconds() // 60))
    parts = [(m // 1440, "d"), (m % 1440 // 60, "h")] if m >= 1440 else [(m // 60, "h"), (m % 60, "min")]
    return " ".join(f"{n} {u}" for n, u in parts if n) or "0 min"


def team(tags):
    t = [x for x in tags.split(", ") if x]
    return ", ".join(t[:2]) + (f" +{len(t) - 2}" if len(t) > 2 else "") if t else "Team not recorded"


# ---------------------------------------------------------------- one station's last 7 days
TONE = {"late": ("red", "Open, past TAT"), "open": ("orange", "Open, within TAT"), "closed": ("green", "Closed"), "other": ("gray", "Not completed")}
EDGE = {"late": ("#C62828", "#FDF0EF"), "open": ("#F9A825", "#FFF8E6"), "closed": ("#2E7D32", "#F3F9F2"), "other": ("#98A2B3", "#F7F7F5")}       # left edge and fill of a ticket's box
TEAM_INK = {"F-Ops": "blue", "COCO": "violet"}         # the two that get most of them; the rest are gray


def team_badge(tags):
    t = team(tags)
    return f":{next((ink for name, ink in TEAM_INK.items() if name in tags.split(', ')), 'gray')}-badge[{t}]"


def ticket_rows(tickets, moves, now):
    """Real tickets as (time, tone, then the raised, about, went to, status and TAT cells)."""
    out = []
    for t in tickets.itertuples():
        steps = [f"{when(m.at)} {team_badge(m.team)}" + (f" {m.role}" if m.role else "") + f" ({m.who})" for m in moves[moves.task_id == t.task_id].itertuples()]
        if not steps and t.who:
            steps = [f"Now with {team_badge(t.team)}" + (f" {t.role}" if t.role else "") + f" ({t.who})"]
        if t.status in data.CLOSED:
            status, tone, took = "Closed", "closed", f"**Took {span(t.closed_at - t.created_at)}**"
        elif t.is_open:
            status, tone, took = "Open", "late" if t.late else "open", f"**Open for {span(now - t.created_at)}**"
        else:
            status, tone, took = t.status.capitalize(), "other", "**Not completed**"
        tat = [took, f":small[:gray[TAT {span(t.tat - t.created_at)}]]"]
        if status in ("Closed", "Open"):
            over = (t.closed_at if status == "Closed" else now) - t.tat
            tat.append(f":red-badge[Past TAT by {span(over)}]" if t.late else ":green-badge[Within TAT]" if status == "Closed" else f":small[:gray[Due {when(t.tat)}]]")
        out.append((t.created_at, tone, f"**{when(t.created_at)}**  \n:small[:gray[{'Raised by a rider' if t.by_rider else data.SOURCE.get(t.source, t.source)}]]",
                    f"**{t.issue}**  \n:small[:gray[{t.category}]]  \n:small[:gray[{t.slug}]]",
                    "  \n".join(f":small[{s}]" for s in steps) or ":small[:gray[Not assigned yet]]",
                    f":{TONE[tone][0]}-badge[{status}]" + (f"  \n:small[:gray[{when(t.closed_at)}]]" if status == "Closed" else ""), "  \n".join(tat)))
    return out


def sent_lines(acts):
    """What was sent for an alert, one line each."""
    out = []
    for a in acts:
        state = (a["stage"] or "Working on it") if a["status"] == "Assigned" else f"{store.END.get(a['action'], 'Finished')}, follow-up call next" if a["status"] == store.TO_CONFIRM else a["status"]
        out.append(f"{when(datetime.fromisoformat(a['sent_at']))} {team_badge(a['team'])} {a['text'] or a['action']}. {state}" + "".join(f". {x}" for x in (a["note"], a["remarks"]) if x))
    return out


def alert_rows(pid):
    """This app's own finished alerts for the station, in the same shape. The ones still on are shown above the tickets."""
    out = []
    for al, acts in store.station_log(pid):
        if al["status"] != "Closed":
            continue
        at = datetime.fromisoformat(al["opened_at"])
        ended = max((a["done_at"] for a in acts if a["done_at"]), default=None)
        out.append((at, "closed", f"**{when(at)}**  \n:small[:gray[Station Alerts]]", f"**{al['alert']}**  \n:small[:gray[{al['code']}]]  \n:small[:gray[{al['details'] or ''}]]  \n:small[:gray[{al['ticket_id'] or 'No ticket yet'}]]",
                    "  \n".join(f":small[{x}]" for x in sent_lines(acts)) or ":small[:gray[Nothing sent]]", ":green-badge[Closed]", f"**Took {span(datetime.fromisoformat(ended) - at)}**" if ended else ""))
    return out


ALERT_EDGE = {"P0": ("#C62828", "#FDF0EF"), "P1": ("#F2A33A", "#FFF8E6"), "P2": ("#98A2B3", "#F7F7F5")}


def alerts_now(pid):
    """The station's alerts that aren't done yet, above its tickets."""
    rows = store.station_alerts(pid)
    st.markdown("#### Alerts now" + (f" ({len(rows)})" if rows else ""))
    if not rows:
        st.info("No alerts right now.", icon=":material/check_circle:")
        return
    st.html("<style>" + "".join(f"[class*='st-key-an_{k}_']{{background:{fill};border-left:5px solid {edge}!important}}" for k, (edge, fill) in ALERT_EDGE.items()) + "</style>")
    widths = [2.6, 1.2, 2.6, 2]
    for c, n in zip(st.columns(widths), ["Alert", "Since", "What is being done", "Calling team remarks"]):
        c.markdown(f":small[:gray[{n}]]")
    for al, acts in rows:
        at = datetime.fromisoformat(al["opened_at"])
        told = ([f"{al['affected']} batteries affected"] if al["affected"] else []) + ([al["remarks"]] if al["remarks"] else [])
        with st.container(border=True, key=f"an_{al['priority'] if al['priority'] in ALERT_EDGE else 'P2'}_{al['id']}"):
            c = st.columns(widths)
            c[0].markdown(f"{alert_badge(al)}".replace(al["alert"], f"**{al['alert']}**") + f"  \n:small[:gray[{al['code']}]]" * bool(al["code"]) + f"  \n:small[:gray[{plain(al['details'])}]]" * bool(al["details"]) + "  \n:small[:gray[Entered by hand]]" * al["by_hand"])
            c[1].markdown(f"**{when(at)}**  \n:small[:gray[{span(data.ist_now() - at)}]]")
            c[2].markdown("  \n".join(f":small[{x}]" for x in sent_lines(acts)) or ":small[:orange[Nothing sent yet]]")
            c[3].markdown("  \n".join(f":small[{plain(x)}]" for x in told) or ":small[:gray[None]]")


def plain(text):
    """Typed or sheet text, safe inside markdown."""
    return "".join("\\" + c if c in "[]*_`$:~<>#" else c for c in text)


def log_table(rows, key):
    edges = "".join(f"[class*='st-key-tk_{t}_']{{background:{fill};border-left:5px solid {edge}!important}}" for t, (edge, fill) in EDGE.items())
    st.html(f"<style>{edges}</style>")
    widths = [1.1, 2, 3, 1, 1.3]
    for c, n in zip(st.columns(widths), ["Raised", "What about", "Went to", "Status", "Time taken"]):
        c.markdown(f":small[:gray[{n}]]")
    for i, r in enumerate(sorted(rows, key=lambda r: r[0], reverse=True)):
        with st.container(border=True, key=f"tk_{r[1]}_{key}_{i}"):
            for c, text in zip(st.columns(widths), r[2:]):
                c.markdown(text)


@st.dialog("Station alerts and tickets", width="large")
def station_log(pid, row, power, tickets, moves, now, audits):
    st.markdown(f"### {pid} {row['name']}")
    mine = tickets[tickets.partner_id == pid]
    hidden = 0 if audits else int(mine.audit.sum())
    mine = mine if audits else mine[~mine.audit]
    st.caption(f"{row['cluster']}, {row['city']}" + (f". {hidden} field audit ticket{'s' * (hidden != 1)} not shown" if hidden else ""))
    alerts_now(pid)
    st.markdown("#### Tickets")
    recent = mine[mine.created_at >= now - timedelta(days=7)]
    k = st.columns(5)
    n_late = int(mine.over.sum())
    k[0].metric("Open now", int(mine.is_open.sum()))
    k[1].metric(":red[Past TAT now]" if n_late else "Past TAT now", n_late, help="Open now, and past its TAT")
    k[2].metric("Raised in 7 days", len(recent))
    done = recent[recent.closed_at.notna()]
    k[3].metric("Usual time to close", span((done.closed_at - done.created_at).median()) if len(done) else "None closed", help="The middle value of the tickets raised and closed in these 7 days")
    if power is not None:
        k[4].metric("Above 80% SOC now", f"{power.charged} of {power.here}", help=CHARGE_TIP)
    rows = ticket_rows(recent, moves, now) + alert_rows(pid)
    older = mine[mine.is_open & (mine.created_at < now - timedelta(days=7))]
    before = ticket_rows(older, moves, now)
    seen = [r[1] for r in rows + before]
    st.markdown(" &nbsp; ".join(f":{ink}-badge[{seen.count(t)} {name}]" for t, (ink, name) in TONE.items() if t in seen))
    st.markdown("**Last 7 days**")
    if rows:
        log_table(rows, "week")
    else:
        st.info("No tickets in the last 7 days.", icon=":material/check_circle:")
    if before:
        st.markdown("**Still open from before**")
        log_table(before, "before")


# ---------------------------------------------------------------- cluster map
def fit(lat, lng, height=470, width=820):
    """Centre and zoom that show every point."""
    dy = max(lat.max() - lat.min(), 0.03) * 1.25
    dx = max(lng.max() - lng.min(), 0.03) * 1.3
    mid = (lat.max() + lat.min()) / 2
    zoom = min(math.log2(360 * width / 512 / dx), math.log2(180 * height / 512 / dy * math.cos(math.radians(mid)) * 2))
    return pdk.ViewState(latitude=mid, longitude=(lng.max() + lng.min()) / 2, zoom=min(zoom, 13.5))


def cluster_map(rows, clusters, chosen, key):
    hexes = rows.drop_duplicates("hex")[["hex", "cluster"]].copy()
    c = clusters.loc[hexes.cluster]
    hexes["fill"] = [RGB[h] + ([190] if n == chosen else [110]) for h, n in zip(c.health, hexes.cluster)]
    hexes["edge"] = [[26, 35, 126, 255] if n == chosen else [255, 255, 255, 220] for n in hexes.cluster]
    hexes["health"], hexes["n"], hexes["open"], hexes["late"], hexes["alerts"] = [list(c[k]) for k in ("health", "stations", "open", "late", "alerts")]
    dots = rows.reset_index()[["latitude", "longitude", "health"]]
    dots["fill"] = [RGB[h] for h in dots.health]
    names = clusters.reset_index()[["cluster", "lat", "lng"]]
    names = names[(clusters.stations.values > 1) | (names.cluster == chosen)]        # a cluster of one station is named in the tooltip only
    layers = [
        pdk.Layer("H3HexagonLayer", hexes, id="hexes", get_hexagon="hex", get_fill_color="fill", get_line_color="edge", line_width_min_pixels=2, stroked=True, extruded=False, pickable=True, auto_highlight=True),
        pdk.Layer("ScatterplotLayer", dots, id="dots", get_position=["longitude", "latitude"], get_fill_color="fill", get_line_color=[255, 255, 255], stroked=True, line_width_min_pixels=1, get_radius=1, radius_min_pixels=4, radius_max_pixels=4),
        pdk.Layer("TextLayer", names, id="names", get_position=["lng", "lat"], get_text="cluster", get_size=12, get_color=[255, 255, 255], background=True, get_background_color=[26, 35, 126, 215], background_padding=[5, 2], get_pixel_offset=[0, -16]),
    ]
    st.pydeck_chart(pdk.Deck(layers=layers, initial_view_state=fit(rows.latitude, rows.longitude), map_provider="carto", map_style=pdk.map_styles.CARTO_LIGHT, tooltip={"html": "<b>{cluster}</b><br>{health}<br>{n} stations<br>{open} tickets open, {late} past TAT<br>{alerts} alerts now"}),
                    height=470, key=key, on_select="rerun", selection_mode="single-object")


def clicked_cluster(key):
    """The cluster just clicked on the map, once per click."""
    picked = (st.session_state.get(key) or {}).get("selection", {}).get("objects", {}).get("hexes") or []
    name = picked[0].get("cluster") if picked else None
    if name != st.session_state.get("sum_seen"):
        st.session_state.sum_seen = name
        return name
    return None


# ---------------------------------------------------------------- page
def pick_city(city):
    st.session_state.sum_city = city


def get_data():
    """Everything from Databricks, or None with the reason on screen."""
    try:
        return data.load()
    except Exception as e:
        st.error(f"Couldn't get the data from Databricks. {str(e)[:200]}", icon=":material/cloud_off:")
        if st.button("Try again"):
            st.rerun()


CHARGE_TIP = "Batteries at the station now that are above 80% SOC, out of all the batteries at the station now. A battery that hasn't sent its charge in the last hour isn't counted as above 80%."


def get_batteries():
    """Batteries at every station now; empty if Databricks didn't answer."""
    try:
        return data.batteries()
    except Exception as e:
        st.warning(f"Couldn't get the batteries from Databricks. {str(e)[:200]}", icon=":material/cloud_off:")
        return pd.DataFrame(columns=["charged", "here", "deployed"]), None


def number(v, unit=""):
    return "–" if pd.isna(v) else f"{v:.1f}{unit}"


def charge(power, pid):
    """'8 of 10' batteries above 80% SOC, with the number deployed under it."""
    if pid not in power.index:
        return "–"
    b = power.loc[pid]
    return f"**{b.charged}** of {b.here}  \n:small[:gray[{b.deployed} deployed]]"


def sbd_today(r):
    """The estimate for the full day, with what is in so far under it."""
    if pd.isna(r.sbdx):
        return number(r.sbd0) + ("" if pd.isna(r.sbd0) else "  \n:small[:gray[so far]]")
    return f"{r.sbdx:.1f}  \n:small[:gray[{r.sbd0:.1f} so far]]"


def alert_count(r):
    return f"{r.alerts} alert{'s' * (r.alerts != 1)} now" + (f", :red[{r.p0} P0]" if r.p0 else "")


def show(header):
    header("Summary")
    problem = alerts_table.sync()
    if problem:
        st.warning(problem, icon=":material/cloud_off:")
    bar = st.container(horizontal=True, vertical_alignment="center")
    got = get_data()
    if not got:
        return
    stations, tickets, moves, pulled = got
    tickets = data.without_rir(tickets)
    on = store.sheet_alerts()
    mine = {}
    for a in on:
        mine.setdefault(a["partner_id"], []).append(a)
    power, read = get_batteries()
    with bar:
        find = st.selectbox("Find a station", list(stations.sort_values("name").id), index=None, placeholder="Find a partner ID or station", key=f"sum_find_{st.session_state.get('sum_finds', 0)}",
                            format_func=dict(zip(stations.id, stations.id + " " + stations.name)).get, label_visibility="collapsed", width=270)
        audits = st.toggle("Count field audits", key="sum_audits", help="Tickets our own field team raises in audits and projects, such as posters, training and earthing. Off: only tickets raised by the station or by a rider about it.")
        if st.button("Refresh", icon=":material/refresh:", key="sum_refresh"):
            data.refresh()
            st.rerun()
        st.markdown(f":small[:gray[COCO stations, tickets as of {when(pulled)}{f", batteries as of {read:%-I:%M %p}" if read else ""}]]", width="content")

    rows = data.station_table(stations, tickets, pulled, audits, on)
    k = st.columns(4)
    k[0].metric("COCO stations", len(rows), border=True)
    k[1].metric("Tickets open now", int(rows.open.sum()), border=True)
    k[2].metric("Past TAT now", int(rows.late.sum()), border=True, help="Open now, and past its TAT")
    k[3].metric("Alerts now", int(rows.alerts.sum()), border=True, help=f"On in the latest half hour of alerts. {int(rows.p0.sum())} are P0.")
    st.markdown(f":small[:gray[Health is from tickets open now, per station:]] {badge('Poor')} :small[:gray[{data.POOR_LATE}+ past TAT, or {data.POOR_OPEN}+ open]] &nbsp; {badge('Watch')} :small[:gray[{data.WATCH_LATE} past TAT, or {data.WATCH_OPEN}+ open]] &nbsp; {badge('Good')} :small[:gray[fewer]]")

    # ------------------------------------------------ city
    st.markdown("##### City")
    cities = data.rollup(rows, "city").reindex([*data.CITIES, data.OTHER]).dropna(subset="stations")
    whole = ["stations", "open", "late", "alerts", "p0", *LEVELS]
    cities[whole] = cities[whole].astype(int)
    city = st.session_state.setdefault("sum_city", cities.index[0])
    for col, (name, r) in zip(st.columns(len(cities)), cities.iterrows()):
        with col.container(border=True, height="stretch", key=f"city_{name.replace(' ', '_')}"):
            st.markdown(f"**{name}**  \n{badge(r.health)}  \n:small[:gray[{r.stations} stations]]  \n:small[:gray[{r.open} open, {r.late} past TAT]]  \n:small[**{alert_count(r)}**]")
            mix_bar(r)
            st.button("Selected" if name == city else "Select", key=f"sum_city_{name}", type="primary" if name == city else "secondary", on_click=pick_city, args=(name,), width="stretch")

    # ------------------------------------------------ cluster
    here = rows[rows.city == city]
    clusters = data.rollup(here, "cluster").sort_values(["late_avg", "open_avg"], ascending=False)
    map_key, box_key = f"sum_map_{city}", f"sum_cluster_{city}"
    hit = clicked_cluster(map_key)
    if hit in clusters.index:
        st.session_state[box_key] = hit
    if st.session_state.get(box_key) not in clusters.index:
        st.session_state[box_key] = clusters[clusters.stations > 1].index[0] if (clusters.stations > 1).any() else clusters.index[0]
    chosen = st.session_state[box_key]

    st.markdown(f"##### Clusters in {city}")
    left, right = st.columns([2.35, 1], gap="medium")
    with left:
        cluster_map(here, clusters, chosen, map_key)
    with right:
        chosen = st.selectbox("Click a cluster on the map, or pick one", list(clusters.index), key=box_key, format_func=lambda n: f"{n} ({clusters.at[n, 'health']})")
        r = clusters.loc[chosen]
        with st.container(border=True):
            st.markdown(f"**{chosen}** {badge(r.health)}  \n:small[:gray[{r.stations} stations]]")
            mix_bar(r)
            st.markdown(f":small[{counts(r)}]")
            (a, b), (c, d) = st.columns(2), st.columns(2)
            d.metric("Alerts now", r.alerts, help=f"On in the latest half hour of alerts. {r.p0} are P0.")
            a.metric("Tickets open now", r.open)
            b.metric("Past TAT", r.late, help="Open now, and past its TAT")
            c.metric("Raised in 7 days", r.l7)
            kinds = pd.Series([a["alert"] for pid in here.index[here.cluster == chosen] for a in mine.get(pid, [])], dtype=object).value_counts()
            if len(kinds):
                st.markdown(":small[:gray[Alerts now]]  \n" + "  \n".join(f":small[{n}: {i}]" for i, n in kinds.items()))
            t = tickets[tickets.partner_id.isin(here.index[here.cluster == chosen]) & (tickets.created_at >= pulled - timedelta(days=7)) & (audits | ~tickets.audit)]
            if len(t):
                st.markdown(":small[:gray[Most common tickets in 7 days]]  \n" + "  \n".join(f":small[{n}: {i}]" for i, n in t.issue.value_counts().head(3).items()))
    with st.expander("All clusters in a table", icon="📋"):
        st.dataframe(clusters.reset_index()[["cluster", "health", "stations", "open", "late", "l7", "alerts", *LEVELS]], hide_index=True, column_config={
            "cluster": "Cluster", "health": "Health", "stations": "Stations", "open": "Open now", "late": "Past TAT", "l7": "Raised in 7 days", "alerts": "Alerts now", "Poor": "Poor stations", "Watch": "Watch stations", "Good": "Good stations"})

    # ------------------------------------------------ partner stations
    st.markdown(f"##### Stations in {chosen}")
    opened = None
    widths = [0.75, 1.5, 0.75, 1.75, 0.6, 0.65, 0.65, 0.95, 0.85, 0.65, 0.65, 0.75, 1.6]
    names = ["Partner ID", "Station", "Health", "Alerts now", "Open now", "Past TAT", "In 7 days", "Above 80% SOC", "SBD today", "SBD 1 day", "SBD 7 days", "Median wait", "Most common ticket"]
    tips = {"Above 80% SOC": CHARGE_TIP, "In 7 days": "Tickets raised in the last 7 days", "Alerts now": "On in the latest half hour of alerts", "Open now": "Tickets open now", "Past TAT": "Open now, and past its TAT",
            "SBD today": "Estimated for the full day: swaps so far, scaled by how much of a day's swaps this city usually has by this time (last 7 days). Before about 9 AM it is too early, so it shows what is in so far.", "SBD 1 day": "Yesterday", "SBD 7 days": "The last 7 full days", "Median wait": "The middle rider's wait before a swap, last 7 days"}
    with st.container(border=True, key="list", gap="small"):
        for c, n in zip(st.columns(widths), names):
            c.markdown(f":small[:gray[{n}]]", help=tips.get(n))
        for pid, r in here[here.cluster == chosen].sort_values(["late", "open", "l7"], ascending=False).iterrows():
            st.divider()
            c = st.columns(widths, vertical_alignment="center")
            if c[0].button(f"**{pid}**", key=f"sum_open_{pid}", type="tertiary", help="See its tickets"):
                opened = pid
            for box, text in zip(c[1:], (f"**{r['name']}**", badge(r.health), "  \n".join(f":small[{alert_badge(a)}]" for a in mine.get(pid, [])), r.open, f":red[{r.late}]" if r.late else "0", r.l7, charge(power, pid), sbd_today(r), number(r.sbd1), number(r.sbd7), number(r.wait, " min"), f":small[:gray[{r.top}]]" if r.top else "")):
                box.markdown(str(text))

    if find:
        st.session_state.sum_finds = st.session_state.get("sum_finds", 0) + 1        # clears the search box for next time
        opened = find
    if opened:
        station_log(opened, rows.loc[opened], power.loc[opened] if opened in power.index else None, tickets, moves, pulled, audits)


# ---------------------------------------------------------------- one team's tickets
CLOSED_C, OPEN_C = "#2f5bea", "#e07b00"


@st.fragment
def team_tickets(name):
    """Below a team's tasks: every Databricks ticket that is theirs, whether or not it came from an alert."""
    st.markdown(f"##### All {name} tickets, last 7 days")
    got = get_data()
    if not got:
        return
    stations, tickets, _, pulled = got
    info = stations.set_index("id")
    mine = tickets[tickets.ours == name]
    st.caption(f"{data.TEAM_RULE[name]} COCO stations, from Databricks as of {when(pulled)}. Separate from the alerts above.")
    city = st.segmented_control("City", ["All cities", *data.CITIES, data.OTHER], default="All cities", key=f"team_city_{name}", required=True, label_visibility="collapsed")
    if city != "All cities":
        mine = mine[mine.partner_id.map(info.city) == city]
    week = mine[mine.created_at >= pd.Timestamp((pulled - timedelta(days=6)).date())]      # today and the six days before, like the bars
    done = week[week.closed_at.notna()]
    k = st.columns(5)
    k[0].metric("Raised in 7 days", len(week), border=True)
    k[1].metric("Of these, still open", int(week.is_open.sum()), border=True)
    k[2].metric("All open now", int(mine.is_open.sum()), border=True, help="With older tickets that were never closed")
    k[3].metric("All past TAT now", int(mine.over.sum()), border=True, help="Open now, and past its TAT")
    k[4].metric("Closed within TAT", f"{(~done.late).mean():.0%}" if len(done) else "None closed", border=True, help="Of the tickets raised and closed in these 7 days")
    if mine.empty:
        st.info("No tickets.", icon=":material/check_circle:")
        return

    left, right = st.columns(2, gap="medium")
    if len(week):
        days = pd.date_range((pulled - timedelta(days=6)).date(), pulled.date())
        kinds = ["Closed", "Still open"]
        d = week.assign(day=week.created_at.dt.normalize(), kind=week.is_open.map({True: "Still open", False: "Closed"}))
        d = d.groupby(["day", "kind"]).size().reindex(pd.MultiIndex.from_product([days, kinds], names=["day", "kind"]), fill_value=0).rename("n").reset_index()
        d["label"], d["sort"] = d.day.dt.strftime("%-d %b"), d.kind.map({"Closed": 0, "Still open": 1})
        x = alt.X("label:N", sort=[f"{v:%-d %b}" for v in days], title=None, axis=alt.Axis(labelAngle=0, ticks=False, domainColor="#D0D5DD"))
        bars = alt.Chart(d).mark_bar(size=30, stroke="#FBF9F4", strokeWidth=2).encode(
            x=x, y=alt.Y("n:Q", title=None, axis=alt.Axis(grid=True, gridColor="#E9E5DB", domain=False, ticks=False, tickMinStep=1)),
            color=alt.Color("kind:N", scale=alt.Scale(domain=kinds, range=[CLOSED_C, OPEN_C]), legend=alt.Legend(title=None, orient="top")), order="sort:Q",
            tooltip=[alt.Tooltip("label:N", title="Raised"), alt.Tooltip("kind:N", title="Status"), alt.Tooltip("n:Q", title="Tickets")])
        totals = alt.Chart(d.groupby("label", as_index=False).n.sum()).mark_text(dy=-8, color="#344054", fontWeight=600).encode(x=x, y="n:Q", text="n:Q")
        left.markdown("**Raised each day**")
        left.altair_chart((bars + totals).properties(height=260))
    top = mine[mine.is_open].issue.value_counts().head(8).rename_axis("issue").reset_index(name="n")
    if len(top):
        base = alt.Chart(top).encode(y=alt.Y("issue:N", sort="-x", title=None, axis=alt.Axis(labelLimit=270, ticks=False, domain=False)), x=alt.X("n:Q", title=None, axis=None, scale=alt.Scale(domain=[0, int(top.n.max()) * 1.15])),
                                     tooltip=[alt.Tooltip("issue:N", title="Ticket"), alt.Tooltip("n:Q", title="Open now")])
        right.markdown("**All open now, by what they are about**")
        right.altair_chart((base.mark_bar(size=16, color=CLOSED_C, cornerRadiusEnd=4) + base.mark_text(align="left", dx=5, color="#344054").encode(text="n:Q")).properties(height=max(90, 30 * len(top))))

    def table(t, key):
        age = (t.closed_at.where(~t.is_open, pulled) - t.created_at).dt.total_seconds() / 3600
        out = pd.DataFrame({"Ticket ID": t.slug, "Partner ID": t.partner_id, "Station": t.partner_id.map(info["name"]), "City": t.partner_id.map(info.city), "Ticket": t.issue, "Raised": t.created_at,
                            "Status": t.status.map(lambda v: "Open" if v in data.OPEN else "Closed" if v in data.CLOSED else v.capitalize()), "Hours taken": age.round(1), "TAT due": t.tat,
                            "Past TAT": t.late.map({True: "Yes", False: ""}), "With": t.team.map(team)})
        st.dataframe(out.sort_values("Raised", ascending=False), hide_index=True, key=key, column_config={c: st.column_config.DatetimeColumn(c, format="D MMM, h:mm a") for c in ("Raised", "TAT due")}
                     | {"Hours taken": st.column_config.NumberColumn("Hours taken", format="%.1f", help="For an open ticket, the hours so far")})
    open_ = mine[mine.is_open]
    with st.expander(f"All open now ({len(open_)})", icon="📋"):
        table(open_, f"team_open_{name}")
    with st.expander(f"All raised in the last 7 days ({len(week)})", icon="📋"):
        table(week, f"team_week_{name}")
