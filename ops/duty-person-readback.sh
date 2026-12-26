#!/bin/bash
# Read-back of the duty person's set-up (T-1224), on the alert server: sudo bash ops/duty-person-readback.sh
# It reads what the RUNNING Grafana was started with, and prints no key. Exit 0 only when the phone entry is set up, the next
# step is written, the OPENING HOURS are set, everything on the ring list is watched and the servers' logs arrive; each
# missing thing is named. Not a test ring: see README.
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
case "$next" in
  ''|'(no next step was written'*) no "the next-step line (secrets/duty-person-next)";;
  '(the next step was refused'*) no "the next-step line holds a phone number or an email address: name a role only, it goes to an outside company";;
  *) echo "ok: next step: $next";;
esac
hours=$(docker exec "$G" sed -n '1s/^# hours: //p' /etc/grafana/provisioning/alerting/local-opening-hours.yaml)
if [ -z "$hours" ] || [ "$hours" = "NOT SET" ]; then no "the opening hours (ops/write-opening-hours.py, DUTY_PERSON_HOURS)"; else echo "ok: opening hours $hours"; fi
phone=$(docker exec "$G" grep -c '^ *type: pushover$' /etc/grafana/provisioning/alerting/local-duty-person.yaml)
if [ "${phone:-0}" -ge 1 ]; then echo "ok: the phone entry is in place"; else no "the phone entry (DUTY_PERSON_CONTACTS in .env)"; fi
# A rule that looks at something nobody watches never rings, and says nothing. Ask Prometheus and Loki from inside Grafana.
ask() { docker exec "$G" curl -sS -m 30 -G "$1" --data-urlencode "query=$2"; }
hosts=${RING_HOSTS:-"local.eatmeimfamous.com/merchant/api local.eatmeimfamous.com/merchant/kitchen fleet.the-local.one merchant-mt.generation.one dsp-mt.generation.one noc.generation.one osrm.mt.generation.one apt2.the-local.one/debug fogbox-cmt.generation.one/debug"}
watched=$(ask http://prometheus:9090/api/v1/query 'up{job="local-probes"} == 1') || watched=""
for h in $hosts; do
  case "$watched" in *"//$h"*) ;; *) no "not watched, so never rung: $h (prometheus.yml, job local-probes)";; esac
done
says=$(ask http://prometheus:9090/api/v1/query 'count(up{job="local-person-health"} == 1) >= 2') || says=""
case "$says" in *'"value":['*) echo "ok: Eat Me and the delivery company are asked how they are" ;; *) no "prometheus.yml has no job local-person-health that answers for both: 'Unhealthy' never rings";; esac
for s in ${RING_SERVICES:-global-noc merchant-coop merchant dsp}; do
  got=$(ask http://loki:3100/loki/api/v1/query "sum(count_over_time({service_name=\"$s\", deployment_environment_name!=\"dev\"}[26h]))") || got=""
  case "$got" in *'"value":['*) echo "ok: log lines from $s" ;; *) no "no log line from $s in 26 hours: its money and order rules see nothing";; esac
done
# Every person rule can run: its own query against this Loki and Prometheus (the same check as each morning).
python3 ops/duty-person-rules-check.py --log-hours 0 || no "the person rules do not all run (the lines above say which)"
# a file changed after the start is not the one Grafana runs with
for f in grafana/duty-person/opening-hours.server.yaml grafana/provisioning/secrets/duty-person-to grafana/provisioning/secrets/duty-person-sender grafana/provisioning/secrets/duty-person-next; do
  [ -e "$f" ] || continue
  changed=$(find "$f" -maxdepth 0 -newermt "${started:0:19}Z") || { no "cannot tell whether $f changed after grafana started"; continue; }
  if [ -n "$changed" ]; then no "a restart: $f changed after grafana started"; fi
done
[ "$bad" = 0 ] && echo "PASS" || echo "STOP: not ready to ring a person as set up"
exit $bad
