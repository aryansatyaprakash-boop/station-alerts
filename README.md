# Station Alerts

Control tower app for live station alerts. Each alert from the half-hourly actioning table goes to the right team. The team marks its steps, and the calling team's follow-up call closes the alert. Built like RiderX: Streamlit, Google sign-in, Docker, Jenkins, Helm on EKS.

## Pages and who can open them

Access is managed in `deltalake.silver.mis_dashboard_access`, the same table RiderX uses. An active row opens a page for that email. Changes take effect within 5 minutes, with no redeploy.

| Page | Address | Access group |
| --- | --- | --- |
| Summary | /summary | STATION_ALERTS_SUMMARY |
| Control tower | /control-tower | STATION_ALERTS_CONTROL_TOWER |
| Calling team | /calling-team | STATION_ALERTS_CALLING |
| Choking team | /choking-team | STATION_ALERTS_CHOKING |
| Field Ops | /field-ops | STATION_ALERTS_FIELD_OPS |
| COCO-OPS | /coco-ops | STATION_ALERTS_COCO_OPS |
| Every page | | STATION_ALERTS |

People see only their own pages. If the table can't be read, only the emails in `ADMIN_EMAILS` can sign in.

## Alert ID

Every alert carries an ID in the table's format (the same as the Actioning sheet's): `AL-<date>-<half hour>-<partner ID>-<type>`, for example `AL-20261211-0130-P1441-INF`. The table makes a new ID every half hour. The app keeps the ID from **the first half hour an alert was seen**, for as long as the alert stays on. Alerts typed into the app end in `HAND`.

## Where the data lives

- **Read only:** alerts come from `deltalake.bronze.premise_actioning`, loaded every half hour (the same rows as the Actioning tab of the Partner Wise Actioning sheet; its Status column is not used). Tickets, stations, SBD, waits and battery charge come from Databricks.
- **The app's own data** (actions, steps, remarks, settings, and one log row per click with who made it and the alert ID in `code`) is kept in a SQLite file in `DATA_DIR`.
- `sync.py` copies new changes to Databricks every 5 minutes, and once more when the app shuts down. The copy goes to four tables: `<SYNC_SCHEMA>.<SYNC_TABLE_PREFIX>_alerts`, `_actions`, `_settings` and `_log`.
- When the app starts with an empty database (a new pod), it loads everything back from those tables before opening.
- So the app runs as **one pod**, and the old pod stops before the new one starts (`replicaCount: 1`, `strategy: Recreate`). Each environment uses its own prefix:

| Environment | SYNC_TABLE_PREFIX |
| --- | --- |
| prod | station_alerts |
| dev1 | station_alerts_dev1 |
| stage | station_alerts_stage |

## Files

| File | What it holds |
| --- | --- |
| app.py | Pages, sign-in gate, sidebar |
| auth.py | Google sign-in and page access |
| store.py | Rules (actions, teams, steps), SQLite storage, click log |
| sync.py | Copy to Databricks and load back on start |
| alerts_table.py | Reads the alerts from premise_actioning |
| summary.py, summary_data.py | Summary page and its Databricks queries |
| hourly.py, status_now.py | Control tower analytics |
| connectors/ | Databricks connection, settings from the environment |
| Dockerfile, requirements.txt | Image (Python 3.13, port 8510, IST time zone) |
| Jenkinsfile-prod.groovy, Jenkinsfile-non-prod.groovy | Build, push to ECR, deploy with Helm (copied from RiderX) |
| helm/ | Values and plain settings per environment; secrets come from AWS Secrets Manager |

## Run on a laptop

```bash
cp .env.example .env        # fill in the Databricks token and the service-account key path
pip install -r requirements.txt
streamlit run app.py        # http://localhost:8510
```

With `AUTH_DISABLED=true` there is no sign-in and every page is open. Leave `SYNC_TABLE_PREFIX` empty unless you mean to write to Databricks.

## One-time setup before the first deploy

1. **GitHub:** create the repository and push this folder.
2. **ECR:** create the repository `station-alerts`.
3. **Jenkins:** create a prod job and a non-prod job, using the two Jenkinsfiles.
4. **AWS Secrets Manager:** create `eks/bs-analytics-eks-cluster/analytics-prod/station-alerts-secrets` (and the dev1 / stage paths in the values files) with these keys:
   - `CLIENT_ID`, `CLIENT_SECRET` (Google OAuth client)
   - `ADMIN_EMAILS` (comma separated)
   - `DATABRICKS_DEV_ACCESS_TOKEN`
5. **Google OAuth client:** add `https://station-alerts.upgrid.in/` (and the dev1 / stage hosts) as authorised redirect URIs.
6. **Databricks:** the token must be able to create tables and run MERGE in `deltalake.sandbox`. It also needs to read the bronze and silver tables (including `bronze.premise_actioning`) and `silver.mis_dashboard_access`.
7. **Access:** add rows for each team's people to `silver.mis_dashboard_access` with the groups above.
8. **Alerts table:** `deltalake.bronze.premise_actioning` must keep loading every half hour, and the token must be able to read it.

## Moving the laptop app's data to prod

Before the first prod deploy, copy the laptop's `station_alerts.db` into a `DATA_DIR`. Then run this code once on the laptop with `SYNC_TABLE_PREFIX=station_alerts`. It sends every row to the prod tables, and the first prod pod loads them on start. After that, stop using the laptop app, or the two will drift apart.

## Not decided yet

- The redirect form link (set it in the app: sidebar, Form link).
- Where an alert goes when the follow-up call says it isn't done (now: top of the control tower's New list).
- Health cut-offs on the Summary page; names of the last steps; reason lists.
