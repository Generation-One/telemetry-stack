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
case "$next" in ''|'(no next step was written'*) no "the next-step line (secrets/duty-person-next)";; *) echo "ok: next step: $next";; esac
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
# Every log query of the alerts, run against this Loki, as Grafana would: one it refuses or cannot finish keeps its rule
# quiet for ever, and the rule still calls itself healthy.
queries=$(docker exec "$G" cat /etc/grafana/provisioning/alerting/local-person-alerts.yaml | python3 -c '
import base64, re, sys
for block in re.split(r"(?m)^      - uid: ", sys.stdin.read())[1:]:
    if "datasourceUid: P8E80F9AEF21F6940" not in block or "expr: |-\n" not in block:
        continue
    query = []
    for line in block.split("expr: |-\n", 1)[1].split("\n"):
        if not line.startswith(" " * 16):
            break
        query.append(line[16:])
    print(block.split("\n", 1)[0], base64.b64encode("\n".join(query).encode()).decode())
') || queries=""
ran=0
while read -r uid q64; do
  [ -n "$uid" ] || continue
  ran=$((ran + 1))
  got=$(ask http://loki:3100/loki/api/v1/query "$(printf '%s' "$q64" | base64 -d)") || got=""
  case "$got" in *'"status"'*'"success"'*) ;; *) no "Loki does not answer the query of $uid, so that rule never fires: ${got:0:200}";; esac
done <<< "$queries"
if [ "$ran" -ge 5 ]; then echo "ran $ran log queries of the alerts against Loki"; else no "only $ran log queries were found to run"; fi
# a file changed after the start is not the one Grafana runs with
for f in grafana/duty-person/opening-hours.server.yaml grafana/provisioning/secrets/duty-person-to grafana/provisioning/secrets/duty-person-sender grafana/provisioning/secrets/duty-person-next; do
  [ -e "$f" ] || continue
  changed=$(find "$f" -maxdepth 0 -newermt "${started:0:19}Z") || { no "cannot tell whether $f changed after grafana started"; continue; }
  if [ -n "$changed" ]; then no "a restart: $f changed after grafana started"; fi
done
[ "$bad" = 0 ] && echo "PASS" || echo "STOP: not ready to ring a person as set up"
exit $bad
