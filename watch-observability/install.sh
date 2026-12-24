#!/bin/bash
# Installs the watcher on the server that runs it (osrm-mt-1). Run as root, from this folder:
#   sudo bash install.sh
# Needs curl and jq on the server. The webhook URL must already be in /etc/watch-observability/webhook-url
# (root, 0600): see README "Watching the watcher". Safe to run twice.
# Do not run watch-observability.sh by hand as root before the first systemd run: it would create
# /var/lib/watch-observability as a plain folder and the unit would then fail (238/STATE_DIRECTORY).
# This script starts the unit through systemd for the first run.
set -eu
cd "$(dirname "$0")"
for tool in curl jq; do
  command -v "$tool" >/dev/null || { echo "needs $tool" >&2; exit 1; }
done
install -d -m 755 -o root -g root /usr/local/lib/watch-observability
install -m 755 -o root -g root watch-observability.sh /usr/local/lib/watch-observability/watch-observability.sh
install -d -m 700 -o root -g root /etc/watch-observability
if [ ! -s /etc/watch-observability/webhook-url ]; then
  echo "put the webhook URL in /etc/watch-observability/webhook-url (root, 0600) first" >&2
  exit 1
fi
chown root:root /etc/watch-observability /etc/watch-observability/webhook-url
chmod 700 /etc/watch-observability
chmod 600 /etc/watch-observability/webhook-url
# The duty person (T-1224): two files, made empty. Ops fills them; no new install is needed then.
for f in duty-person-to duty-person-sender; do
  [ -e "/etc/watch-observability/$f" ] || install -m 600 -o root -g root /dev/null "/etc/watch-observability/$f"
  chown root:root "/etc/watch-observability/$f"
  chmod 600 "/etc/watch-observability/$f"
done
install -m 644 -o root -g root watch-observability.service watch-observability.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now watch-observability.timer
# first run now, through systemd (the timer's first run is up to 2 minutes after boot or 5 after start)
systemctl start --no-block watch-observability.service
systemctl list-timers watch-observability.timer --no-pager
