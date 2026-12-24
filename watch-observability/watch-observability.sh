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
# A PERSON AS SECOND RECEIVER (T-1224; Mai, 24 Dec 2026): when the files duty-person-to and duty-person-sender are not
# empty, the duty person is rung, by Pushover, straight from this server, once the alert system has not answered for 15
# minutes WHILE EAT ME IS OPEN (file "opening-hours" beside this script, Europe/Malta; without it: at any hour). Down before
# opening and still down at opening: rung then. Nothing else is sent to them. The webhook above ends on the Arc host, so this
# does not depend on it.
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
PNEED=${WATCH_PERSON_FAILS_NEEDED:-4}
AGAIN=${WATCH_PERSON_AGAIN_RUNS:-24}
HOURS=${WATCH_HOURS_FILE:-/usr/local/lib/watch-observability/opening-hours}
ZONES=${ZONEINFO:-/usr/share/zoneinfo}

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
rung=$(num "$(cat "$STATE/person" 2>/dev/null || true)")   # the failure count when last rung; 0 = not rung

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

# open_now: true while Eat Me is open in Malta, and ALSO whenever the hours are missing or unreadable: never silently unrung.
open_now() {
  local day hour min now_min d a b
  if [ ! -s "$HOURS" ] || [ ! -r "$HOURS" ]; then log "opening hours NOT SET: rung at any hour"; return 0; fi
  if ! grep -qE '^(mon|tue|wed|thu|fri|sat|sun) [0-9]+ [0-9]+$' "$HOURS"; then log "opening hours unreadable: rung at any hour"; return 0; fi
  if [ ! -f "$ZONES/Europe/Malta" ]; then log "no Europe/Malta time zone here: rung at any hour"; return 0; fi
  read -r day hour min <<< "${WATCH_NOW:-$(TZ=Europe/Malta LC_ALL=C date '+%a %H %M')}"
  day=${day,,}
  now_min=$((10#$hour * 60 + 10#$min))
  while read -r d a b; do
    if [ "$d" = "$day" ] && [ "$now_min" -ge "$a" ] && [ "$now_min" -lt "$b" ]; then return 0; fi
  done < <(grep -E '^(mon|tue|wed|thu|fri|sat|sun) [0-9]+ [0-9]+$' "$HOURS")
  return 1
}

# next_line: what to do next, naming a role. A phone number or an email address is never sent: the line goes to an outside company.
next_line() {
  local n=""
  [ -r "$CREDDIR/duty-person-next" ] && n=$(tr '\n\t' '  ' < "$CREDDIR/duty-person-next" | tr -d '\r' | sed 's/^ *//; s/ *$//' | cut -c1-160)
  if [ -z "$n" ]; then
    n="(no next step was written at set-up: tell Local)"
  elif printf '%s' "$n" | grep -qE '[0-9]([[:space:].()/-]*[0-9]){5,}|@'; then
    echo "next step REFUSED, it holds a phone number or an email address: name a role only" >&2
    n="(the next step was refused at set-up: it held a number or an address. Tell Local)"
  fi
  echo "$n"
}

# tell TITLE MESSAGE: rings the duty person until they acknowledge. Returns 0 only if Pushover answered 2xx.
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
    printf 'data-urlencode = "priority=2"\ndata-urlencode = "retry=60"\ndata-urlencode = "expire=3600"\n'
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
  rung=0
  # a short blip that never alerted must not backdate a later outage
  if [ "$alerted" = 0 ]; then since=; fi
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
  # Not rung yet in this stretch of opening hours, or AGAIN runs (2 hours) since: ringing stops by itself within the hour.
  if [ "$fails" -ge "$PNEED" ] && person_set; then
    if ! open_now; then
      rung=0
    elif [ "$rung" = 0 ] || [ $((fails - rung)) -ge "$AGAIN" ]; then
      if tell "Local ACT NOW: the alert server is down" \
        "Nobody is told if ordering or delivery stops: observability.generation.one has not answered for about $(((fails - 1) * EVERY_MIN)) minutes (HTTP ${code}; 000 means no answer at all). Try an order in the app.
Next: $(next_line)"; then
        rung=$fails
        log "duty person rung after ${fails} failures"
      else
        log "duty person could not be rung: will retry next run"
      fi
    fi
  fi
fi

printf '%s\n' "$fails" > "$STATE/fails"
printf '%s\n' "$alerted" > "$STATE/alerted"
printf '%s\n' "$since" > "$STATE/since"
printf '%s\n' "$rung" > "$STATE/person"
printf '%s %s status=%s fails=%s alerted=%s person=%s body=%s\n' "$(now)" "$result" "$code" "$fails" "$alerted" "$rung" "$body" > "$STATE/last-check"
cat "$STATE/last-check"
exit 0
