"""Where every alert stands right now: not started, in progress, waiting for a follow-up call, or done. Top of the Control tower."""

from collections import Counter
from html import escape

import streamlit as st

import store

ALL = "All regions"
INK = {"Not started": "#e07b00", "In progress": "#2f5bea", "Follow-up call": "#a78bfa", "Done": "#2E7D32"}
CHECK = "Follow-up call"
NEXT = "follow-up call next"

# What each action goes through, in the order the team clicks. (name in the app, name shown)
PATH = {
    store.BATTERIES: [("Not started", "Not started"), (store.STEPS[0], store.STEPS[0]), (store.STEPS[1], store.STEPS[1]), (store.TO_CONFIRM, f"{store.STEPS[2]}, {NEXT}"), ("Done", "Done")],
    store.REDIRECT: [("Not started", "Not started"), ("Station selected", "Station selected"), (store.FORM, store.FORM), ("Done", f"{store.MESSAGE}, done")],
    **{a: [("Not started", "With " + store.ACTIONS[a][0]), (store.TO_CONFIRM, f"{store.END[a]}, {NEXT}"), ("Done", "Done")] for a in ("Send operator now", "Send technician now")},
    store.CUSTOM: [("Not started", "With the team"), (store.TO_CONFIRM, f"Finished, {NEXT}"), ("Done", "Done")],
}

CSS = """<style>
.sb{font-size:14px;color:#344054}
.sb .r{display:grid;grid-template-columns:190px 1fr 44px;gap:12px;align-items:center;padding:5px 0}
.sb .b{display:flex;gap:2px;height:22px}
.sb .b div{display:flex;align-items:center;justify-content:center;color:#fff;font-size:12px;font-weight:600;border-radius:4px;min-width:20px}
.sb .n{text-align:right;font-weight:700}
.sb .k{display:flex;gap:16px;flex-wrap:wrap;margin:2px 0 6px;font-size:13px;color:#667085}
.sb .k i{display:inline-block;width:10px;height:10px;border-radius:3px;margin-right:6px}
.sb .t{font-weight:600;margin:10px 0 4px}.sb .t:first-child{margin-top:0}
.sb .p{display:flex;gap:6px;align-items:stretch}
.sb .c{flex:1;border:1px solid #E4E0D6;border-radius:8px;padding:6px 8px;background:#fff;line-height:1.25}
.sb .c b{display:block;font-size:18px}.sb .c span{font-size:12px;color:#667085}
.sb .c.z{background:transparent}.sb .c.z b{color:#B6BBC4}
.sb .c.x b,.sb .c.x span{color:#C62828}
</style>"""


def show(region):
    on, sent = store.board()
    on = [r for r in on if region in (ALL, r[1])]
    sent = [r for r in sent if region in (ALL, r[1])]
    total = Counter(r[2] for r in on)
    back = sum(r[3] for r in on)
    st.markdown("##### Status now")
    k = st.columns(4)
    k[0].metric("Not started", total["Not started"], border=True, height="stretch", help="No team has it yet" + (f". {back} of these came back from a team" if back else ""))
    k[1].metric("In progress", total["In progress"], border=True, height="stretch", help="A team is working on it")
    k[2].metric(CHECK, total[CHECK], border=True, height="stretch", help="The team has finished, and the calling team has to call the station to confirm")
    k[3].metric("Done today", total["Done"], border=True, height="stretch")
    left, right = st.columns(2, gap="large")

    # ------------------------------------------------ by alert
    kinds = {}
    for alert, _, stands, _ in on:
        kinds.setdefault(alert, Counter())[stands] += 1
    most = max((sum(c.values()) for c in kinds.values()), default=1)
    rows = ""
    for alert, c in sorted(kinds.items(), key=lambda x: -sum(x[1].values())):
        n = sum(c.values())
        bar = "".join(f"<div title='{s}: {c[s]}' style='flex:{c[s]};background:{ink}'>{c[s]}</div>" for s, ink in INK.items() if c[s])
        rows += f"<div class='r'><span>{escape(alert)}</span><div class='b' style='width:{max(n / most, 0.06):.0%}'>{bar}</div><span class='n'>{n}</span></div>"
    key = "".join(f"<span><i style='background:{ink}'></i>{s}</span>" for s, ink in INK.items())
    left.markdown("**By alert**")
    left.html(f"{CSS}<div class='sb'><div class='k'>{key}</div>{rows or 'No alerts right now.'}</div>")
    gone = store.left_untouched() if region == ALL else 0
    if gone:
        left.markdown(f":small[:gray[Not counted: {gone} alerts today were no longer flagged by the time anyone acted.]]")

    # ------------------------------------------------ by what the teams were asked to do
    right.markdown("**What the teams are doing**")
    html = ""
    for action, path in PATH.items():
        c = Counter(s for a, _, s in sent if a == action)
        if not c and action == store.CUSTOM:
            continue
        cells = "".join(f"<div class='c{'' if c[s] else ' z'}'><b>{c[s]}</b><span>{name}</span></div>" for s, name in path)
        if c["Not done"]:
            cells += f"<div class='c x'><b>{c['Not done']}</b><span>Not done, came back</span></div>"
        html += f"<div class='t'>{action}</div><div class='p'>{cells}</div>"
    right.html(f"{CSS}<div class='sb'>{html}</div>")
