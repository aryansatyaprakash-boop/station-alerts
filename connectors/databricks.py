"""Databricks: read with fetch(), write with run(). Settings come from the environment (see .env.example)."""

import os

import pandas as pd
from databricks import sql
from dotenv import load_dotenv

load_dotenv()


def connect():
    return sql.connect(
        server_hostname=os.getenv("DATABRICKS_DEV_HOST"),
        http_path=os.getenv("DATABRICKS_DEV_HTTP_PATH"),
        access_token=os.getenv("DATABRICKS_DEV_ACCESS_TOKEN"),
        # Only for a laptop behind a proxy that re-signs TLS; never set it on the server.
        _tls_no_verify=os.getenv("DATABRICKS_TLS_NO_VERIFY", "").lower() in ("1", "true", "yes"),
    )


def fetch(query, params=None):
    """A query's result as a DataFrame."""
    with connect() as con, con.cursor() as cur:
        cur.execute(query, params)
        rows = cur.fetchall()
        return pd.DataFrame([list(r) for r in rows], columns=[c[0] for c in cur.description or []])


def run(*statements):
    """Run statements in order on one connection. Each is SQL text or (SQL, params)."""
    with connect() as con, con.cursor() as cur:
        for s in statements:
            q, p = s if isinstance(s, tuple) else (s, None)
            cur.execute(q, p)
