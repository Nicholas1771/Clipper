# Dashboard

A public, read-only dashboard is served at `https://<host>/`. The Admin tab has a separate login for configuration changes and full state access.

| Page | Shows |
|---|---|
| Overview | Scheduled/successful/missed post totals, source and AI request totals/costs, minute/hour/day/month graphs, and Account/Creator/Flow filters |
| Runs | Summary plus completed and missed run lists, request counts, cache origin, post URL, and an upcoming-runs view |
| Top clips | Filtered published posts with recorded view counts and links |
| Errors | Runs, Airflow, Schedule, AI and Search errors with the same period and flow filters; deployment backfills recent Airflow log failures |
| Admin dropdown | Grouped Account, Creator, Flow and App Settings editors; analytics-rich Costs, mobile State selector, and Audit Log |

## Figures

- Costs are in CAD at list price, not invoices. Search before 2026-12-29 is the previous provider's per-result price.
- AI calls that Gemini refused cost nothing. The few calls with no usable response are estimated at the average of similar calls.
- AWS is estimated with `FIXED_COSTS` in `clipper-dashboard/src/clipdashboard/data.py` until billing state needs its own source.
- Data is cached for 30 seconds and the page refreshes every minute.
- Analytics list views default to 10 rows, sortable on each field with ascending/descending/unsorted states and selectable 10/20/50/100-page sizes.
- Timeframes are buttons on desktop and a dropdown on mobile. Times use `YYYYMMDD HHMMSS.SSS` in `America/New_York`.

## Security

- The public app connects as PostgreSQL role `clipperweb`, which can only `SELECT` the tables listed in [022_dashboard.sql](../airflow/sql/022_dashboard.sql). A new table stays hidden until it is added there.
- Secret token columns and `app_settings` are not granted to the public role. The admin role may read them; the Account form returns token-set booleans rather than token values.
- Values that look like tokens, keys or email addresses are replaced with `[hidden]`.
- The service runs as its own user, cannot read `/home`, and has no network access beyond localhost. Caddy serves HTTPS on ports 80 and 443; both are CPU and memory limited so traffic cannot starve publishing.
- The admin API is a different process and database role, bound only to `127.0.0.1:8051`. It writes typed Account, Creator and Flow records, uploads validated images/caption files under `/var/lib/clipper-dashboard/assets`, and can read all state tables. Deletes are rejected while flows, runs, or other dependencies exist.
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

Public API: `/api/overview`, `/api/runs`, `/api/clips`, `/api/errors`, `/api/tables`, and `/api/table?name=&sort=&direction=&page=&q=` (100 rows a page). Analytics endpoints accept `period`, `account`, `creator`, and `flow`. Raw request detail and `/api/admin/costs` require admin authentication; request-detail rows are capped at the newest 1,000 per source while aggregate totals still cover the full range. At most 3 queries run at once. Authenticated `/api/admin/*` routes are separate and are not served by the public process.

## Install or update

On the host, after updating the code:

```bash
sudo bash clipper-dashboard/install.sh <host>
```

`<host>` is a DNS name that resolves to the server; `<ip-with-dashes>.sslip.io` works without owning a domain. The install writes initial admin credentials to SSM only on first install. To take the dashboard offline: `sudo systemctl disable --now caddy clipper-dashboard clipper-dashboard-admin`.
