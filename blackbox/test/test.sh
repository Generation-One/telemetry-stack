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

probe() { # module target-path -> prints "probe_success probe_failed_due_to_cel"
  local out
  out=$(curl -s -m 20 "http://$IP:9115/probe?module=$1&target=http://fx:8000/$2")
  echo "$(printf '%s\n' "$out" | sed -n 's/^probe_success \([01]\).*/\1/p') $(printf '%s\n' "$out" | sed -n 's/^probe_failed_due_to_cel \([01]\).*/\1/p')"
}
# check module fixture expected_success [expected_cel]. expected_cel defaults to "the body check failed exactly
# when the probe failed" (1 when success is 0, 0 when success is 1): the metric the Grafana rules read.
# For a down target pass 0 as the 4th argument: it must NOT count as an unhealthy body.
# Pass "-" as the 4th argument for a module with no CEL expression (health_ready): only probe_success is compared.
check() {
  local want_cel=${4:-$((1 - $3))} got
  got=$(probe "$1" "$2")
  if [ "$want_cel" = "-" ]; then got="${got% *} -"; fi
  if [ "$got" = "$3 $want_cel" ]; then pass=$((pass + 1)); echo "ok   $1 $2 -> success=${got% *} cel=${got#* }"
  else fail=$((fail + 1)); echo "FAIL $1 $2: expected '$3 $want_cel', got '$got'"; fi
}

# health_strict: any overall Unhealthy fails
check health_strict 01-healthy.json 1
check health_strict 02-degraded.json 1
check health_strict 03-hub-dsp-none.json 0
check health_strict 08-dsp-empty.json 0
check health_strict 11-optional-item-unhealthy.json 1
check health_strict 13-not-json.txt 0
# health_hub_dsp_auth (the duty person's reading of a restaurant's server): Unhealthy, or DSP_AUTH_CHECK Degraded
check health_hub_dsp_auth 01-healthy.json 1
check health_hub_dsp_auth 02-degraded.json 0
check health_hub_dsp_auth 37-3x-hub-dsp-auth-degraded.json 0
check health_hub_dsp_auth 38-3x-hub-other-degraded.json 1
check health_hub_dsp_auth 39-degraded-no-items-field.json 1
check health_hub_dsp_auth 40-degraded-item-no-id.json 1
check health_hub_dsp_auth 41-degraded-dsp-auth-no-status.json 1
check health_hub_dsp_auth 07-hub-dsp-auth-failed.json 0
check health_hub_dsp_auth 03-hub-dsp-none.json 0
check health_hub_dsp_auth 11-optional-item-unhealthy.json 1
check health_hub_dsp_auth 13-not-json.txt 0
check health_hub_dsp_auth 16-no-overall-status.json 0
check health_hub_dsp_auth 21-empty-object.json 0
check health_hub_dsp_auth no-such-fixture.json 0 0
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
# 3.x bodies (22 to 36, 43 to 46) carry no errorCode, so the silences that go by reason code no longer fit them
check health_hub_dsp_none 22-3x-hub-no-dsp.json 0
check health_dsp_empty 27-3x-dsp-empty.json 0
# health_dsp_empty_by_id: dev1b's DSP
check health_dsp_empty_by_id 27-3x-dsp-empty.json 1
check health_dsp_empty_by_id 28-3x-dsp-empty-and-osrm-down.json 0
check health_dsp_empty_by_id 32-3x-dsp-empty-no-overall-status.json 0
check health_dsp_empty_by_id 34-3x-dsp-empty-optional-unhealthy.json 1
check health_dsp_empty_by_id 36-3x-dsp-empty-item-no-isrequired.json 0
check health_dsp_empty_by_id 25-3x-hub-healthy.json 1
check health_dsp_empty_by_id 33-healthy-empty-items.json 1
check health_dsp_empty_by_id 22-3x-hub-no-dsp.json 0
check health_dsp_empty_by_id 13-not-json.txt 0
# health_hub_no_dsp: a 3.x Hub without a delivery company. Every required check that isn't Healthy fails, except DSP_AUTH_CHECK Unhealthy
check health_hub_no_dsp 22-3x-hub-no-dsp.json 1
check health_hub_no_dsp 23-3x-hub-no-dsp-no-coop.json 0
check health_hub_no_dsp 24-3x-hub-no-dsp-db-down.json 0
check health_hub_no_dsp 25-3x-hub-healthy.json 1
check health_hub_no_dsp 26-3x-hub-coop-sync-missed.json 0
check health_hub_no_dsp 30-3x-hub-no-dsp-optional-unhealthy.json 1
check health_hub_no_dsp 31-3x-hub-item-no-isrequired.json 0
check health_hub_no_dsp 29-3x-hub-healthy-optional-unhealthy.json 1
check health_hub_no_dsp 33-healthy-empty-items.json 0
check health_hub_no_dsp 42-healthy-no-items-field.json 0
check health_hub_no_dsp 43-3x-hub-no-dsp-coop-sync-missed.json 0
check health_hub_no_dsp 44-3x-hub-dsp-key-refused.json 0
check health_hub_no_dsp 45-3x-hub-empty-no-seller.json 0
check health_hub_no_dsp 46-3x-hub-no-dsp-not-checked-yet.json 0
check health_hub_no_dsp 41-degraded-dsp-auth-no-status.json 0
check health_hub_no_dsp 13-not-json.txt 0
# health_trading: Eat Me's Hub, Degraded fails too
check health_trading 25-3x-hub-healthy.json 1
check health_trading 26-3x-hub-coop-sync-missed.json 0
check health_trading 22-3x-hub-no-dsp.json 0
check health_trading 29-3x-hub-healthy-optional-unhealthy.json 1
check health_trading 13-not-json.txt 0
# health_strict on a 3.x DSP: the lasting "sync is stale" (Degraded) passes, an empty DSP does not
check health_strict 35-3x-dsp-coop-sync-stale.json 1
check health_strict 27-3x-dsp-empty.json 0
# health_ready (3.x)
check health_ready 14-ready.json 1 -
check health_ready 15-not-ready.json 0 -

# bodies that must fail every health module, silenced or not (nothing explains them, so nothing is silenced)
for m in health_strict health_hub_dsp_none health_hub_dsp_none_coop_none health_dsp_empty health_dsp_empty_by_id health_hub_no_dsp health_trading; do
  check "$m" 16-no-overall-status.json 0
  check "$m" 21-empty-object.json 0
done
# an Unhealthy body with no items, or with items that name no id or status, is not silenced by any module
for m in health_hub_dsp_none health_hub_dsp_none_coop_none health_dsp_empty health_dsp_empty_by_id health_hub_no_dsp; do
  check "$m" 17-unhealthy-empty-items.json 0
  check "$m" 18-unhealthy-no-items-field.json 0
  check "$m" 19-unhealthy-item-no-id.json 0
  check "$m" 20-unhealthy-item-no-status.json 0
done
check health_strict 17-unhealthy-empty-items.json 0
check health_trading 17-unhealthy-empty-items.json 0

# a target that is down or answers non-200 is NOT an unhealthy body: success 0, cel 0 (the "not answering" rule owns it)
check health_strict no-such-fixture.json 0 0
check health_hub_dsp_none no-such-fixture.json 0 0
check health_dsp_empty_by_id no-such-fixture.json 0 0
check health_hub_no_dsp no-such-fixture.json 0 0
check health_trading no-such-fixture.json 0 0
check health_ready no-such-fixture.json 0 -

echo "$pass passed, $fail failed"
[ "$fail" = 0 ]
