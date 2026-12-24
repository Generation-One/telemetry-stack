#!/bin/bash
# watch-observability.sh: the watcher for observability's alert system.
# Local's live alerts (Grafana on observability.generation.one) can't announce their own death, so this
# runs on another Local-owned server (osrm-mt-1) every 5 minutes. T-1211, master plan part 09 step 1.
#
# Every run:
#   1. asks observability's status page (watch-status, port 3216) whether Grafana, Prometheus and the
#      once-a-minute probes are all working: HTTP 200 = yes, anything else (or no answer) = no;
#   2. tells observability it ran (POST /cgi-bin/beat). Observability probes that heartbeat back, so a
#      dead timer here does not go unnoticed either;
#   3. counts failures in a row. On the 3rd it posts ONE message to the same Arc webhook the Grafana
#      alerts use (JSON status, title, message). When the status page answers 200 again it posts ONE
#      "resolved". If a post fails it is retried on the next run, never repeated once it has gone.
#
# A PERSON AS SECOND RECEIVER (T-1224): when the files duty-person-to and duty-person-sender are not empty, step 3 also
# tells the duty person, by Pushover, straight from this server: the webhook above ends on the Arc host, so without this
# nobody hears that the alert system is down while that host is down too. Each of the two is retried on its own.
#
# Exit status: 0 whenever the checks ran, even if observability is down (that is the thing it reports).
# Non-zero only for a local fault (no temp dir, state folder or state files that can't be written), so
# systemd shows the unit as failed.
#
# The webhook URL is a secret: it is read from a root-only file (a systemd credential), written into a
# private curl config file, and is never on a command line, in the journal or in a message.
# The only output is a line of words and numbers in the journal and in "last-check".
set -euo pipefail
umask 077

BASE=${WATCH_URL_BASE:-http://observability.generation.one:3216}
STATE=${STATE_DIRECTORY:-/var/lib/watch-observability}
CREDDIR=${CREDENTIALS_DIRECTORY:-/etc/watch-observability}
CRED=$CREDDIR/webhook-url
PERSON_URL=${WATCH_PERSON_URL:-https://api.pushover.net/1/messages.json}
NEED=${WATCH_FAILS_NEEDED:-3}
EVERY_MIN=${WATCH_INTERVAL_MIN:-5}
AGAIN=${WATCH_PERSON_AGAIN_RUNS:-24}

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$STATE"

now() { date -u +%Y-%m-%dT%H:%M:%SZ; }
log() { echo "$*"; }
num() { case "$1" in '' | *[!0-9]*) echo 0 ;; *) echo "$1" ;; esac; }

fails=$(num "$(cat "$STATE/fails" 2>/dev/null || true)")
alerted=0
[ "$(cat "$STATE/alerted" 2>/dev/null || true)" = 1 ] && alerted=1
since=$(cat "$STATE/since" 2>/dev/null || true)
told=0
[ "$(cat "$STATE/person" 2>/dev/null || true)" = 1 ] && told=1

# post STATUS TITLE MESSAGE: returns 0 only if the webhook answered 2xx.
post() {
  local url c
  [ -r "$CRED" ] || { log "webhook file not readable"; return 1; }
  url=$(tr -d '\r\n' < "$CRED")
  [ -n "$url" ] || { log "webhook file empty"; return 1; }
  jq -n --arg s "$1" --arg t "$2" --arg m "$3" '{status: $s, title: $t, message: $m}' > "$TMP/payload.json" || return 1
  {
    printf 'url = "%s"\n' "$url"
    printf 'header = "Content-Type: application/json"\n'
    printf 'data-binary = "@%s"\n' "$TMP/payload.json"
  } > "$TMP/curl.cfg"
  url=
  c=$(curl -s -m 20 -o /dev/null -w '%{http_code}' -K "$TMP/curl.cfg" 2>/dev/null) || true
  rm -f "$TMP/curl.cfg"
  case "$c" in
    2??) return 0 ;;
    *) log "webhook answered ${c:-none}"; return 1 ;;
  esac
}

# person_set: true when both of the person's files hold something; leaves the trimmed values in $TMP.
person_set() {
  local f
  for f in duty-person-to duty-person-sender; do
    [ -r "$CREDDIR/$f" ] || return 1
    tr -d '[:space:]' < "$CREDDIR/$f" > "$TMP/$f"
    [ -s "$TMP/$f" ] || return 1
  done
}

