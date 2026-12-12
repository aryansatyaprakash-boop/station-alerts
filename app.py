"""Station Alerts. Alerts come from deltalake.bronze.premise_actioning, tickets from Databricks; what people do here is saved in SQLite and copied to Databricks (sync.py). Run: streamlit run app.py"""

import base64
import json
import re
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path

import streamlit as st

import alerts_table
import auth
import hourly
import status_now
import store
import summary
import summary_data
import sync
from store import ACTIONS, AFFECTED, ALERT_TYPES, BATTERIES, CALL, CALLING, CHOKING, CUSTOM, END, FORM, MESSAGE, NONE, NOT_CONFIRMED, NOT_DONE, NOT_YET, REDIRECT, STEPS, TO_CONFIRM, Refused

LOGO = Path(__file__).resolve().parent / "assets" / "bslogo.webp"
st.set_page_config(page_title="Station Alerts", page_icon=":material/notifications:", layout="wide", initial_sidebar_state=230)
user = auth.login()
store.ensure()


@st.cache_resource(show_spinner="Loading the saved alerts from Databricks")
def started():
    """Once per server start. Not cached if it fails, so the next visit tries again."""
    sync.start()
    return True


try:
    started()
except Exception as e:
    st.error(f"Couldn't load the saved alerts from Databricks, so the app can't open yet. {str(e)[:200]}", icon=":material/cloud_off:")
    if st.button("Try again"):
        st.rerun()
    st.stop()


# ---------------------------------------------------------------- look (header copied from RiderX)
@st.cache_data
def logo_uri():
    return "data:image/webp;base64," + base64.b64encode(LOGO.read_bytes()).decode()


def header(window):
    st.html(
        "<style>.block-container,[data-testid='stMainBlockContainer']{padding:4.2rem 2rem 3rem;max-width:1580px}"
        ".st-key-list{background:#fff;padding:10px 18px 14px}.st-key-list button p{white-space:nowrap}.st-key-list button[kind='tertiary'] p{color:#01109f;text-decoration:underline}.st-key-list hr{margin:2px 0 6px!important}.st-key-list [data-testid='stMarkdownContainer'] p{line-height:1.4}"
        "section[data-testid='stSidebar']{background:#F4F0E7}"
        ".hdr{position:relative;overflow:hidden;border-radius:16px;padding:18px 26px;background:linear-gradient(112deg,#000b6b 0%,#01109f 55%,#1a2ac4 100%);"
        "box-shadow:0 8px 24px rgba(1,16,159,.16);display:flex;align-items:center;justify-content:space-between;gap:24px}"
        ".hdr::before{content:'';position:absolute;top:0;left:0;right:0;height:3px;background:linear-gradient(90deg,#5f7bff 0%,#3f5fe8 45%,#00ce7d 100%)}"
        ".hdr-t{color:#fff;font-size:30px;font-weight:800;letter-spacing:-.02em;line-height:1.15}.hdr-s{color:rgba(255,255,255,.8);font-size:14px;margin-top:2px}"
        ".hdr-l{background:#fff;border-radius:12px;padding:10px 14px;display:flex}.hdr-l img{height:30px;display:block}</style>"
        f"<div class='hdr'><div><div class='hdr-t'>Station Alerts</div><div class='hdr-s'>{window}</div></div>"
        f"<div class='hdr-l'><img src='{logo_uri()}' alt='Battery Smart'></div></div>")


# ---------------------------------------------------------------- small helpers
def when(iso):
    t = datetime.fromisoformat(iso)
    return f"{t:%-I:%M %p}" if t.date() == datetime.now().date() else f"{t:%-d %b, %-I:%M %p}"


