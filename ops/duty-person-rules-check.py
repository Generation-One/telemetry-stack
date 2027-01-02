#!/usr/bin/env python3
"""Can every rule that rings the duty person still run, and can alerts still get through? (T-1224).
READ ONLY: it asks Loki and Prometheus from inside the Grafana container, reads Grafana's log, and checks
the live co-op's public discovery record. It calls no Grafana API, so it creates no user, and prints no
secret, key, token, webhook URL, or person's address.

  sudo python3 ops/duty-person-rules-check.py            # each morning; exit 0 green, 1 red

Why not the rule's health in Grafana: a person rule keeps its last state when its query fails (so that an error never rings),
and Grafana then still shows it as healthy. So the queries are run here, together with four silent-failure checks:
1. Failed delivery of a message to the phone (Pushover / duty-person receiver) or to the chat (webhook) in Grafana's log.
2. Recent prod log lines in Loki from each service a person alert reads, with Eat Me's Hub checked by its own tenant:
   - global-noc (26h): BooksCheckTask runs daily after 02:00 UTC (G1.Noc.Global v3.0.0-dev.14 BooksCheckTask.cs:24-40, BooksCheckService.cs:107).
   - merchant-coop (2h): OrderStatisticsCalculationService runs every 1h (G1.Merchant.Coop v3.0.0-dev.25 OrderStatisticsServiceExtensions.cs:54; G1.Hub.Libraries OrderStatisticsCalculationTaskBase.cs:24-50); MerchantSyncTask also runs every 12h.
   - merchant / eatme (2h): DspCoopFleetSyncTask runs every 1h (G1.Merchant.Hub v3.0.0-dev.21 DspCoopFleetSyncTask.cs:22,28; tenant eatme from local-platform move/MOVE.md:94,4276).
   - dsp / localcoop (2h): DspCoopCustomerSyncTask runs every 30m and QuoteCleanupTask every 1h (G1.Dsp v3.0.0-dev.22/23 DspCoopCustomerSyncTask.cs:14-19, QuoteCleanupTask.cs:32,47; tenant localcoop from local-platform move/MOVE.md:99).
3. One look at the live co-op's public GET /api/discovery as the app gets it (from inside Grafana, so broken outbound DNS/HTTPS fails too): signedRecord must be present, signed, and unexpired.
4. The watcher on osrm-mt-1: checks a supplied journal file (--watcher-log / WATCHER_LOG_FILE), or prints plainly
   "not checked here" with the one command Ops runs on osrm-mt-1 instead.

Red: any check above fails, or a question cannot be asked (never "ok").
"""
import argparse
import datetime
import json
import math
import os
import re
import subprocess
import sys

G = os.environ.get('GRAFANA_CONTAINER', 'grafana')
RULES = os.environ.get('RULES_PATH', '/etc/grafana/provisioning/alerting/local-person-alerts.yaml')
URLS = {'prometheus': 'http://prometheus:9090/api/v1/query', 'P8E80F9AEF21F6940': 'http://loki:3100/loki/api/v1/query'}
LOKI_UID = 'P8E80F9AEF21F6940'
EMPTY_IS_FINE = ('local-person-blind',)   # the one Prometheus query that answers nothing while all is well
WANTED = 10

COOP_DISCOVERY_URL = os.environ.get('COOP_DISCOVERY_URL', 'https://merchant-mt.generation.one/api/discovery')
EATME_TENANT = os.environ.get('EATME_TENANT', 'eatme')
DSP_TENANT = os.environ.get('DSP_TENANT', 'localcoop')
WATCHER_LOG_FILE = os.environ.get('WATCHER_LOG_FILE', '')

WATCHER_CMD = (
    'sudo journalctl -t watch-observability --since "24 hours ago" --no-pager '
    '| grep -E "webhook (answered|file)|could not be (posted|rung)|way answered|next step REFUSED" || true'
)

