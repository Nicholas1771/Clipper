#!/usr/bin/env bash
# Install or update the public dashboard and separate admin API. Usage: sudo bash clipper-dashboard/install.sh <hostname>
set -euo pipefail

if (($# != 1)) || [[ ! $1 =~ ^[A-Za-z0-9.-]+$ ]]; then
  echo "Usage: install.sh <hostname>" >&2
  exit 2
fi
host="$1"
source_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
target_dir=/opt/clipper-dashboard

if ! dpkg -s python3-psycopg2 python3-boto3 python3-cryptography caddy >/dev/null 2>&1; then
  apt-get update -q
  DEBIAN_FRONTEND=noninteractive apt-get install -y -q \
    python3-psycopg2 python3-boto3 python3-cryptography caddy
fi
id clipperweb >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin clipperweb
id clipperadmin >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin clipperadmin

(cd /tmp && sudo -u postgres psql -q -v ON_ERROR_STOP=1 -d clipper_state) < "$source_dir/../airflow/sql/022_dashboard.sql"

# Admin credentials live only in SSM. A random password is generated once on
# first install; reveal it deliberately when needed rather than writing it here.
/home/ubuntu/venv/bin/python - <<'PY'
import secrets
import boto3
from botocore.exceptions import ClientError

client = boto3.client("ssm", region_name="us-east-2")
parameters = {
    "/clipper/prod/shared/dashboard-admin-username": ("String", "admin"),
    "/clipper/prod/shared/dashboard-admin-password": ("SecureString", secrets.token_urlsafe(32)),
}
for name, (kind, value) in parameters.items():
    try:
        client.get_parameter(Name=name, WithDecryption=False)
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") != "ParameterNotFound":
            raise
        client.put_parameter(Name=name, Value=value, Type=kind, Overwrite=True)
PY

rm -rf "$target_dir/clipdashboard"
install -d -m 0755 "$target_dir/clipdashboard/static"
install -d -m 0755 "$target_dir/common"
install -d -o clipperadmin -g clipperadmin -m 0755 /var/lib/clipper-dashboard/assets
install -m 0644 "$source_dir"/src/clipdashboard/*.py "$target_dir/clipdashboard/"
install -m 0644 "$source_dir"/src/clipdashboard/static/* "$target_dir/clipdashboard/static/"
install -m 0644 "$source_dir/../clipper-common/src/common/__init__.py" "$target_dir/common/__init__.py"
install -m 0644 "$source_dir/../clipper-common/src/common/credential_crypto.py" \
  "$target_dir/common/credential_crypto.py"

install -m 0644 "$source_dir/clipper-dashboard.service" /etc/systemd/system/clipper-dashboard.service
install -m 0644 "$source_dir/clipper-dashboard-admin.service" /etc/systemd/system/clipper-dashboard-admin.service
install -D -m 0644 "$source_dir/caddy-limits.conf" /etc/systemd/system/caddy.service.d/clipper.conf
sed "s/__HOST__/$host/" "$source_dir/Caddyfile" > /etc/caddy/Caddyfile
caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>&1 || { echo "Invalid Caddyfile." >&2; exit 1; }

systemctl daemon-reload
systemctl enable --quiet clipper-dashboard clipper-dashboard-admin caddy
systemctl restart clipper-dashboard clipper-dashboard-admin caddy
systemctl is-active clipper-dashboard clipper-dashboard-admin caddy
echo "Dashboard: https://$host/"
echo "Admin password is in SSM parameter /clipper/prod/shared/dashboard-admin-password."
