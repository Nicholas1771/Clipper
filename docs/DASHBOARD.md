# Dashboard

A public, read-only dashboard is served at `https://<host>/`. The Admin tab has a separate login for configuration changes and full state access.

| Page | Shows |
|---|---|
| Overview | Posts and cost for today, week, month and year; upcoming posts, recent failures, accounts and candidate caches |
| Runs | Every run (`clip` without rejected rows) except slots still ahead, by account, creator, platform and outcome |
| Costs | Cost by account, creator, AI model and task |
| Top clips | This month's posts above the view threshold, with links, as recorded by the 11 p.m. end-of-day report |
| State | Every state table, with sorting, search and paging |
| Admin | Add/edit accounts and creators; enable or disable account-creator-platform flows; view an audit entry for every change |

## Figures

- Costs are in CAD at list price, not invoices. Search before 2026-12-29 is the previous provider's per-result price.
- AI calls that Gemini refused cost nothing. The few calls with no usable response are estimated at the average of similar calls.
- AWS is an estimate from `clipper.fixed_costs`. Update it on the host when the bill changes: `sudo -u postgres psql -d clipper_state -c "UPDATE clipper.fixed_costs SET usd_per_day = 0.25"`.
- Data is cached for 30 seconds and the page refreshes every minute.

## Security

- The public app connects as PostgreSQL role `clipperweb`, which can only `SELECT` the tables listed in [022_dashboard.sql](../airflow/sql/022_dashboard.sql). A new table stays hidden until it is added there.
- Token and secret tables are not granted, and neither is `app_settings`, which holds the alert email addresses.
- Values that look like tokens, keys or email addresses are replaced with `[hidden]`.
- The service runs as its own user, cannot read `/home`, and has no network access beyond localhost. Caddy serves HTTPS on ports 80 and 443; both are CPU and memory limited so traffic cannot starve publishing.
- The admin API is a different process and database role, bound only to `127.0.0.1:8051`. It can edit only `account`, `account_creator`, and `account_creator_flow`; it can read all state tables.
- Admin credentials are `dashboard-admin-username` and `dashboard-admin-password` SSM parameters. Sessions are random, HTTP-only, secure and expire after 8 hours. Every mutation requires a per-session CSRF token and is written to `admin_audit`.
- Login attempts are limited in-process. Terminating/restarting the admin service clears sessions and the attempt counter.

## Code

| Path | Role |
|---|---|
| `clipper-dashboard/src/clipdashboard/server.py` | HTTP server on `127.0.0.1:8050` behind Caddy |
| `clipper-dashboard/src/clipdashboard/admin_server.py` | Authenticated API on `127.0.0.1:8051` |
| `clipper-dashboard/src/clipdashboard/admin.py` | Typed account, creator and flow writes |
| `clipper-dashboard/src/clipdashboard/auth.py` | SSM login, sessions and brute-force limit |
| `clipper-dashboard/src/clipdashboard/data.py` | All queries |
| `clipper-dashboard/src/clipdashboard/redact.py` | Hides secret-looking values |
| `clipper-dashboard/src/clipdashboard/static/` | Page, script and styles |

Public API: `/api/overview`, `/api/runs`, `/api/clips`, `/api/tables`, and `/api/table?name=&sort=&direction=&page=&q=` (100 rows a page). At most 3 queries run at once. Authenticated `/api/admin/*` routes are separate and are not served by the public process.

## Install or update

On the host, after updating the code:

```bash
sudo bash clipper-dashboard/install.sh <host>
```

`<host>` is a DNS name that resolves to the server; `<ip-with-dashes>.sslip.io` works without owning a domain. The install writes initial admin credentials to SSM only on first install. To take the dashboard offline: `sudo systemctl disable --now caddy clipper-dashboard clipper-dashboard-admin`.
