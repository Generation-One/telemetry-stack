#!/bin/bash
# Installs the watcher on the server that runs it (osrm-mt-1). Run as root, from this folder:
#   sudo bash install.sh
# Needs curl and jq on the server. Run it again after filling or emptying the duty person's files, or after new opening hours (README). The webhook URL must already be in /etc/watch-observability/webhook-url
# (root, 0600): see README "Watching the watcher". Safe to run twice.
# Do not run watch-observability.sh by hand as root before the first systemd run: it would create
# /var/lib/watch-observability as a plain folder and the unit would then fail (238/STATE_DIRECTORY).
# This script starts the unit through systemd for the first run.
set -eu
cd "$(dirname "$0")"
for tool in curl jq; do
  command -v "$tool" >/dev/null || { echo "needs $tool" >&2; exit 1; }
done
# The duty person's next-step line names a role: it is sent to an outside company, so a number or an address is refused.
next=/etc/watch-observability/duty-person-next
if [ -s "$next" ] && tr '\n\t' '  ' < "$next" | grep -qE '[0-9]([[:space:].()/-]*[0-9]){5,}|@'; then
  echo "REFUSED: $next holds a phone number or an email address. Name a role only, then run this again. Nothing was changed." >&2
  exit 1
fi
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
# The duty person (T-1224): three files, made empty here. Once the first two are BOTH filled, running this again adds them
# to the unit (and the next-step line when it is filled too); otherwise the unit is as it was, so the person can never stop
# the watcher from starting. Opening hours: the file "opening-hours" beside this script (ops/write-opening-hours.py).
for f in duty-person-to duty-person-sender duty-person-next; do
  [ -e "/etc/watch-observability/$f" ] || install -m 600 -o root -g root /dev/null "/etc/watch-observability/$f"
  chown root:root "/etc/watch-observability/$f"
  chmod 600 "/etc/watch-observability/$f"
done
dropin=/etc/systemd/system/watch-observability.service.d
if [ -s /etc/watch-observability/duty-person-to ] && [ -s /etc/watch-observability/duty-person-sender ]; then
  install -d -m 755 -o root -g root "$dropin"
  {
    echo '[Service]'
    for f in duty-person-to duty-person-sender duty-person-next; do
      if [ -s "/etc/watch-observability/$f" ]; then echo "LoadCredential=$f:/etc/watch-observability/$f"; fi
    done
  } > "$dropin/duty-person.conf"
  echo "duty person: ON"
  [ -s /etc/watch-observability/duty-person-next ] || echo "duty person: next step NOT WRITTEN (/etc/watch-observability/duty-person-next)"
else
  rm -f "$dropin/duty-person.conf"
  echo "duty person: OFF (duty-person-to and duty-person-sender are not both filled)"
fi
hours=/usr/local/lib/watch-observability/opening-hours
[ -f opening-hours ] && install -m 644 -o root -g root opening-hours "$hours"
if [ -s "$hours" ]; then echo "opening hours: $(sed -n '1s/^# hours: //p' "$hours")"; else echo "opening hours: NOT SET, the duty person is rung at any hour"; fi
install -m 644 -o root -g root watch-observability.service watch-observability.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now watch-observability.timer
# first run now, through systemd (the timer's first run is up to 2 minutes after boot or 5 after start)
systemctl start --no-block watch-observability.service
systemctl list-timers watch-observability.timer --no-pager