def ago(iso):
    m = max(0, int((datetime.now() - datetime.fromisoformat(iso)).total_seconds() // 60))
    return f"{m} min" if m < 60 else f"{m // 60} h {m % 60} min"


def cell(box, main, *subs):
    box.markdown(f"**{main}**" + "".join(f"  \n:small[:gray[{s}]]" for s in subs if s))


def do(change, *args, done="", **kwargs):
    """Make a change, then redraw; a rule that stops it is shown instead."""
    try:
        change(*args, **kwargs)
        st.session_state.flash = (done, ":material/check:") if done else None
    except Refused as e:
        st.session_state.flash = (str(e), ":material/error:")
    st.rerun()


PRIORITY = {"P0": "red", "P1": "orange", "P2": "gray"}


def ticket_cell(box, al):
    """The ticket the calling team made, and where it stands in Databricks."""
    if not al["ticket_id"]:
        return cell(box, "No ticket")
    t = summary_data.ticket(al["ticket_id"])
    if not t:
        return cell(box, al["ticket_id"], "Not in Databricks yet")
    status = "Open" if t["is_open"] else "Closed" if t["status"] in summary_data.CLOSED else t["status"].capitalize()
    cell(box, al["ticket_id"], f"Made {when(t['created_at'].isoformat())}", f"{status}, with {summary.team(t['team'])}" + (", past TAT" if t["over"] else ""))


def alert_cells(cols, al):
    """Partner ID, station, alert."""
    cell(cols[0], al["partner_id"])
    cell(cols[1], al["station"], al["region"])
    badge = f":{PRIORITY[al['priority']]}-badge[{al['priority']}] " if al["priority"] in PRIORITY else ""
    cols[2].markdown(f"{badge}**{al['alert']}**" + "".join(f"  \n:small[:gray[{clean(x)}]]" for x in (al["code"], al["details"], "Entered by hand" if al["by_hand"] else "") if x))


def clean(text):
    """Sheet text, safe inside markdown."""
    return "".join("\\" + c if c in "[]*_`$:~<>#" else c for c in text)


def since_cell(box, al):
    cell(box, when(al["opened_at"]), "" if al["status"] == "Closed" else ago(al["opened_at"]))


def call_cell(box, al):
    """What the calling team filled in."""
    parts = ([f"**{al['affected']}** batteries affected"] if al["affected"] else []) + ([clean(al["remarks"])] if al["remarks"] else [])
    box.markdown("  \n".join(f":small[{x}]" for x in parts) or ":small[:gray[Not called yet]]")


def head(widths, names):
    for c, n in zip(st.columns(widths), names):
        c.markdown(f":small[:gray[{n}]]")


def station_cards(stations, selected, key):
    """Nearby stations as cards; returns the one clicked ('' = the selected one was cleared)."""
    clicked = None
    power, _ = summary.get_batteries()
    cols = st.columns(4)
    for i, s in enumerate(stations):
        with cols[i % 4].container(border=True, height="stretch"):
            mine = s["id"] == selected
            sbd = "SBD not known" if s["sbd"] is None else f"SBD {s['sbd']:g}"
            b = power.loc[s["id"]] if s["id"] in power.index else None
            full = "Charge not known" if b is None else f"{b.charged} of {b.here} above 80% SOC"
            st.markdown(f"**{s['name']}** {s['id']}  \n**{sbd}**  \n**{full}**  \n:small[:gray[{s['km']} km away]]")
            label = "Selected" if mine else s["why"] or "Select"
            if st.button(label, key=f"{key}_{s['id']}", type="primary" if mine else "secondary", disabled=bool(s["why"]) and not mine,
                         icon=":material/check:" if mine else None, width="stretch"):
                clicked = "" if mine else s["id"]
    return clicked


def name_of(a):
    return a["text"] or a["action"]


def steps_of(a):
    return json.loads(a["steps"] or "{}")


def outcome(a):
    """What was sent, in words: '5 batteries from P6210 X', 'To P5257 X'."""
    place = store.station_name(a["station_id"]) if a["station_id"] else ""
    if a["action"] == BATTERIES:
        return (f"{a['qty']} batteries" if a["qty"] else "Batteries") + (f" from {place}" if place else "")
    return f"To {place}" if a["action"] == REDIRECT and place else ""


def action_line(a):
    """One sent action, as the control tower sees it."""
    if a["status"] == "Not done":
        return f"**{name_of(a)}**  \n:small[:red[{a['team']}: Not done. {clean(a['note'])}]]"
    steps = steps_of(a)
    if a["status"] == "Done":
        state = f"Done {when(a['done_at'])}"
    elif a["status"] == TO_CONFIRM:
        state = f"{END.get(a['action'], 'Finished')} {when(a['ended_at'])}. :violet[Follow-up call next]"
    elif a["stage"]:
        state = f"{a['stage']} {when(steps[a['stage']])}"
    elif a["action"] == REDIRECT:
        state = "Sending the message" if a["station_id"] else "Choosing the station"
    else:
        state = ("Not started" if a["station_id"] else "Choosing the station") if a["action"] == BATTERIES else "Working on it"
    what = outcome(a)
    return f"**{name_of(a)}**  \n:small[:gray[{a['team']}: {state}]]" + (f"  \n:small[:gray[{what}]]" if what else "") + "".join(
        f"  \n:small[{who}: {clean(x)}]" for who, x in (("Remarks", a["remarks"]), ("Follow-up call", a["note"])) if x)


CLOSE = "No one, close the alert"


def choose_actions(key, start=(), label="Add action", exclude=(), can_close=True):
    """Dropdown for one or more actions; Custom also asks what and who. Returns the items to send."""
    options = [a for a in ACTIONS if a not in exclude and a not in start]
    names = list(start) + st.multiselect(label, options, key=f"{key}_actions", placeholder=label, label_visibility="collapsed")
    text = team = ""
    if CUSTOM in names:
        text = st.text_input("Custom response", key=f"{key}_text", placeholder="Type your response", label_visibility="collapsed")
        team = st.selectbox("Send to", [*store.TEAMS, CALLING] + ([CLOSE] if can_close else []), index=None, key=f"{key}_team", placeholder="Send to which team?", label_visibility="collapsed")
    items = [store.item(n, team="" if team == CLOSE else team or "", text=text if n == CUSTOM else "") for n in names]
    st.session_state[f"{key}_wait"] = CUSTOM in names and not team        # a team still has to be picked
    if REDIRECT in names or BATTERIES in names:
        st.markdown(":small[:gray[The Choking team will choose the station.]]")
    return items


def closes(i):
    return i["action"] == NONE or (i["action"] == CUSTOM and not i["team"])


def send_label(items, verb="Send to"):
    if any(closes(i) for i in items):
        return "Close the alert"
    teams = list(dict.fromkeys(i["team"] for i in items))
    return f"{verb} " + (", ".join(teams[:-1]) + " and " + teams[-1] if len(teams) > 1 else teams[0])


def send_button(slot, al, key, items, label, change, *args, blocked=False, **kwargs):
    """The button that sends the chosen actions."""
    mixed = any(closes(i) for i in items) and len(items) > 1 and not st.session_state.get(f"{key}_wait")
    if mixed:
        slot.markdown(":small[:red[Closing the alert can't go with other actions.]]")
    waiting = st.session_state.get(f"{key}_wait")
    if slot.button("Send" if waiting else label(items), key=f"{key}_send", type="primary", disabled=bool(blocked or mixed or waiting)):
        do(change, *args, items, done=f"{al['partner_id']} closed" if closes(items[0]) else f"{al['partner_id']}: {send_label(items, 'sent to')}", **kwargs)


# ---------------------------------------------------------------- windows
PAGE = 15      # rows shown at first


def sheet_line():
    """Read the alerts and say which half hour they are from."""
    with st.spinner("Reading the alerts", show_time=False) if not store.window() else nullcontext():
        problem = alerts_table.sync()
    if problem:
        st.warning(problem, icon=":material/cloud_off:")
    w = store.window()
    if w:
        a, b = (datetime.strptime(t, "%H:%M") for t in w[11:].split("-"))
        st.markdown(f":small[:gray[Alerts for {datetime.strptime(w[:10], '%Y-%m-%d'):%-d %b}, {a:%-I:%M %p} to {b:%-I:%M %p}]]", width="content")


def filters(key, regions=True):
    """Search and region boxes; returns a test for one alert."""
    find = st.text_input("Search", placeholder="Partner ID or station", key=f"{key}_find", label_visibility="collapsed", width=200).lower().strip()
    region = st.segmented_control("Region", ["All regions", *store.regions()], default="All regions", key=f"{key}_region", required=True, label_visibility="collapsed") if regions else "All regions"
    return lambda a: region in ("All regions", a["region"]) and find in f"{a['partner_id']} {a['station']}".lower()


def buttons(key, label, options):
    """Buttons to click on and off; none clicked means everything. One that is on stays, even when its last alert has gone."""
    on = st.session_state.get(key) or []
    options = sorted({*options, *on} - {""})
    if not options:
        return []
    return st.pills(label, options, selection_mode="multi", key=key, format_func=lambda o: o.removesuffix(" now"), label_visibility="collapsed", width="content")


def by_alert(key, alerts):
    """Priority and alert buttons; returns a test for one alert."""
    with st.container(horizontal=True, vertical_alignment="center"):
        p = buttons(f"{key}_p", "Priority", [a["priority"] for a in alerts])
        kinds = buttons(f"{key}_kinds", "Alert", [a["alert"] for a in alerts])
    return lambda a: (not p or a["priority"] in p) and (not kinds or a["alert"] in kinds)


def by_task(key, rows, always=(), together=False):
    """The same for a team's list [(task, alert)]: priority and task buttons; returns the rows to show.
    together: with two tasks clicked, only alerts that need both."""
    names = buttons(f"{key}_tasks", "Task", [*always, *(t["action"] for t, _ in rows)])
    p = buttons(f"{key}_p", "Priority", [al["priority"] for _, al in rows])
    out = [(t, al) for t, al in rows if (not p or al["priority"] in p) and (not names or t["action"] in names)]
    if together and len(names) > 1:
        has = {}
        for t, al in rows:
            has.setdefault(al["id"], set()).add(t["action"])
        out = [(t, al) for t, al in out if has[al["id"]] >= set(names)]
        st.markdown(f":small[:gray[Alerts that need {'both' if len(names) == 2 else 'all of these'}]]", width="content")
    return out


def short_list(rows, key):
    """The first rows; a button shows more. Every row has several boxes, so drawing all of them at once is slow."""
    n = st.session_state.get(f"{key}_shown", PAGE)
    yield from rows[:n]
    if len(rows) > n and st.button(f"Show {min(PAGE, len(rows) - n)} more of {len(rows) - n}", key=f"{key}_more"):
        st.session_state[f"{key}_shown"] = n + PAGE
        st.rerun()


def control_tower():
    header("Control tower")
    region = st.segmented_control("Region", [status_now.ALL, *store.regions()], default=status_now.ALL, key="ct_where", required=True, label_visibility="collapsed")
    status_now.show(region)
    st.space("small")
    hourly.show(region)
    st.markdown("##### Alerts now")
    with st.container(horizontal=True, vertical_alignment="center"):
        status = st.segmented_control("List", ["New", "With teams", "Done"], default="New", key="ct_status", required=True, label_visibility="collapsed")   # fixed names: changing labels breaks the selection
        sheet = st.container(width="content")
        with sheet:
            sheet_line()
        alerts = [a for a in store.alerts("Closed" if status == "Done" else status) if region in (status_now.ALL, a["region"])]
    with st.container(horizontal=True, vertical_alignment="center"):
        keep = filters("ct", regions=False)
        if st.button("New entry", icon=":material/add:", key="ct_new"):
            new_entry()
    picked = by_alert("ct", alerts)
    rows = [a for a in alerts if keep(a) and picked(a)]
    if not rows:
        st.info("No alerts here.", icon=":material/check_circle:")
        return
    widths = [0.8, 1.4, 2.7, 0.9, 1.5, 1.6, 2.6]
    with st.container(border=True, key="list", gap="small"):
        head(widths, ["Partner ID", "Station", "Alert", "Open since", "Ticket", "Calling team", "Actions"])
        for al in short_list(rows, f"ct_{status}"):
            st.divider()
            alert_row(al, widths)


@st.dialog("New entry")
def new_entry():
    stations = store.all_stations()
    pid = st.selectbox("Station", list(stations), index=None, placeholder="Partner ID or station name", format_func=lambda i: f"{i} {stations[i]['name']}", key="new_station")
    alert = st.selectbox("Alert", [*ALERT_TYPES, CUSTOM], index=None, placeholder="Select alert", key="new_alert")
    if alert == CUSTOM:
        alert = st.text_input("Custom alert", placeholder="Type the alert", key="new_custom")
    details = st.text_area("Details", placeholder="Optional", height=80, key="new_details")
    if st.button("Add to New", type="primary", key="new_add"):
        try:
            store.new_alert(pid, alert or "", details)
        except Refused as e:
            st.error(str(e))
            return
        for k in ("new_station", "new_alert", "new_custom", "new_details"):
            st.session_state.pop(k, None)
        st.session_state.flash = (f"{pid} added to New", ":material/check:")
        st.rerun()


def alert_row(al, widths, add=True):
    """add: with the dropdown to send something."""
    live = store.actions(al["id"], live=al["status"] != "Closed")
    cols = st.columns(widths)
    alert_cells(cols, al)
    since_cell(cols[3], al)
    ticket_cell(cols[4], al)
    call_cell(cols[5], al)
    if al["status"] == "Closed":
        cols[6].markdown("  \n".join(action_line(a) for a in live) or ":small[:gray[No action needed]]")
        if store.in_sheet(al):
            cols[6].markdown(":small[:orange[Still flagged]]")
        return
    working = [a for a in live if a["status"] in ("Assigned", TO_CONFIRM)]
    key = f"al{al['id']}_{al['returned_at']}_{len(live)}"
    with cols[6]:
        for a in live:
            st.markdown(action_line(a))
        if not add:
            return
        items = choose_actions(key, exclude=[a["action"] for a in working if a["action"] != CUSTOM] + ([NONE] if working else []), can_close=not working)
        if not items:
            return
        slot = st.container()
    send_button(slot, al, key, items, send_label, store.send, al["id"])


VIEWS = ("Open alerts", "In progress alerts", "Follow-up alerts", "Closed alerts")


def pick_view(view):
    st.session_state.call_list = view


def calling_team():
    header("Calling team")
    calls, working, follow, closed = store.calls(), store.in_progress(), store.to_confirm(), store.alerts("Closed")
    view = st.session_state.setdefault("call_list", VIEWS[0])
    # Open and Follow-up are where the calling team works: big buttons. In progress and Closed are for looking up: small, to the side.
    st.html("<style>.st-key-call_big button{min-height:58px;padding:0 30px}.st-key-call_big button p{font-size:17px;font-weight:700}</style>")
    with st.container(horizontal=True, vertical_alignment="center"):
        with st.container(horizontal=True, key="call_big", width="content"):
            for v, n in ((VIEWS[0], calls), (VIEWS[2], follow)):
                st.button(f"{v} ({len(n)})", type="primary" if view == v else "secondary", key=f"call_btn_{VIEWS.index(v)}", on_click=pick_view, args=(v,))
        st.space("stretch")
        for v, n in ((VIEWS[1], working), (VIEWS[3], closed)):
            st.button(f"{v} ({len(n)})", type="primary" if view == v else "tertiary", key=f"call_btn_{VIEWS.index(v)}", on_click=pick_view, args=(v,))
    with st.container(horizontal=True, vertical_alignment="center"):
        keep = filters("call")
        sheet_line()
    key = f"call_{VIEWS.index(view)}"
    if view == VIEWS[0]:
        every, none = calls, "No calls to make."
        picked = by_alert(key, [a for a, _ in calls])
        rows = [(a, t) for a, t in calls if keep(a) and picked(a)]
        widths, names = [0.75, 1.3, 2.4, 1.9, 1.3, 1.4, 2.6], ["Partner ID", "Station", "Alert", "Whom to call", "Batteries affected", "Ticket", "Remarks and actions"]
    elif view == VIEWS[2]:
        every, none = follow, "Nothing to follow up."
        with st.container(horizontal=True, vertical_alignment="center"):
            rows = [(t, a) for t, a in by_task(key, follow) if keep(a)]
        widths, names = [0.8, 1.3, 2.4, 1.9, 2.2, 1.0, 1.5, 2.0], ["Partner ID", "Station", "Alert", "Whom to call", "What to confirm", "Batteries affected", "Remarks", ""]
    else:
        every, none = (working, "No team is working on an alert.") if view == VIEWS[1] else (closed, "No closed alerts.")
        picked = by_alert(key, every)
        rows = [a for a in every if keep(a) and picked(a)]
        widths, names = [0.8, 1.4, 2.7, 0.9, 1.5, 1.6, 2.6], ["Partner ID", "Station", "Alert", "Open since", "Ticket", "Calling team", "Actions"]
    if not rows:
        st.info("No alerts match." if every else none, icon=":material/filter_alt:" if every else ":material/check_circle:")
        return
    with st.container(border=True, key="list", gap="small"):
        head(widths, names)
        for r in short_list(rows, key):
            st.divider()
            if view == VIEWS[0]:
                call_row(*r, widths)
            elif view == VIEWS[2]:
                follow_row(*r, widths)
            else:
                alert_row(r, widths, add=False)


def people(text):
    """'Ravi 98… (09:05-16:27) | Anil 97…' -> one line each."""
    out = []
    for p in text.split("|"):
        m = re.match(r"\s*(.*?)\s+(\d{10})\s*\((.*?)\)", p)
        out.append(f"**{clean(m[1])}**  \n{m[2]}  \n:small[:gray[At station {m[3]}]]" if m else f":small[:gray[{clean(p.strip())}]]")
    return out


def whom_cell(box, al):
    for line in people(al["operators"]) if al["operators"] else [":small[:gray[No operator listed]]"]:
        box.markdown(line)


def told_cells(cols, al):
    """What the calling team filled in: batteries affected, and their remarks."""
    cols[0].markdown(clean(al["affected"]) or ":small[:gray[Not filled]]")
    cols[1].markdown(clean(al["remarks"]) or ":small[:gray[None]]")


def save(alert_id, field, key):
    store.note(alert_id, field, st.session_state[key])


def call_row(al, task, widths):
    cols = st.columns(widths)
    alert_cells(cols, al)
    key = f"call{al['id']}_{task['id'] if task else 0}"
    whom_cell(cols[3], al)
    boxes = {f: f"{key}_{f}" for f in ("affected", "ticket_id", "remarks")}
    cols[4].selectbox("Batteries affected", AFFECTED, index=AFFECTED.index(al["affected"]) if al["affected"] else None, placeholder="Select", key=boxes["affected"], label_visibility="collapsed", on_change=save, args=(al["id"], "affected", boxes["affected"]))
    cols[5].text_input("Ticket ID", al["ticket_id"], placeholder="Optional", key=boxes["ticket_id"], label_visibility="collapsed", on_change=save, args=(al["id"], "ticket_id", boxes["ticket_id"]))
    live = store.actions(al["id"])
    others = [a["action"] for a in live if a["status"] in ("Assigned", TO_CONFIRM) and (not task or a["id"] != task["id"])]
    with cols[6]:
        if task and task["text"]:
            st.markdown(f"**{clean(task['text'])}**")
        st.text_input("Remarks", al["remarks"], placeholder="Remarks", key=boxes["remarks"], label_visibility="collapsed", on_change=save, args=(al["id"], "remarks", boxes["remarks"]))
        items = choose_actions(key, label="Select action", exclude=[CALL, CUSTOM, *([NONE] if others else []), *others], can_close=not others)
        if not items:
            if task:
                not_done_box(task, al, key)
            return
        slot = st.container()
    send_button(slot, al, key, items, send_label, store.send_after_call, al["id"], task["id"] if task else None)


def team_window(team):
    header(team)
    tasks = store.tasks(team)
    with st.container(horizontal=True, vertical_alignment="center"):
        st.markdown("##### From alerts", width="content")
        if team == CHOKING:
            rows = by_task(f"team_{team}", tasks, (REDIRECT, BATTERIES), together=True)
        elif tasks:
            picked = by_alert(f"team_{team}", [al for _, al in tasks])
            rows = [(t, al) for t, al in tasks if picked(al)]
        else:
            rows = []
    if tasks and not rows:
        st.info("No alerts match.", icon=":material/filter_alt:")
    elif not rows:
        st.info("No alerts with this team right now.", icon=":material/check_circle:")
    else:
        widths = [0.8, 1.3, 2.3, 0.9, 1.2, 0.9, 1.5, 1.8, 2.0]
        with st.container(border=True, key="list", gap="small"):
            head(widths, ["Partner ID", "Station", "Alert", "Open since", "Ticket", "Batteries affected", "Calling team remarks", "Task", ""])
            for task, al in short_list(rows, f"team_{team}"):
                st.divider()
                task_row(task, al, widths)
    st.space("medium")
    summary.team_tickets(team)


def follow_row(task, al, widths):
    """The calling team calls the station again, to check that what a team finished has really been done."""
    cols = st.columns(widths)
    alert_cells(cols, al)
    whom_cell(cols[3], al)
    cell(cols[4], clean(name_of(task)), outcome(task), f"{END.get(task['action'], 'Finished')} {when(task['ended_at'])}, {task['team']}", f"Their remarks: {clean(task['remarks'])}" if task["remarks"] else "")
    told_cells(cols[5:7], al)
    key = f"conf{task['id']}"
    with cols[7].container(horizontal=True):
        with st.popover("Done", type="primary", key=f"{key}_donebox"):
            remarks = st.text_area("Remarks", placeholder="Optional", height=80, key=f"{key}_remarks")
            if st.button("Station confirmed, mark done", type="primary", key=f"{key}_done"):
                do(store.confirm, task["id"], remarks, done=f"{al['partner_id']}: {name_of(task)} done")
        not_done_box(task, al, key)


def done_box(task, al, key):
    label = END.get(task["action"], "Finished")
    with st.popover(label, type="primary", key=f"{key}_donebox"):
        remarks = st.text_area("Remarks", placeholder="Optional", height=80, key=f"{key}_remarks")
        if st.button("Send for a follow-up call", type="primary", key=f"{key}_done"):
            do(store.finish, task["id"], remarks, done=f"{al['partner_id']}: {label}. The calling team will confirm")


def not_done_box(task, al, key):
    """Back to the control tower, with why."""
    checking, calling = task["status"] == TO_CONFIRM, task["team"] == CALLING
    reasons = (*NOT_CONFIRMED.get(task["action"], ()), NOT_YET) if checking else NOT_DONE[CALL] if calling else (*NOT_DONE.get(task["action"], ()), CUSTOM)
    with st.popover("Not done", key=f"{key}_notbox"):
        reason = st.selectbox("Why isn't it done?" if checking else "Why wasn't it done?", reasons, index=None, placeholder="Select reason", key=f"{key}_why")
        if reason == CUSTOM:
            reason = st.text_input("Custom reason", placeholder="Type the reason", key=f"{key}_whytext")
        if checking:
            more = st.text_input("Remarks", placeholder="Optional", key=f"{key}_whymore").strip()
            reason = f"Follow-up call: {reason}" + (f". {more}" if more else "") if reason else ""
        if st.button("Send back to control tower", type="primary", key=f"{key}_back"):
            do(store.not_done, task["id"], reason or "", task["status"], done=f"{al['partner_id']} is back with the control tower")


def battery_steps(task, al, key):
    """Send batteries now: three buttons, clicked in order."""
    clicked = steps_of(task)
    coming = STEPS[len(clicked)]
    for name in STEPS:
        if name in clicked:
            st.markdown(f":green[:material/check_circle:] **{name}** :small[:gray[{when(clicked[name])}" + (f", {task['qty']} batteries" if name == STEPS[0] else "") + "]]")
        elif name == coming == STEPS[0]:
            with st.form(f"{key}_form", border=False):
                qty = st.number_input("How many batteries are being sent?", min_value=1, step=1, value=None, placeholder="Number", key=f"{key}_qty")
                if st.form_submit_button(name, type="primary", width="stretch", key=f"{key}_create"):
                    do(store.step, task["id"], name, qty, done=f"{al['partner_id']}: {name}, {qty} batteries")
        elif st.button(name, key=f"{key}_{name}", type="primary" if name == coming else "secondary", disabled=name != coming, width="stretch"):
            do(store.step, task["id"], name, done=f"{al['partner_id']}: {name}" + (". The calling team will confirm" if name == STEPS[-1] else ""))


def redirect_step(task_id, key, done):
    """The form ticked, or Message sent picked."""
    try:
        if st.session_state[key] == MESSAGE:
            store.finish(task_id)
            st.session_state.flash = (done, ":material/check:")
        elif st.session_state[key] is not None:
            store.form_filled(task_id, st.session_state[key])
    except Refused as e:
        st.session_state.flash = (str(e), ":material/error:")


def redirect_steps(task, al, key):
    """Redirect drivers: the form, then the message. Message sent finishes it."""
    sid, filled = task["station_id"], FORM in steps_of(task)
    link = store.setting("form_link")
    if link:
        st.link_button("Open the form", link, icon=":material/open_in_new:", disabled=not sid, width="stretch")
    else:
        st.button("Form link not added yet", disabled=True, key=f"{key}_nolink", width="stretch")
    box = f"{key}_filled_{sid}"
    st.checkbox(FORM, value=filled, disabled=not sid, key=box, on_change=redirect_step, args=(task["id"], box, ""))
    pick = f"{key}_status"
    st.selectbox("Status", [MESSAGE], index=None, placeholder="Select status", disabled=not (sid and filled), key=pick, label_visibility="collapsed",
                 on_change=redirect_step, args=(task["id"], pick, f"{al['partner_id']}: {MESSAGE}, done"))


def task_row(task, al, widths):
    cols = st.columns(widths)
    alert_cells(cols, al)
    since_cell(cols[3], al)
    ticket_cell(cols[4], al)
    told_cells(cols[5:7], al)
    key, sid = f"task{task['id']}", task["station_id"]
    if task["action"] == REDIRECT:
        text, tip = f"Send drivers to {store.station_name(sid)}" if sid else "Select a station below", al["navigate_to"]
    elif task["action"] == BATTERIES:
        text, tip = f"Take batteries from {store.station_name(sid)}" if sid else "No station was free within 2 km" if task["stage"] else "Select a station below", al["pick_from"]
        tip = (f"send {al['send_qty']}. " if al["send_qty"] else "") + tip
    else:
        text, tip = "" if task["action"] == CUSTOM else ACTIONS[task["action"]][1], ""
    cell(cols[7], clean(name_of(task)), text, f"Suggested: {clean(tip)}" if tip.strip() else "", f"Sent {when(task['sent_at'])}")
    with cols[8]:
        if task["action"] == BATTERIES:
            battery_steps(task, al, key)
            not_done_box(task, al, key)
        elif task["action"] == REDIRECT:
            redirect_steps(task, al, key)
            not_done_box(task, al, key)
        else:
            with st.container(horizontal=True):
                done_box(task, al, key)
                not_done_box(task, al, key)
    redirect = task["action"] == REDIRECT
    if not redirect and (task["action"] != BATTERIES or task["stage"]):        # once the task is created, its station stays
        return
    box = st.expander(f"Select a station within 2 km to {'redirect drivers to' if redirect else 'take batteries from'}", key=f"{key}_stations", icon=":material/location_on:", on_change="rerun")
    if not box.open:          # closed: nothing is loaded
        return
    with box:
        stations = store.nearby(al, task["id"])
        if not any(not s["why"] for s in stations):
            st.warning("No station is free within 2 km. " + ("Use Not done to send it back to the control tower." if redirect else "You can still create the task, or use Not done to send it back to the control tower."), icon=":material/warning:")
        if stations:
            clicked = station_cards(stations, sid, key)
            if clicked is not None:
                do(store.select_station, task["id"], clicked or None, done=f"{store.station_name(clicked)} selected" if clicked else "Station cleared")


# ---------------------------------------------------------------- navigation
TEAMS = dict(zip(store.TEAMS, ("battery_charging_full", "build", "emergency")))


def summary_page():
    summary.show(header)


def team_page(team):
    def page():
        team_window(team)
    page.__name__ = team.lower().replace(" ", "_").replace("-", "_")
    return page


if not store.window():          # first run: the counts in the menu need the sheet
    alerts_table.sync()
n = store.team_counts()
new = store.status_counts().get("New", 0)
allowed = auth.pages_for(user)
pages = [(summary_page, "Summary", "map", "summary"),
         (control_tower, f"Control tower ({new})", "notifications", "control-tower"),
         (calling_team, f"Calling team ({n.get('Calling team', 0)})", "call", "calling-team")]
pages += [(team_page(t), f"{t} ({n.get(t, 0)})", i, t.lower().replace(" ", "-")) for t, i in TEAMS.items()]
pages = [p for p in pages if p[3] in allowed]          # each person sees only the pages their access group opens
page = st.navigation([st.Page(f, title=title, icon=f":material/{i}:", url_path=path, default=k == 0) for k, (f, title, i, path) in enumerate(pages)])

if st.session_state.get("flash"):
    text, icon = st.session_state.pop("flash")
    st.toast(text, icon=icon)

with st.sidebar:
    st.caption(f"Signed in as {user}")
    if sync.on():
        if sync.status["error"]:
            st.caption(f":orange[:material/cloud_off: Last copy to Databricks failed. It tries again every {sync.EVERY // 60} min.]", help=sync.status["error"])
        elif sync.status["at"]:
            st.caption(f":material/cloud_done: Saved to Databricks at {sync.status['at']:%-I:%M %p}")
    else:
        st.caption(":gray[Not copied to Databricks (SYNC_TABLE_PREFIX is not set).]")
    if "control-tower" in allowed:          # the control tower sets the redirect form
        with st.popover("Form link", icon=":material/link:", key="form_link_box"):
            link = st.text_input("The form the Choking team fills when it redirects drivers", store.setting("form_link"), placeholder="https://", key="form_link")
            if st.button("Save", key="form_link_save"):
                if link.strip() and not link.strip().startswith(("http://", "https://")):
                    st.error("Paste the full link, starting with https://")
                else:
                    do(store.save_setting, "form_link", link, done="Form link saved")
    auth.logout_button()

if not store.all_stations() and page.url_path != "summary":       # a new database: nearby stations come with the Summary's pull
    summary.get_data()
st.session_state.seen = store.version()
page.run()


@st.fragment(run_every="5s")
def watch():
    """Read the sheet when it's time, and redraw when anything has changed."""
    alerts_table.sync()
    if store.version() != st.session_state.seen:
        st.rerun()


if page.title != "Summary":        # a redraw would close an open ticket log
    watch()
