#!/bin/bash
# Tests watch-observability.sh against a fake status page and a fake webhook on loopback.
#   bash watch-observability/test/test.sh        (needs bash, curl, jq, python3; changes nothing outside a temp dir)
# It checks: one firing post on the 3rd failure in a row and no repeat; one resolved post; a failed post is
# retried and goes through once; no answer counts as a failure; the heartbeat is sent every run; the webhook
# URL never appears in the output. The duty person (T-1224): nobody is told while their files are missing or empty;
# once filled they are told by themselves, whatever the webhook does, and the webhook whatever happens to their way.
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
SCRIPT="$HERE/../watch-observability.sh"
D=$(mktemp -d)
PORT=$((20000 + RANDOM % 20000))
pass=0
fail=0
reachable_runs=0
SP=
cleanup() { [ -n "$SP" ] && kill "$SP" 2>/dev/null; rm -rf "$D"; }
trap cleanup EXIT

mkdir -p "$D/state" "$D/cred"
printf 'http://127.0.0.1:%s/hook/FAKETOKEN\n' "$PORT" > "$D/cred/webhook-url"
chmod 600 "$D/cred/webhook-url"
echo 200 > "$D/code"
echo 200 > "$D/hookcode"
echo 200 > "$D/personcode"
python3 "$HERE/fake-server.py" "$PORT" "$D" &
SP=$!
for _ in $(seq 1 25); do curl -s -o /dev/null "http://127.0.0.1:$PORT/x" && break; sleep 0.2; done

run() {
  [ -n "$SP" ] && reachable_runs=$((reachable_runs + 1))
  STATE_DIRECTORY="$D/state" CREDENTIALS_DIRECTORY="$D/cred" WATCH_URL_BASE="http://127.0.0.1:$PORT" \
    WATCH_PERSON_URL="http://127.0.0.1:$PORT/person" bash "$SCRIPT" >> "$D/out.log" 2>&1
}
told() { [ -f "$D/person.jsonl" ] && wc -l < "$D/person.jsonl" || echo 0; }      # every attempt on the person's way
field() { sed -n "${1}p" "$D/person.jsonl" | cut -f1 | jq -r ".$2"; }
posts() { [ -f "$D/posts.jsonl" ] && wc -l < "$D/posts.jsonl" || echo 0; }          # every attempt the webhook saw
accepted() { [ -f "$D/posts.jsonl" ] && grep -c $'\t200$' "$D/posts.jsonl" || echo 0; } # answered 200
status_of() { sed -n "${1}p" "$D/posts.jsonl" | cut -f1 | jq -r .status; }
check() { # name expected actual
  if [ "$2" = "$3" ]; then pass=$((pass + 1)); echo "ok   $1"; else fail=$((fail + 1)); echo "FAIL $1: expected '$2', got '$3'"; fi
}

run; check "healthy: no post" 0 "$(posts)"
echo 503 > "$D/code"
run; run; check "2 failures in a row: no post" 0 "$(posts)"
run; check "3rd failure in a row: one post" 1 "$(posts)"
check "  it is a firing post" firing "$(status_of 1)"
run; run; check "failures 4 and 5: no repeat" 1 "$(posts)"
echo 200 > "$D/code"
run; check "recovery: exactly one more post" 2 "$(posts)"
check "  it is a resolved post" resolved "$(status_of 2)"
run; run; check "healthy again: nothing more" 2 "$(posts)"

# a short blip that never alerted must not backdate a later outage (since is cleared on a 200)
echo 503 > "$D/code"
run
check "blip: failure started a 'since' time" 1 "$([ -n "$(cat "$D/state/since")" ] && echo 1 || echo 0)"
echo 200 > "$D/code"
run
check "  recovered without ever alerting: 'since' cleared" 0 "$([ -n "$(cat "$D/state/since")" ] && echo 1 || echo 0)"
check "  and no post was made" 2 "$(posts)"

# a post that is refused is retried on the next run, and goes out once when the webhook is back
echo 503 > "$D/code"; echo 500 > "$D/hookcode"
run; run; run
check "webhook refusing at the 3rd failure: tried once" 3 "$(posts)"
run
check "  tried again on the next run" 4 "$(posts)"
echo 200 > "$D/hookcode"
run
check "  webhook back: tried and accepted" 5 "$(posts)"
check "  accepted posts so far (firing, resolved, firing)" 3 "$(accepted)"
run; check "  and then no repeat" 5 "$(posts)"
echo 200 > "$D/code"
run; check "recovery after that alert: one resolved" 6 "$(posts)"
check "  accepted posts so far" 4 "$(accepted)"

