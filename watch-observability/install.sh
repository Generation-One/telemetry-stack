#!/bin/bash
# Installs the watcher on the server that runs it (osrm-mt-1). Run as root, from this folder:
#   sudo bash install.sh
# Needs curl and jq on the server. The webhook URL must already be in /etc/watch-observability/webhook-url
# (root, 0600): see README "Watching the watcher". Safe to run twice.
set -eu
cd "$(dirname "$0")"
for tool in curl jq; do
  command -v "$tool" >/dev/null || { echo "needs $tool" >&2; exit 1; }
done
install -d -m 755 /usr/local/lib/watch-observability
install -m 755 watch-observability.sh /usr/local/lib/watch-observability/watch-observability.sh
install -d -m 700 /etc/watch-observability
if [ ! -s /etc/watch-observability/webhook-url ]; then
  echo "put the webhook URL in /etc/watch-observability/webhook-url (root, 0600) first" >&2
  exit 1
fi
chmod 600 /etc/watch-observability/webhook-url
install -m 644 watch-observability.service watch-observability.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now watch-observability.timer
systemctl list-timers watch-observability.timer --no-pager