# (label, service_name, tenant_env_or_value_key, window, regular_line_note)
SERVICE_LOG_SPECS = (
    ('logs global-noc (26h)', 'global-noc', None, '26h'),
    ('logs merchant-coop (2h)', 'merchant-coop', None, '2h'),
    ('logs merchant/eatme (2h)', 'merchant', 'eatme', '2h'),
    ('logs dsp/localcoop (2h)', 'dsp', 'dsp', '2h'),
)

_TENANT_RE = re.compile(r'^[A-Za-z0-9._-]+$')
_URL_RE = re.compile(r'(?:https?|wss?)://\S+', re.IGNORECASE)
_EMAIL_RE = re.compile(r'\b[^\s@"\'<>]+@[^\s@"\'<>]+\b')
_KV_SECRET_RE = re.compile(
    r'(?i)(["\']?)\b(token|user|userkey|user_key|apikey|api_key|apitoken|api_token|'
    r'secret|password|passwd|pwd|authorization|auth|credential|private_key|signerkey|signer_key)\1'
    r'\s*[:=]\s*'
    r'(?:(["\'])(?:\\.|(?!\3).)*\3|(?:(?:bearer|basic)\s+)?[^\s,;"\'}\]]+)'
)
_AUTH_SCHEME_RE = re.compile(r'(?i)\b(bearer|basic)\s+[^\s,;"\'}\]]+')
_PUBKEY_RE = re.compile(r'(?i)\b(?:ed25519|ml-dsa-65):[^\s,;"\'}\]]+')
_LONG_DIGITS_RE = re.compile(r'(?<!\d)\d(?:[\s.()/-]*\d){5,}(?!\d)')


def redact_text(text):
    """Strip URLs, emails, JSON/kv secrets, Bearer/Basic tokens, key strings, and phone-like digit runs."""
    s = (text or '').replace('\r', ' ').replace('\n', ' ').strip()
    s = _URL_RE.sub('[url redacted]', s)
    s = _EMAIL_RE.sub('[address redacted]', s)
    s = _KV_SECRET_RE.sub(lambda m: m.group(2) + '=[redacted]', s)
    s = _AUTH_SCHEME_RE.sub(lambda m: m.group(1) + ' [redacted]', s)
    s = _PUBKEY_RE.sub('[key redacted]', s)
    s = _LONG_DIGITS_RE.sub('[number redacted]', s)
    return s[:200]