# the duty person (T-1224). Everything above ran with no files for them at all.
check "no files for the person: nobody told" 0 "$(told)"
: > "$D/cred/duty-person-to"; : > "$D/cred/duty-person-sender"
echo 503 > "$D/code"; run; run; run
check "empty files: still nobody told" 0 "$(told)"
check "  the webhook is told as before" 7 "$(posts)"
printf 'FAKEPERSON\n' > "$D/cred/duty-person-to"; printf 'FAKESENDER\n' > "$D/cred/duty-person-sender"
run
check "files filled during the outage: person told at once" 1 "$(told)"
check "  it rings until acknowledged" 2 "$(field 1 priority)"
check "  to the person in the file" FAKEPERSON "$(field 1 user)"
check "  sent with our key from the file" FAKESENDER "$(field 1 token)"
check "  retry and expire are set" "60 3600" "$(field 1 retry) $(field 1 expire)"
check "  the webhook is not told twice" 7 "$(posts)"
run
check "  and the person is not told twice" 1 "$(told)"
echo 200 > "$D/code"; run
check "recovery: one quiet message to the person" 2 "$(told)"
check "  with low priority" -1 "$(field 2 priority)"
check "  and the resolve to the webhook" 8 "$(posts)"
echo 503 > "$D/code"; echo 500 > "$D/hookcode"; run; run; run
check "webhook down (the Arc host is down): the person is told all the same" 3 "$(told)"
echo 200 > "$D/hookcode"; echo 200 > "$D/code"; run
check "  recovery: the person hears it, and the webhook that never got the alarm gets no resolve" "4 9" "$(told) $(posts)"
echo 503 > "$D/code"; echo 500 > "$D/personcode"; run; run; run
check "the person's way refusing: the webhook is told all the same" 10 "$(posts)"
check "  and it was tried" 5 "$(told)"
echo 200 > "$D/personcode"; run
check "  tried again on the next run, the webhook not repeated" "6 10" "$(told) $(posts)"
echo 200 > "$D/code"; run
check "  recovery: both told once" "7 11" "$(told) $(posts)"
echo 503 > "$D/code"
export WATCH_PERSON_AGAIN_RUNS=2
run; run; run
check "a long outage: told at the 3rd failure" 8 "$(told)"
run
check "  not on the next run" 8 "$(told)"
run
check "  but again two runs later (2 hours as shipped)" 9 "$(told)"
check "  the webhook is told once, as before" 12 "$(posts)"
unset WATCH_PERSON_AGAIN_RUNS
echo 200 > "$D/code"; echo 500 > "$D/personcode"; run
echo 503 > "$D/code"; echo 200 > "$D/personcode"; run; run; run
check "a new outage after an unsent 'it is back': the person is told again" "11 2" "$(told) $(field 11 priority)"
echo 200 > "$D/code"; run
check "  and then hears that it is back" "12 -1" "$(told) $(field 12 priority)"
check "neither of the person's values appears in the output" 0 "$(grep -c -e FAKEPERSON -e FAKESENDER "$D/out.log")"

# no answer at all counts as a failure (the server is stopped for these three runs)
kill "$SP"; wait "$SP" 2>/dev/null; SP=
run; run; run
check "no answer, 3 runs: failure count 3" 3 "$(tr ' ' '\n' < "$D/state/last-check" | sed -n 's/^fails=//p')"
check "  status shown as 000" 000 "$(tr ' ' '\n' < "$D/state/last-check" | sed -n 's/^status=//p')"
# a local fault (state folder can't be created) must fail the unit, unlike an unreachable observability
rc=0
STATE_DIRECTORY=/proc/no-such-dir/state CREDENTIALS_DIRECTORY="$D/cred" WATCH_URL_BASE="http://127.0.0.1:$PORT" \
  bash "$SCRIPT" > /dev/null 2>&1 || rc=$?
check "local fault (state folder can't be created): non-zero exit" 1 "$([ "$rc" -ne 0 ] && echo 1 || echo 0)"

# the status page's CGI scripts: beat (POST only, 500 on a failed write) and heartbeat
CGI="$HERE/../../watch-status/www/cgi-bin"
BD="$D/beatdir"; mkdir -p "$BD"
out=$(REQUEST_METHOD=GET BEAT_STATE_DIR="$BD" sh "$CGI/beat"); check "beat: GET answers 405" 1 "$(printf '%s' "$out" | grep -c '405')"
out=$(REQUEST_METHOD=POST BEAT_STATE_DIR="$BD" sh "$CGI/beat"); check "beat: POST answers ok" 1 "$(printf '%s' "$out" | grep -c 'ok')"
check "  and records the time" 1 "$([ -s "$BD/last-beat" ] && echo 1 || echo 0)"
check "  no temp file left behind" 0 "$(find "$BD" -name 'last-beat.*' | wc -l)"
out=$(REQUEST_METHOD=POST BEAT_STATE_DIR="$D/no-such-dir" sh "$CGI/beat"); check "beat: write failure answers 500" 1 "$(printf '%s' "$out" | grep -c '500')"
out=$(BEAT_STATE_DIR="$BD" STARTED_FILE="$D/none" sh "$CGI/heartbeat"); check "heartbeat: fresh beat answers beating" 1 "$(printf '%s' "$out" | grep -c 'watcher=beating')"
echo $(( $(date +%s) - 700 )) > "$BD/last-beat"
out=$(BEAT_STATE_DIR="$BD" STARTED_FILE="$D/none" sh "$CGI/heartbeat"); check "heartbeat: 700 s old and not just started: 503" 1 "$(printf '%s' "$out" | grep -c '503')"
echo $(( $(date +%s) - 60 )) > "$D/started"
out=$(BEAT_STATE_DIR="$BD" STARTED_FILE="$D/started" sh "$CGI/heartbeat"); check "heartbeat: stale but container started a minute ago: grace, 200" 1 "$(printf '%s' "$out" | grep -c 'watcher=starting')"

check "heartbeat sent on every run that could reach the server" "$reachable_runs" "$(wc -l < "$D/beats")"
check "the webhook URL never appears in the output" 0 "$(grep -c FAKETOKEN "$D/out.log")"
check "state files are private (0600)" 0 "$(find "$D/state" -type f ! -perm 600 | wc -l)"

echo "$pass passed, $fail failed"
[ "$fail" = 0 ]
