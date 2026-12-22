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
check health_ready 14-ready.json 1 -
check health_ready 15-not-ready.json 0 -

# bodies that must fail every health module, silenced or not (nothing explains them, so nothing is silenced)
for m in health_strict health_hub_dsp_none health_hub_dsp_none_coop_none health_dsp_empty; do
  check "$m" 16-no-overall-status.json 0
  check "$m" 21-empty-object.json 0
done
# an Unhealthy body with no items, or with items that name no id or status, is not silenced by any module
for m in health_hub_dsp_none health_hub_dsp_none_coop_none health_dsp_empty; do
  check "$m" 17-unhealthy-empty-items.json 0
  check "$m" 18-unhealthy-no-items-field.json 0
  check "$m" 19-unhealthy-item-no-id.json 0
  check "$m" 20-unhealthy-item-no-status.json 0
done
check health_strict 17-unhealthy-empty-items.json 0

# a target that is down or answers non-200 is NOT an unhealthy body: success 0, cel 0 (the "not answering" rule owns it)
check health_strict no-such-fixture.json 0 0
check health_hub_dsp_none no-such-fixture.json 0 0
check health_ready no-such-fixture.json 0 -

# daily books check modules (09 step 11a, G1.Noc.Global PR #31)
# clean run: both modules stay quiet
check health_books_unhealthy 22-noc-books-clean.json 1
check health_books_degraded  22-noc-books-clean.json 1
# planted gap and failed run: only health_books_unhealthy fires (no duplicate Degraded alert)
check health_books_unhealthy 23-noc-books-planted-gap.json 0
check health_books_degraded  23-noc-books-planted-gap.json 1
check health_books_unhealthy 24-noc-books-run-error.json 0
check health_books_degraded  24-noc-books-run-error.json 1
# stale (>36h), no report yet, store read error, or stuck Unknown: only health_books_degraded fires
check health_books_unhealthy 25-noc-books-stale.json 1
check health_books_degraded  25-noc-books-stale.json 0
check health_books_unhealthy 26-noc-books-no-report.json 1
check health_books_degraded  26-noc-books-no-report.json 0
check health_books_unhealthy 27-noc-books-store-error.json 1
check health_books_degraded  27-noc-books-store-error.json 0
check health_books_unhealthy 28-noc-books-unknown.json 1
check health_books_degraded  28-noc-books-unknown.json 0
# DB_CONNECTED Unhealthy while BOOKS_CHECK is Healthy: neither books-check alert fires
check health_books_unhealthy 29-noc-db-down-books-clean.json 1
check health_books_degraded  29-noc-db-down-books-clean.json 1
# missing BOOKS_CHECK, missing status, broken schemas, or non-JSON: both fail closed
for m in health_books_unhealthy health_books_degraded; do
  check "$m" 30-noc-books-missing.json 0
  check "$m" 31-noc-books-no-status.json 0
  check "$m" 13-not-json.txt 0
  check "$m" 16-no-overall-status.json 0
  check "$m" 17-unhealthy-empty-items.json 0
  check "$m" 18-unhealthy-no-items-field.json 0
  check "$m" 21-empty-object.json 0
  # HTTP 404 (e.g. before PR #31 deploys, or down NOC): success 0, cel 0 -> no false alert
  check "$m" no-such-fixture.json 0 0
done

echo "$pass passed, $fail failed"
[ "$fail" = 0 ]