# tell TITLE MESSAGE PRIORITY: to the duty person. Returns 0 only if Pushover answered 2xx. 2 rings until acknowledged.
tell() {
  local c
  printf '%s' "$1" > "$TMP/title"
  printf '%s' "$2" > "$TMP/message"
  {
    printf 'url = "%s"\n' "$PERSON_URL"
    printf 'data-urlencode = "user@%s"\n' "$TMP/duty-person-to"
    printf 'data-urlencode = "token@%s"\n' "$TMP/duty-person-sender"
    printf 'data-urlencode = "title@%s"\n' "$TMP/title"
    printf 'data-urlencode = "message@%s"\n' "$TMP/message"
    printf 'data-urlencode = "priority=%s"\n' "$3"
    if [ "$3" = 2 ]; then printf 'data-urlencode = "retry=60"\ndata-urlencode = "expire=3600"\n'; fi
  } > "$TMP/person.cfg"
  c=$(curl -s -m 20 -o /dev/null -w '%{http_code}' -K "$TMP/person.cfg" 2>/dev/null) || true
  rm -f "$TMP/person.cfg"
  case "$c" in
    2??) return 0 ;;
    *) log "the duty person's way answered ${c:-none}"; return 1 ;;
  esac
}

# 1. ask the status page (IPv4: the page is published on IPv4 only)
code=$(curl -4 -s -m 10 -o "$TMP/body" -w '%{http_code}' "$BASE/cgi-bin/status" 2>/dev/null) || true
[ -n "$code" ] || code=000
body=$(head -c 200 "$TMP/body" 2>/dev/null | tr -c 'A-Za-z0-9=_.: -' ' ' | tr -s ' ') || true

# 2. say we ran (observability probes this back); a failure here shows up as an old heartbeat there
curl -4 -s -m 10 -o /dev/null -X POST "$BASE/cgi-bin/beat" 2>/dev/null || true

# 3. count, and post once on the way down and once on the way up
host=$(hostname)
if [ "$code" = 200 ]; then
  result=OK
  fails=0
  if [ "$alerted" = 1 ]; then
    if post resolved "[RESOLVED] Alert system answering again" \
      "Grafana and Prometheus on observability.generation.one are answering again (status: ${body}). Posted once by the watcher on ${host}."; then
      alerted=0
      log "recovered: resolve posted"
    else
      log "recovered, but the resolve could not be posted: will retry next run"
    fi
  fi
  if [ "$told" = 1 ]; then
    if ! person_set; then
      told=0
    elif tell "Local: the alert server is back" "observability.generation.one is answering again." -1; then
      told=0
      log "recovered: duty person told"
    else
      log "recovered, but the duty person could not be told: will retry next run"
    fi
  fi
  # a short blip that never alerted must not backdate a later outage
  if [ "$alerted" = 0 ] && [ "$told" = 0 ]; then since=; fi
else
  result=FAIL
  [ "$fails" -lt 1000 ] && fails=$((fails + 1))
  [ -n "$since" ] || since=$(now)
  if [ "$fails" -ge "$NEED" ] && [ "$alerted" = 0 ]; then
    if post firing "[FIRING] Alert system not answering (watcher on ${host})" \
      "Grafana or Prometheus on observability.generation.one has stopped working, so no other live alert can be sent. The check from ${host} failed ${fails} times in a row (about $((fails * EVERY_MIN)) minutes, since ${since}). Last answer: HTTP ${code} ${body}. HTTP 000 means no answer at all: look at the box first. Local Ops fixes it. Posted once; a resolve follows when it is back."; then
      alerted=1
      log "alert posted after ${fails} failures"
    else
      log "alert could not be posted: will retry next run"
    fi
  fi
  # Not told yet, or AGAIN runs (2 hours) since the outage reached NEED: ringing stops by itself after an hour. The same
  # sum tells them of a new outage when the "it is back" message of the last one never got through.
  if [ "$fails" -ge "$NEED" ] && { [ "$told" = 0 ] || [ $(((fails - NEED) % AGAIN)) = 0 ]; } && person_set; then
    if tell "Local: ACT NOW, the alert server is down" \
      "No alert about Local's live services can reach you until observability.generation.one is back. It has not answered for about $((fails * EVERY_MIN)) minutes (HTTP ${code}; 000 means no answer at all)." 2; then
      told=1
      log "duty person told after ${fails} failures"
    else
      log "duty person could not be told: will retry next run"
    fi
  fi
fi

printf '%s\n' "$fails" > "$STATE/fails"
printf '%s\n' "$alerted" > "$STATE/alerted"
printf '%s\n' "$since" > "$STATE/since"
printf '%s\n' "$told" > "$STATE/person"
printf '%s %s status=%s fails=%s alerted=%s person=%s body=%s\n' "$(now)" "$result" "$code" "$fails" "$alerted" "$told" "$body" > "$STATE/last-check"
cat "$STATE/last-check"
exit 0