def parse_finite_number(value):
    """Parse a finite float from an API value; reject bool, None, NaN, Inf, and non-numbers."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        num = float(value)
    except (ValueError, TypeError):
        return None
    return num if math.isfinite(num) else None


def docker(*args):
    try:
        return subprocess.run(['docker'] + list(args), capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 124, '', 'no answer in 120 s')


def rules(text):
    """[(uid, datasource, query)] of the person rules, as written in the file."""
    out = []
    for block in re.split(r'(?m)^      - uid: ', text)[1:]:
        uid = block.split('\n', 1)[0].strip()
        if not uid.startswith('local-person-'):
            continue
        source = re.search(r'(?m)^            datasourceUid: (\S+)$', block)
        query = ''
        if 'expr: |-\n' in block:
            lines = []
            for line in block.split('expr: |-\n', 1)[1].split('\n'):
                if not line.startswith(' ' * 16):
                    break
                lines.append(line[16:])
            query = '\n'.join(lines)
        else:
            quoted = re.search(r"expr: '((?:[^']|'')*)'", block)
            query = quoted.group(1).replace("''", "'") if quoted else ''
        out.append((uid, source.group(1) if source else '', query))
    return out


def ask(source, query):
    """(problem or None, number of series)"""
    if source not in URLS or not query:
        return 'its query cannot be read from the file', 0
    got = docker('exec', G, 'curl', '-sS', '-m', '30', '-G', URLS[source], '--data-urlencode', 'query=' + query)
    if got.returncode == 0:
        try:
            answer = json.loads(got.stdout)
            if answer.get('status') == 'success':
                results = answer['data']['result']
                if not isinstance(results, list):
                    return 'its query returned unexpected data', 0
                for row in results:
                    if not isinstance(row, dict):
                        return 'its query returned unexpected data', 0
                    if 'value' in row:
                        val = row['value']
                        if not isinstance(val, list) or len(val) < 2 or parse_finite_number(val[1]) is None:
                            return 'its query returned a non-finite or unreadable value', 0
                    elif 'values' in row and answer['data'].get('resultType') == 'matrix':
                        vals = row['values']
                        if not isinstance(vals, list):
                            return 'its query returned unexpected data', 0
                        for pair in vals:
                            if not isinstance(pair, list) or len(pair) < 2 or parse_finite_number(pair[1]) is None:
                                return 'its query returned a non-finite or unreadable value', 0
                return None, len(results)
        except (ValueError, KeyError, TypeError):
            pass
    return 'its query is refused or does not finish: ' + redact_text(got.stdout or got.stderr), 0


def ask_loki_count(query):
    """Run a Loki count_over_time query. Returns (problem or None, count float)."""
    got = docker('exec', G, 'curl', '-sS', '-m', '30', '-G', URLS[LOKI_UID], '--data-urlencode', 'query=' + query)
    if got.returncode != 0:
        return 'Loki query could not be run (exit %d)' % got.returncode, 0.0
    try:
        answer = json.loads(got.stdout)
        if answer.get('status') != 'success':
            return 'Loki refused the query', 0.0
        results = answer['data']['result']
        if not isinstance(results, list):
            return 'Loki returned unexpected data', 0.0
        total = 0.0
        for row in results:
            val = parse_finite_number(row['value'][1])
            if val is None or val < 0:
                return 'Loki returned a non-finite or invalid count', 0.0
            total += val
        if parse_finite_number(total) is None:
            return 'Loki returned a non-finite count', 0.0
        return None, total
    except (ValueError, KeyError, TypeError, IndexError):
        return 'Loki answer could not be read', 0.0


def not_loaded():
    """A message when the file is newer than the running Grafana, or nothing can be told."""
    started_p = docker('inspect', G, '--format', '{{.State.StartedAt}}|{{.State.Running}}')
    changed_p = docker('exec', G, 'stat', '-c', '%Y', RULES)
    if started_p.returncode != 0 or changed_p.returncode != 0:
        return 'cannot tell whether Grafana loaded the rules file'
    started = started_p.stdout.strip()
    changed = changed_p.stdout.strip()
    try:
        at, running = started.split('|')
        started_dt = parse_iso_utc(at)
        changed_ts = int(changed)
        if started_dt is None or started_dt.year < 2000 or changed_ts <= 0:
            return 'cannot tell whether Grafana loaded the rules file'
        if running != 'true':
            return 'Grafana is not running'
        if changed_ts > started_dt.timestamp() + 1:
            return 'the rules file changed after Grafana started, so it is not loaded'
    except ValueError:
        return 'cannot tell whether Grafana loaded the rules file'
    return None


def delivery_errors(log_text):
    """Count failed alert deliveries in Grafana's log by channel: {'phone': n, 'chat': n, 'unknown': n}.

    Never returns raw log lines so webhook URLs, keys, tokens, or addresses can never be printed.
    """
    counts = {'phone': 0, 'chat': 0, 'unknown': 0}
    for line in log_text.splitlines():
        low = line.lower()
        if 'duty person: not reached' in low or 'duty person: next step refused' in low:
            counts['phone'] += 1
            continue
        if 'level=error' not in low:
            continue
        is_dispatcher_fail = (
            'notify for alerts failed' in low
            or 'error on notify' in low
            or 'failed to send alert notifications' in low
            or 'failed to send alert notification' in low
            or 'failed to send notifications' in low
            or 'failed to send notification' in low
            or 'failed to send alert' in low
        )
        is_pushover_err = (
            'notifier.pushover' in low
            or 'failed to send pushover' in low
            or ('pushover' in low and 'failed to send' in low)
        )
        is_webhook_err = (
            'notifier.webhook' in low
            or 'failed to send webhook' in low
        )
        if not (is_dispatcher_fail or is_pushover_err or is_webhook_err):
            continue
        matched_channel = False
        is_phone = (
            is_pushover_err
            or 'pushover' in low
            or 'local-duty-person-ring' in low
        )
        is_chat = (
            'local-platform-lead' in low
            or ((is_webhook_err or '/webhook[' in low or 'integration=webhook' in low) and 'local-duty-person-ring' not in low)
        )
        if is_phone:
            counts['phone'] += 1
            matched_channel = True
        if is_chat:
            counts['chat'] += 1
            matched_channel = True
        if not matched_channel:
            is_email_only = any(tok in low for tok in ('/email[', 'integration=email', 'notifier.email', 'smtp', 'fleet-held-orders-test', 'fleet-courier-test'))
            if not is_email_only:
                counts['unknown'] += 1
    return counts


def service_log_query(service_name, tenant, window):
    """Build the LogQL count_over_time query for a live service stream."""
    if tenant is not None:
        if not _TENANT_RE.match(tenant):
            return None
        return 'sum(count_over_time({service_name="%s"} | deployment_environment_name="prod" | service_tenant_name="%s" [%s]))' % (
            service_name, tenant, window
        )
    return 'sum(count_over_time({service_name="%s"} | deployment_environment_name="prod" [%s]))' % (
        service_name, window
    )


def check_service_logs(eatme_tenant=None, dsp_tenant=None):
    """Check that each service a person alert reads has sent prod log lines within its expected window.

    Returns [(label, problem_or_None)].
    """
    eatme = EATME_TENANT if eatme_tenant is None else eatme_tenant
    dsp = DSP_TENANT if dsp_tenant is None else dsp_tenant
    out = []
    for label, service_name, tenant_kind, window in SERVICE_LOG_SPECS:
        tenant = eatme if tenant_kind == 'eatme' else (dsp if tenant_kind == 'dsp' else None)
        display_label = 'logs %s/%s (%s)' % (service_name, tenant, window) if tenant is not None else label
        q = service_log_query(service_name, tenant, window)
        if q is None:
            out.append((label, 'invalid tenant name'))
            continue
        problem, total = ask_loki_count(q)
        if problem:
            out.append((display_label, problem))
        elif not (total > 0):
            out.append((display_label, 'no prod log lines in the last %s' % window))
        else:
            out.append((display_label, None))
    return out


def normalize_iso_utc(value):
    """Normalize an ISO-8601 timestamp with timezone so Python 3.7+ fromisoformat parses any fractional-second length."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text[-1:] in ('Z', 'z'):
        text = text[:-1] + '+00:00'
    # Python <3.11 fromisoformat only accepts 0, 3, or 6 fractional digits; pad or truncate any length to 6.
    text = re.sub(r'\.(\d+)', lambda m: '.' + (m.group(1) + '000000')[:6], text, count=1)
    return text


