#!/bin/bash
# Tests the health modules in blackbox/blackbox.yml against canned bodies (blackbox/test/fixtures).
#   bash blackbox/test/test.sh        (needs docker and curl; run it where Docker is, e.g. on observability, not on mai)
# It starts the real blackbox exporter (the version the stack runs) and a tiny web server (busybox httpd from the
# prom/prometheus image the stack already uses) that serves the fixtures, probes each fixture through each module,
# and checks probe_success. It starts two throwaway containers on a throwaway network and removes them again.
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
IMG=${BLACKBOX_IMAGE:-prom/blackbox-exporter:v0.30.0}
NET=t1211bb-$$
pass=0
fail=0
cleanup() {
  docker rm -f "t1211-bb-$$" "t1211-fx-$$" >/dev/null 2>&1
  docker network rm "$NET" >/dev/null 2>&1
}
trap cleanup EXIT
docker network create "$NET" >/dev/null || exit 1

# fixtures served by busybox httpd (the same image the stack's alert-sink uses)
docker run -d --rm --name "t1211-fx-$$" --network "$NET" --network-alias fx --memory 32m -v "$HERE/fixtures:/f:ro" \
  --entrypoint /bin/httpd "${FIXTURE_IMAGE:-prom/prometheus}" -f -p 8000 -h /f >/dev/null
docker run -d --rm --name "t1211-bb-$$" --network "$NET" -v "$HERE/../blackbox.yml:/etc/blackbox/blackbox.yml:ro" \
  "$IMG" --config.file=/etc/blackbox/blackbox.yml >/dev/null
sleep 3
IP=$(docker inspect "t1211-bb-$$" --format "{{(index .NetworkSettings.Networks \"$NET\").IPAddress}}")

probe() { # module fixture -> prints probe_success
  curl -s -m 20 "http://$IP:9115/probe?module=$1&target=http://fx:8000/$2" | sed -n 's/^probe_success \([01]\).*/\1/p'
}
check() { # module fixture expected(1=up,0=alert)
  got=$(probe "$1" "$2")
  if [ "$got" = "$3" ]; then pass=$((pass + 1)); echo "ok   $1 $2 -> $got"; else fail=$((fail + 1)); echo "FAIL $1 $2: expected $3, got '$got'"; fi
}

# health_strict: any overall Unhealthy fails
check health_strict 01-healthy.json 1
check health_strict 02-degraded.json 1
check health_strict 03-hub-dsp-none.json 0
check health_strict 08-dsp-empty.json 0
check health_strict 11-optional-item-unhealthy.json 1
check health_strict 13-not-json.txt 0
# health_hub_dsp_none: only the DSP_NONE_CONFIGURED reason is silenced
check health_hub_dsp_none 01-healthy.json 1
check health_hub_dsp_none 02-degraded.json 1
check health_hub_dsp_none 03-hub-dsp-none.json 1
check health_hub_dsp_none 04-hub-coop-none-active-only.json 0
check health_hub_dsp_none 05-hub-dsp-none-and-coop-none.json 0
check health_hub_dsp_none 06-hub-dsp-none-and-seller-missing.json 0
check health_hub_dsp_none 07-hub-dsp-auth-failed.json 0
check health_hub_dsp_none 12-unhealthy-no-error-code.json 0
check health_hub_dsp_none 11-optional-item-unhealthy.json 1
check health_hub_dsp_none 13-not-json.txt 0
# health_hub_dsp_none_coop_none: opamfusion and rhs
check health_hub_dsp_none_coop_none 03-hub-dsp-none.json 1
check health_hub_dsp_none_coop_none 04-hub-coop-none-active-only.json 1
check health_hub_dsp_none_coop_none 05-hub-dsp-none-and-coop-none.json 1
check health_hub_dsp_none_coop_none 06-hub-dsp-none-and-seller-missing.json 0
check health_hub_dsp_none_coop_none 07-hub-dsp-auth-failed.json 0
# health_dsp_empty: apt2 chinatown and foodcoop, dev1b
check health_dsp_empty 08-dsp-empty.json 1
check health_dsp_empty 10-dsp-coop-none-only.json 1
check health_dsp_empty 09-dsp-empty-and-osrm-down.json 0
check health_dsp_empty 03-hub-dsp-none.json 0
check health_dsp_empty 01-healthy.json 1
# health_ready (3.x)
check health_ready 14-ready.json 1
check health_ready 15-not-ready.json 0

echo "$pass passed, $fail failed"
[ "$fail" = 0 ]
