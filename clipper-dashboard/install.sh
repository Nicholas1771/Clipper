#!/usr/bin/env bash
# Install or update the public read-only dashboard. Usage: sudo bash clipper-dashboard/install.sh <hostname>
set -euo pipefail

if (($# != 1)) || [[ ! $1 =~ ^[A-Za-z0-9.-]+$ ]]; then
  echo "Usage: install.sh <hostname>" >&2
  exit 2
fi
host="$1"
source_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
target_dir=/opt/clipper-dashboard

if ! dpkg -s python3-psycopg2 caddy >/dev/null 2>&1; then
  apt-get update -q
  DEBIAN_FRONTEND=noninteractive apt-get install -y -q python3-psycopg2 caddy
fi
id clipperweb >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin clipperweb

(cd /tmp && sudo -u postgres psql -q -v ON_ERROR_STOP=1 -d clipper_state) < "$source_dir/../airflow/sql/022_dashboard.sql"

rm -rf "$target_dir/clipdashboard"
install -d -m 0755 "$target_dir/clipdashboard/static"
install -m 0644 "$source_dir"/src/clipdashboard/*.py "$target_dir/clipdashboard/"
install -m 0644 "$source_dir"/src/clipdashboard/static/* "$target_dir/clipdashboard/static/"

install -m 0644 "$source_dir/clipper-dashboard.service" /etc/systemd/system/clipper-dashboard.service
install -D -m 0644 "$source_dir/caddy-limits.conf" /etc/systemd/system/caddy.service.d/clipper.conf
sed "s/__HOST__/$host/" "$source_dir/Caddyfile" > /etc/caddy/Caddyfile
caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>&1 || { echo "Invalid Caddyfile." >&2; exit 1; }

systemctl daemon-reload
systemctl enable --quiet clipper-dashboard caddy
systemctl restart clipper-dashboard caddy
systemctl is-active clipper-dashboard caddy
echo "Dashboard: https://$host/"
