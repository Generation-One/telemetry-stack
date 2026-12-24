#!/bin/bash
# Read-back of the duty person's set-up (T-1224), on the alert server: sudo bash ops/duty-person-readback.sh
# It reads what the RUNNING Grafana was started with, and prints no key. Exit 0 only when the phone entry is set up, the next
# step is written and the OPENING HOURS are set; each missing thing is named. Not a test ring: see README.
set -u
cd "$(dirname "$0")/.." || exit 1
G=${GRAFANA_CONTAINER:-grafana}
bad=0
no() { echo "MISSING: $*"; bad=1; }
started=$(docker inspect "$G" --format '{{.State.StartedAt}}') || { echo "STOP: no container called grafana"; exit 1; }
[ "$(docker inspect "$G" --format '{{.State.Running}}')" = true ] || { echo "STOP: grafana is not running"; exit 1; }
environ=$(docker exec "$G" cat /proc/1/environ | tr '\0' '\n') || { echo "STOP: cannot read what grafana was started with"; exit 1; }
value() { printf '%s\n' "$environ" | sed -n "s/^$1=//p" | head -n 1; }
for name in DUTY_PERSON_TO DUTY_PERSON_SENDER; do
  v=$(value "$name"); if [ -z "$v" ] || [ "$v" = not-set ]; then no "$name is not set"; else echo "ok: $name is set"; fi
done
next=$(value DUTY_PERSON_NEXT)
case "$next" in ''|'(no next step was written'*) no "the next-step line (secrets/duty-person-next)";; *) echo "ok: next step: $next";; esac
hours=$(docker exec "$G" sed -n '1s/^# hours: //p' /etc/grafana/provisioning/alerting/local-opening-hours.yaml)
if [ -z "$hours" ] || [ "$hours" = "NOT SET" ]; then no "the opening hours (ops/write-opening-hours.py, DUTY_PERSON_HOURS)"; else echo "ok: opening hours $hours"; fi
phone=$(docker exec "$G" grep -c '^ *type: pushover$' /etc/grafana/provisioning/alerting/local-duty-person.yaml)
if [ "${phone:-0}" -ge 1 ]; then echo "ok: the phone entry is in place"; else no "the phone entry (DUTY_PERSON_CONTACTS in .env)"; fi
# a file changed after the start is not the one Grafana runs with
since=$(date -d "${started%.*}Z" +%s 2>/dev/null) || since=""
[ -n "$since" ] || { no "when grafana started (cannot tell whether a restart is needed)"; since=9999999999; }
for f in grafana/duty-person/opening-hours.server.yaml grafana/provisioning/secrets/duty-person-to grafana/provisioning/secrets/duty-person-sender grafana/provisioning/secrets/duty-person-next; do
  if [ -e "$f" ] && [ "$(stat -c %Y "$f")" -gt "$since" ]; then no "a restart: $f changed after grafana started"; fi
done
[ "$bad" = 0 ] && echo "PASS" || echo "STOP: not ready to ring a person as set up"
exit $bad