def parse_iso_utc(value):
    """Parse an ISO-8601 UTC timestamp string into an aware datetime, or return None."""
    text = normalize_iso_utc(value)
    if text is None:
        return None
    try:
        dt = datetime.datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.astimezone(datetime.timezone.utc)


def check_discovery_payload(raw_json, now=None):
    """Validate a GET /api/discovery JSON payload for a present, signed, unexpired signedRecord.

    Returns problem string or None. Never echoes keys, signatures, or response bodies.
    """
    try:
        doc = json.loads(raw_json)
    except (ValueError, TypeError):
        return 'co-op discovery answer is not valid JSON'
    if not isinstance(doc, dict):
        return 'co-op discovery answer is not a JSON object'
    rec = doc.get('signedRecord')
    if not isinstance(rec, dict):
        return 'signedRecord is missing from co-op /api/discovery'
    signer_key = rec.get('signerKey')
    if not isinstance(signer_key, str) or not signer_key.strip():
        return 'signedRecord has no signerKey'
    sig = rec.get('signature')
    entries = sig.get('entries') if isinstance(sig, dict) else None
    if not isinstance(entries, list) or not entries:
        return 'signedRecord has no signature entries'
    for entry in entries:
        if not isinstance(entry, dict):
            return 'signedRecord has a malformed signature entry'
        if not isinstance(entry.get('algorithm'), str) or not entry['algorithm'].strip():
            return 'signedRecord has a signature entry without algorithm'
        if not isinstance(entry.get('bytes'), str) or not entry['bytes'].strip():
            return 'signedRecord has a signature entry without signature bytes'
    expires = parse_iso_utc(rec.get('expiresAt'))
    if expires is None:
        return 'signedRecord has a missing or unreadable expiresAt'
    ref_now = now if now is not None else datetime.datetime.now(datetime.timezone.utc)
    if expires <= ref_now:
        return 'signedRecord is expired (expiresAt %s)' % expires.strftime('%Y-%m-%dT%H:%M:%SZ')
    return None


