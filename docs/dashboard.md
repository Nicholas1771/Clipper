# Dashboard

A public, read-only view of the application state, served at `https://<host>/`. There is no login, so anyone with the link can read it.

| Page | Shows |
|---|---|
| Overview | Posts and cost for today, week, month and year; upcoming posts, recent failures, accounts and candidate caches |
| Runs | Posts by account, creator, platform and outcome |
| Costs | Cost by account, creator, AI model and task |
| Top clips | Posts above 1,000 views, as recorded by the 11 p.m. end-of-day report |
| State | Every state table, with sorting, search and paging |

## Figures

- Costs are in CAD at list price, not invoices. Search before 2026-12-29 is the previous provider's per-result price.
- AI calls that Gemini refused cost nothing. The few calls with no usable response are estimated at the average of similar calls.
- AWS is an estimate from `clipper.fixed_costs`. Update it on the host when the bill changes: `sudo -u postgres psql -d clipper_state -c "UPDATE clipper.fixed_costs SET usd_per_day = 0.25"`.
- Data is cached for 30 seconds and the page refreshes every minute.

## Security

- The app connects as PostgreSQL role `clipperweb`, which can only `SELECT` the tables listed in [022_dashboard.sql](../airflow/sql/022_dashboard.sql). A new table stays hidden until it is added there.
- Token and secret tables are not granted, and neither is `app_settings`, which holds the alert email addresses.
- Values that look like tokens, keys or email addresses are replaced with `[hidden]`.
- The service runs as its own user, cannot read `/home`, and has no network access beyond localhost. Caddy serves HTTPS on ports 80 and 443; both are CPU and memory limited so traffic cannot starve publishing.

## Install or update

On the host, after updating the checkout:

```bash
sudo bash clipper-dashboard/install.sh <host>
```

`<host>` is a DNS name that resolves to the server; `<ip-with-dashes>.sslip.io` works without owning a domain. To take the dashboard offline: `sudo systemctl disable --now caddy clipper-dashboard`.
