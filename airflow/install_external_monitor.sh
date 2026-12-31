#!/usr/bin/env bash
set -euo pipefail

if (($# != 2)) || [[ ! "$1" =~ ^i-[0-9a-f]{8,17}$ ]] || [[ ! "$2" =~ ^[a-z]{2}(-gov)?-[a-z]+-[0-9]+$ ]]; then
  echo "Usage: sudo bash airflow/install_external_monitor.sh <instance-id> <aws-region>" >&2
  exit 2
fi

repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
sed -e "s/__INSTANCE_ID__/$1/" -e "s/__REGION__/$2/" "$repo_root/airflow/systemd/clipper-external-monitor.service" \
  | sudo tee /etc/systemd/system/clipper-external-monitor.service >/dev/null
sudo chmod 0644 /etc/systemd/system/clipper-external-monitor.service
sudo install -o root -g root -m 0644 "$repo_root/airflow/systemd/clipper-external-monitor.timer" \
  /etc/systemd/system/clipper-external-monitor.timer
sudo rm -f /etc/default/clipper-external-monitor
sudo systemctl daemon-reload
sudo systemctl enable --now clipper-external-monitor.timer
sudo systemctl start clipper-external-monitor.service
sudo systemctl is-active --quiet clipper-external-monitor.timer
echo "Monitor timer is active; confirm metrics and CloudWatch alarms separately."