def check_coop_signed_record(url=None, now=None):
    """Fetch GET /api/discovery from inside Grafana and check signedRecord. Returns problem or None."""
    target = COOP_DISCOVERY_URL if url is None else url
    if not target or not (target.startswith('https://') or target.startswith('http://')):
        return 'co-op discovery URL is missing or invalid'
    got = docker('exec', G, 'curl', '-sS', '-m', '15', '-f', target)
    if got.returncode != 0:
        return 'could not reach live co-op /api/discovery from Grafana container (exit %d)' % got.returncode
    return check_discovery_payload(got.stdout, now=now)


def watcher_delivery_errors(log_text):
    """Count failed watcher messages in osrm-mt-1's watch-observability journal text by channel."""
    counts = {'phone': 0, 'chat': 0}
    for line in log_text.splitlines():
        low = line.lower()
        if (
            'way answered' in low
            or 'could not be rung' in low
            or 'next step refused' in low
        ):
            counts['phone'] += 1
        if (
            'webhook answered' in low
            or 'webhook file' in low
            or 'could not be posted' in low
        ):
            counts['chat'] += 1
    return counts


def check_watcher(watcher_log_path=None):
    """Check osrm-mt-1 watcher failed messages if a log file is provided; else report not checked here.

    Returns (status_line_detail, list_of_red_messages).
    """
    path = WATCHER_LOG_FILE if watcher_log_path is None else watcher_log_path
    if not path:
        return 'not checked here; run on osrm-mt-1: ' + WATCHER_CMD, []
    try:
        with open(path, 'r', encoding='utf-8', errors='replace') as fh:
            text = fh.read()
    except OSError:
        msg = 'watcher log could not be read'
        return 'ERROR: ' + msg, ['watcher (osrm-mt-1): ' + msg]
    counts = watcher_delivery_errors(text)
    problems = []
    if counts['phone']:
        problems.append('%d failed phone message(s) in watcher log' % counts['phone'])
    if counts['chat']:
        problems.append('%d failed chat message(s) in watcher log' % counts['chat'])
    if problems:
        joined = '; '.join(problems)
        return 'ERROR: ' + joined, ['watcher (osrm-mt-1): ' + joined]
    return 'ok', []


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--log-hours', type=int, default=24, help="how far back to read Grafana's log; 0 skips log checks")
    ap.add_argument('--discovery-url', default=None, help='override live co-op GET /api/discovery URL')
    ap.add_argument('--eatme-tenant', default=None, help='override Eat Me service_tenant_name (default: eatme)')
    ap.add_argument('--dsp-tenant', default=None, help='override live DSP service_tenant_name (default: localcoop)')
    ap.add_argument('--watcher-log', default=None, help='optional path to osrm-mt-1 watch-observability 24h journal output')
    a = ap.parse_args(argv)
    if a.log_hours < 0:
        print('RED: --log-hours must be 0 or greater')
        sys.exit(1)

    got = docker('exec', G, 'cat', RULES)
    found = rules(got.stdout if got.returncode == 0 else '')
    red = []
    if len(found) < WANTED:
        red.append('%d person rules found, %d wanted (%s)' % (len(found), WANTED, redact_text(got.stderr) or redact_text(RULES)))
    if found:
        stale = not_loaded()
        if stale:
            red.append(stale)

    errors = {}
    log_text = None
    log_failed = False
    if a.log_hours:
        log = docker('logs', '--since', '%dh' % a.log_hours, G)
        if log.returncode != 0:
            log_failed = True
            red.append("Grafana's log cannot be read")
        else:
            log_text = log.stdout + log.stderr
            for line in log_text.splitlines():
                if 'level=error' in line:
                    for uid, _source, _query in found:
                        if 'rule_uid=%s ' % uid in line + ' ':
                            errors[uid] = errors.get(uid, 0) + 1

    for uid, source, query in found:
        problem, series = ask(source, query)
        if not problem and source == 'prometheus' and not series and uid not in EMPTY_IS_FINE:
            problem = 'it sees nothing at all, so it never rings'
        if not problem and uid in errors:
            problem = 'Grafana logged %d errors running it in the last %d hours' % (errors[uid], a.log_hours)
        print('%-32s %s' % (uid, 'ERROR: ' + problem if problem else 'ok'))
        if problem:
            red.append(uid + ': ' + problem)

    # 1. Failed delivery to phone or chat in Grafana's log.
    if a.log_hours == 0:
        print('%-32s %s' % ('delivery phone', 'skipped (--log-hours 0)'))
        print('%-32s %s' % ('delivery chat', 'skipped (--log-hours 0)'))
    elif log_failed:
        print('%-32s %s' % ('delivery phone', "ERROR: Grafana's log cannot be read"))
        print('%-32s %s' % ('delivery chat', "ERROR: Grafana's log cannot be read"))
    else:
        dcounts = delivery_errors(log_text or '')
        for ch in ('phone', 'chat'):
            if dcounts[ch]:
                msg = '%d failed delivery error(s) to the %s in the last %d hours' % (dcounts[ch], ch, a.log_hours)
                print('%-32s ERROR: %s' % ('delivery ' + ch, msg))
                red.append('delivery ' + ch + ': ' + msg)
            else:
                print('%-32s ok' % ('delivery ' + ch))
        if dcounts['unknown']:
            msg = '%d unclassified alert delivery error(s) in the last %d hours' % (dcounts['unknown'], a.log_hours)
            print('%-32s ERROR: %s' % ('delivery other', msg))
            red.append('delivery other: ' + msg)

    # 2. Recent prod log lines for each service a person alert reads (Eat Me by its own tenant).
    for label, problem in check_service_logs(eatme_tenant=a.eatme_tenant, dsp_tenant=a.dsp_tenant):
        print('%-32s %s' % (label, 'ERROR: ' + problem if problem else 'ok'))
        if problem:
            red.append(label + ': ' + problem)

    # 3. Live co-op public discovery signedRecord (checked from inside Grafana).
    coop_problem = check_coop_signed_record(url=a.discovery_url)
    print('%-32s %s' % ('coop signedRecord', 'ERROR: ' + coop_problem if coop_problem else 'ok'))
    if coop_problem:
        red.append('coop signedRecord: ' + coop_problem)

    # 4. Watcher on osrm-mt-1.
    watcher_detail, watcher_red = check_watcher(watcher_log_path=a.watcher_log)
    print('%-32s %s' % ('watcher (osrm-mt-1)', watcher_detail))
    red.extend(watcher_red)

    print('%d person rules checked' % len(found))
    for line in red:
        print('RED: ' + line)
    if not red:
        print('PASS')
    sys.exit(1 if red else 0)


if __name__ == '__main__':
    main()
