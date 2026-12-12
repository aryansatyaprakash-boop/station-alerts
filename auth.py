"""Google sign-in and who can open which page. Same model as RiderX's auth.py.

Who can open what lives in Databricks, in the table RiderX and MIS use (silver.mis_dashboard_access):
an active row with one of the access groups below opens that page. STATION_ALERTS opens every page.
Changes there take effect within 5 minutes, no redeploy.

If the table can't be read, only the emails in ADMIN_EMAILS (comma separated) can sign in, to every page.
"""

import logging
import os
from datetime import datetime, timedelta

import streamlit as st
from authlib.integrations.requests_client import OAuth2Session
from dotenv import load_dotenv

load_dotenv()

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "openid profile email"

CLIENT_ID = os.getenv("CLIENT_ID")
CLIENT_SECRET = os.getenv("CLIENT_SECRET")
REDIRECT_URI = os.getenv("REDIRECT_URI", "http://localhost:8510/")
SESSION_HOURS = float(os.getenv("SESSION_HOURS", "12"))          # signed out after this long without a click
AUTH_DISABLED = os.getenv("AUTH_DISABLED", "").strip().lower() in ("1", "true", "yes")
ADMIN_EMAILS = {e.strip().lower() for e in os.getenv("ADMIN_EMAILS", "").split(",") if e.strip()}

ACCESS_TABLE = "deltalake.silver.mis_dashboard_access"
ACCESS_TTL = 300
ALL_PAGES = "STATION_ALERTS"
# Page (its address) -> the access group that opens it.
GROUPS = {
    "summary": "STATION_ALERTS_SUMMARY",
    "control-tower": "STATION_ALERTS_CONTROL_TOWER",
    "calling-team": "STATION_ALERTS_CALLING",
    "choking-team": "STATION_ALERTS_CHOKING",
    "field-ops": "STATION_ALERTS_FIELD_OPS",
    "coco-ops": "STATION_ALERTS_COCO_OPS",
}

log = logging.getLogger(__name__)


@st.cache_data(ttl=ACCESS_TTL, show_spinner=False)
def access() -> dict[str, frozenset[str]]:
    """email -> the pages it opens. Read again every 5 minutes."""
    try:
        from connectors import databricks
        df = databricks.fetch(
            f"SELECT DISTINCT lower(trim(email)) AS email, upper(trim(access_group)) AS grp FROM {ACCESS_TABLE} "
            f"WHERE is_active = true AND upper(trim(access_group)) LIKE '{ALL_PAGES}%'")
    except Exception as e:
        log.warning("Access table read failed; only ADMIN_EMAILS can sign in: %s", e)
        return {e: frozenset(GROUPS) for e in ADMIN_EMAILS}
    pages = {g: p for p, g in GROUPS.items()}
    out: dict[str, set[str]] = {e: set(GROUPS) for e in ADMIN_EMAILS}
    for email, grp in zip(df["email"], df["grp"]):
        if not email:
            continue
        out.setdefault(email, set()).update(GROUPS if grp == ALL_PAGES else {pages[grp]} if grp in pages else set())
    return {e: frozenset(p) for e, p in out.items() if p}


def pages_for(email: str) -> frozenset[str]:
    """The pages this person can open."""
    if AUTH_DISABLED:
        return frozenset(GROUPS)
    return access().get(email.strip().lower(), frozenset())


def _login_screen() -> None:
    st.markdown('<div style="max-width:420px;margin:16vh auto 0 auto;text-align:center;font-family:-apple-system,BlinkMacSystemFont,\'Segoe UI\',sans-serif;"><div style="font-size:22px;font-weight:800;color:#101828;margin-bottom:6px;">Station Alerts</div><div style="font-size:13px;color:#5c6675;margin-bottom:22px;">Sign in with your Battery Smart Google account.</div></div>', unsafe_allow_html=True)
    oauth2 = OAuth2Session(CLIENT_ID, CLIENT_SECRET, redirect_uri=REDIRECT_URI)
    auth_url, _ = oauth2.create_authorization_url(AUTHORIZE_URL, scope=SCOPE)
    st.markdown(f'<div style="max-width:420px;margin:0 auto;text-align:center;"><a href="{auth_url}" target="_self" style="display:inline-block;padding:11px 22px;font-size:14px;font-weight:700;color:#fff;background:#01109f;text-decoration:none;border-radius:9px;">Sign in with Google</a></div>', unsafe_allow_html=True)
    st.stop()


def _sign_out() -> None:
    for k in ("user_email", "session_start"):
        st.session_state.pop(k, None)


def login() -> str:
    """Stop the page until someone allowed is signed in; return their email."""
    if AUTH_DISABLED:
        st.session_state.user_email = os.getenv("LOCAL_USER", "local")
        return st.session_state.user_email
    if not CLIENT_ID or not CLIENT_SECRET:
        st.error("CLIENT_ID / CLIENT_SECRET are not set, so the Google sign-in can't start.")
        st.stop()

    email = st.session_state.get("user_email")
    if email:
        if datetime.now() - st.session_state.session_start > timedelta(hours=SESSION_HOURS):
            _sign_out()
            st.rerun()
        st.session_state.session_start = datetime.now()
        if not pages_for(email):
            st.error(f"{email} can't open Station Alerts. Ask for access.", icon=":material/block:")
            logout_button(st)
            st.stop()
        return email

    code = st.query_params.get("code")
    if code:
        st.query_params.clear()
        try:
            oauth2 = OAuth2Session(CLIENT_ID, CLIENT_SECRET, redirect_uri=REDIRECT_URI)
            token = oauth2.fetch_token(TOKEN_URL, authorization_response=f"{REDIRECT_URI}?code={code}")
            info = OAuth2Session(CLIENT_ID, CLIENT_SECRET, token=token).get("https://www.googleapis.com/oauth2/v3/userinfo").json()
        except Exception as e:
            st.error(f"Sign-in failed: {e}")
            st.stop()
        email = (info.get("email") or "").strip().lower()
        if not email or not info.get("email_verified") or not pages_for(email):
            st.error(f"{email or 'This account'} can't open Station Alerts. Ask for access.", icon=":material/block:")
            st.stop()
        st.session_state.user_email = email
        st.session_state.session_start = datetime.now()
        st.rerun()

    _login_screen()
    return ""


def logout_button(box=None) -> None:
    holder = box if box is not None else st.sidebar
    if st.session_state.get("user_email") and not AUTH_DISABLED:
        if holder.button("Sign out", icon=":material/logout:", key="sign_out"):
            _sign_out()
            st.rerun()
