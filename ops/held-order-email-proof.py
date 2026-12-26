#!/usr/bin/env python3
"""Proof of the held-order email (T-1223) without mailing or paging anyone. Needs Docker with the compose plugin and openssl.

For each variant it starts a THROWAWAY Grafana (image, environment and start command as docker-compose.yml gives them), a
mail catcher that requires STARTTLS and the exact login and key, and a receiver in place of our alert chat, all next to a
throwaway Loki on a Docker network with NO ROUTE OUT. It pushes made-up log lines and prints who got what.

  shipped, unconfigured, no-key, no-address, broken-query, lost-loki, way-back, digest   must be GREEN
  off-*   one protection removed (of the rules, the routing, or this proof's own wait); must be RED, for the stated reason

NOTHING IS PUSHED UNTIL GRAFANA USES THE ROUTING FROM THE FILES (wait_routing): for up to a minute after its health
check answers it still runs its built-in routing, which mails everything to grafana-default-email. EVERY VARIANT THAT
PUSHES SHOWS IT: Grafana's own log must say it applied that routing before the first line was pushed, and both times are
printed. Where that is not shown the variant is RED (off-routing-wait pushes without the wait and must be). A mail to
anyone but the fleet's person or the tester, at or after that time, is a failure of its own. Each variant's Grafana log,
mails and chat messages are written to the --save folder before its containers go, green or red.

lost-loki: a held order is mailed, leaves the window, and only then Loki is stopped: the fleet must not hear of it again.
way-back: Grafana is started with these files, then again on the SAME data as README "Way back" says (the alerting files
from before this change, taken from git, plus ops/held-order-way-back.yaml): the rule and contact points must be gone.
It pushes nothing and has no Loki, so its rules fail at once: its mails are kept but not judged.

usage: held-order-email-proof.py [--only v1,v2] [--batch N] [--data-from DIR] [--keep] [--save DIR]
  --data-from  start each Grafana from a copy of this Grafana data folder (a copy of the real database: run as root, on
               the server that has it). Without it the database is empty. Only for a database that does not yet hold these
               files' routing: on one that does, nothing new is applied, and every variant that pushes is RED.
Exit 0 only when every variant was run and behaved as wanted. A variant that was not run is listed as NOT RUN.
"""
import argparse, calendar, html, http.client, json, os, re, shutil, signal, socket, subprocess, sys, tempfile, time, urllib.error, urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TAG = 't1223-proof'
LOKI_IMAGE = os.environ.get('LOKI_IMAGE', 'grafana/loki:latest')
MAIL_IMAGE = os.environ.get('MAIL_IMAGE', 'axllent/mailpit:v1.35.1')
HTTPD_IMAGE = os.environ.get('HTTPD_IMAGE', 'prom/prometheus')
PY_IMAGE = os.environ.get('PY_IMAGE', 'python:3.12-slim')
# Plainly fake values.
LOGIN, KEY = 'proof-login@example.invalid', 'PLAINLY-FAKE-SMTP-KEY'
LIVE_TO, TEST_TO = 'fleet-person@example.invalid', 'tester@example.invalid'
HOST = 'mail.example.invalid:587'
RULES = 'grafana/provisioning/alerting/'
HELD, POLICY, CRIT = RULES + 'local-held-order-alerts.yaml', RULES + 'local-live-alerts.yaml', RULES + 'local-critical-log-alerts.yaml'
HELD_TITLE = 'Local held order waiting for a decision'
PATCHED = (HELD, POLICY, CRIT)   # the alerting files a switch-off may change (courier-alert-email-proof.py adds its own)
WAYBACK = 'ops/held-order-way-back.yaml'
# T-1224: the 7708 lines below now also send the courier list. That is another rule's email, judged by
# courier-alert-email-proof.py, so it is left out of what is counted here.
COURIER_SUBJECT = 'without a courier'

# ---------------------------------------------------------------- the made-up lines
T7709 = ('DSP_RECEIPT_ISSUANCE_FAILED (7709): Order {id}: DSP delivery receipt issuance failed or is held and needs manual review; '
         'automatic retries continue hourly until the receipt is issued (attempts {a}, code {c}, failingFields {f}).')
T7708 = ('DSP_ORDER_REOFFER_CAP_REACHED (7708): Order {id}: DSP automatic re-offer stopped at cap; order remains open in Initializing '
         'for manual re-dispatch or cancellation until an operator acts (SYNTHETIC, attempts 3/3, created 2026-01-01T00:00:00Z).')
T7306 = 'PAYOUT_HELD (7306): Payout {id} was held after a final gateway refusal (SYNTHETIC).'
FIELD = 'order.waypoints.schedule.utcEndedActual'   # if a server ever prints it; dev1 printed [redacted] on 23 Dec
SCOPE = {'7709': 'G1.Dsp.Domains.Documents.LoggingDspReceiptAlerts', '7708': 'G1.Dsp.Domains.Offers.Contracts.LoggingDispatchAlerts',
         '7306': 'G1.Hub.Payments.Tasks.PayoutExecutionService'}
LINK = {'localcoop': 'https://fleet.the-local.one/ops', 'dev1a': 'https://dev1a.generation.one/dsp/ops',
        'red-fleet': 'https://red-fleet.the-local.one/ops'}

def held(a=0, c='DELIVERY_NOT_READY', f='[redacted]'):
    return ('7709', lambda i: T7709.format(id=i, a=a, c=c, f=f))

# name: (env, tenant, age in minutes, (code, text), who gets the fleet email, does our chat hear of it)
CASES = {
    'live-held':         ('prod', 'localcoop', 0,   held(),                  'live', True),
    'test-held':         ('dev',  'dev1a',     0,   held(f=FIELD),           'test', True),
    'test-held-red':     ('dev',  'red-fleet', 0,   held(),                  'test', True),   # as dev1 printed it
    'live-held-60min':   ('prod', 'localcoop', 60,  held(),                  'live', True),
    'live-held-100min':  ('prod', 'localcoop', 100, held(),                  None,   False),
    'split-missing':     ('prod', 'localcoop', 0,   held(c='DELIVERY_SPLIT_MISSING'), None, True),
    'receipt-10-tries':  ('prod', 'localcoop', 0,   held(a=10),              None,   True),
    'receipt-5-tries':   ('prod', 'localcoop', 0,   held(a=5, c='RECEIPT_ISSUANCE_EXCEPTION'), None, True),
    'other-live-fleet':  ('prod', 'chinatown', 0,   held(),                  None,   True),
    'reoffer':           ('prod', 'localcoop', 0,   ('7708', lambda i: T7708.format(id=i)), None, True),
    'reoffer-8min':      ('prod', 'localcoop', 8,   ('7708', lambda i: T7708.format(id=i)), None, True),
    'reoffer-20min':     ('prod', 'localcoop', 20,  ('7708', lambda i: T7708.format(id=i)), None, False),
    'payout':            ('prod', None,        0,   ('7306', lambda i: T7306.format(id=i)), None, True),
    'payout-8min':       ('prod', None,        8,   ('7306', lambda i: T7306.format(id=i)), None, False),
}
IDS = {name: '00000000-0000-4000-8000-%012d' % (122300 + n) for n, name in enumerate(CASES)}
TWICE = {'live-held'}   # pushed twice: still one email
# Ten orders held at once, then an eleventh: the bound on the number of emails (variants "digest", "off-digest", "off-slot").
MANY = {'many-%02d' % n: ('prod', 'localcoop', 0, held(), 'live', True) for n in range(1, 12)}
MANY_IDS = {name: '00000000-0000-4000-8000-%012d' % (122400 + n) for n, name in enumerate(MANY)}
LIVE_ROUTE = "      - receiver: fleet-held-orders-live\n        object_matchers:\n          - ['team', '=', 'fleet']\n        group_by: ['alertname']\n"
LIVE_SLOT = '        group_interval: 1h\n        repeat_interval: 4h\n'

# ---------------------------------------------------------------- the variants
def cut(text, old, new=''):
    if old not in text:
        raise SystemExit('NOT RUN: switch-off no longer matches the file: ' + old[:80])
    return text.replace(old, new)

def cut_block(text, start, end):
    if start not in text or end not in text or text.index(start) > text.index(end):
        raise SystemExit('NOT RUN: switch-off block no longer matches: ' + start[:80])
    return text[:text.index(start)] + text[text.index(end):]

def broken(files):
    files[HELD] = cut(files[HELD], 'count_over_time(', 'count_over_time_broken(')

def off_held_filter(f): f[HELD] = cut(f[HELD], '|= "(attempts 0, code DELIVERY_NOT_READY, " ')
def off_route(f): f[POLICY] = cut_block(f[POLICY], '      # 2. A held order on a test server', '      # The test box first')
def off_fleet_filter(f): f[HELD] = cut(f[HELD], '| deployment_environment_name="dev" or service_tenant_name="localcoop" ')
def off_window(f):
    f[HELD] = cut(f[HELD], '[90m]', '[5m]'); f[CRIT] = cut(cut(f[CRIT], '[90m]', '[5m]'), '[12m]', '[5m]')
def off_top_route(f):
    f[POLICY] = cut(f[POLICY], "    receiver: local-platform-lead\n    group_by: ['grafana_folder', 'alertname']",
                    "    receiver: grafana-default-email\n    group_by: ['grafana_folder', 'alertname']")
def off_error_state(f): f[HELD] = cut(f[HELD], 'execErrState: Error', 'execErrState: Alerting')
def off_way_back(f): f[WAYBACK] = cut(f[WAYBACK], 'deleteRules:', 'ignored:').split('ignored:')[0]
def off_fault_guard(f):
    broken(f); f[POLICY] = cut_block(f[POLICY], '      # 1. The held-order rule itself failing', '      # 2. A held order on a test server')
def off_digest(f): f[POLICY] = cut(f[POLICY], LIVE_ROUTE, LIVE_ROUTE.replace("['alertname']", "['alertname', 'order_id']"))
def off_slot(f): f[POLICY] = cut(f[POLICY], LIVE_SLOT, LIVE_SLOT.replace('1h', '5m'))
def off_key_guard(f):
    f['docker-compose.yml'] = cut(f['docker-compose.yml'], 'if [ -f "$$key" ] && [ -r "$$key" ] && [ -s "$$key" ]; then', 'if true; then')
def off_address_semicolon(f):
    f[HELD] = cut(cut(f[HELD], "{HELD_ORDER_EMAIL_LIVE};'", "{HELD_ORDER_EMAIL_LIVE}'"), "{HELD_ORDER_EMAIL_TEST};'", "{HELD_ORDER_EMAIL_TEST}'")

# Only a Grafana whose log shows the routing applied AFTER a line was pushed gives these words: a log that no longer
# says "applied" at all does not, so the switch-off cannot pass because the check itself stopped seeing anything.
NOT_IN_USE = 'not in use at the push: Grafana applied it at'

# name: (change, settings, mode, words a switch-off must be red with)
VARIANTS = {
    'shipped':               (None,                  'full',        'normal', None),
    'unconfigured':          (None,                  'none',        'nomail', None),
    'no-key':                (None,                  'no-key',      'nomail', None),
    'no-address':            (None,                  'no-address',  'nomail', None),
    'broken-query':          (broken,                'full',        'broken', None),
    'lost-loki':             (None,                  'full',        'lost',   None),
    'way-back':              (None,                  'full',        'back',   None),
    'digest':                (None,                  'full',        'many',   None),
    'off-digest':            (off_digest,            'full',        'many',   'ten orders made'),
    'off-slot':              (off_slot,              'full',        'many',   'before the next hourly email'),
    'off-held-filter':       (off_held_filter,       'full',        'normal', 'split-missing: fleet email'),
    'off-route':             (off_route,             'full',        'normal', 'live-held: fleet email'),
    'off-fleet-filter':      (off_fleet_filter,      'full',        'normal', 'other-live-fleet: fleet email count 1, wanted 0'),
    'off-window':            (off_window,            'full',        'normal', 'live-held-60min'),
    'off-top-route':         (off_top_route,         'full',        'normal', 'top route'),
    'off-fault-guard':       (off_fault_guard,       'full',        'broken', 'mailed about the held rule'),
    'off-key-guard':         (off_key_guard,         'no-key',      'nomail', 'did not start'),
    'off-address-semicolon': (off_address_semicolon, 'no-address',  'nomail', 'did not start'),
    'off-error-state':       (off_error_state,       'full',        'lost',   'mailed again after Loki stopped'),
    'off-way-back-file':     (off_way_back,          'full',        'back',   'still there'),
    'off-routing-wait':      (None,                  'full',        'early',  NOT_IN_USE),
}

# ---------------------------------------------------------------- docker
DOCKER = ['docker']
urllib.request.install_opener(urllib.request.build_opener(urllib.request.ProxyHandler({})))   # containers, never a proxy

def run(args, **kw):
    p = subprocess.run(args, capture_output=True, text=True, **kw)
    if p.returncode:
        raise SystemExit('NOT RUN: %s failed: %s' % (' '.join(args[:6]), p.stderr.strip()[-600:]))
    return p.stdout.strip()

def d(*args): return run(DOCKER + list(args))

def ip(name, net): return d('inspect', name, '--format', '{{(index .NetworkSettings.Networks "%s").IPAddress}}' % net)

def running(name): return d('inspect', name, '--format', '{{.State.Running}}') == 'true'

_RETRYABLE_NET = (
    TimeoutError,
    socket.timeout,
    ConnectionResetError,
    ConnectionAbortedError,
    BrokenPipeError,
    http.client.RemoteDisconnected,
    http.client.IncompleteRead,
    http.client.BadStatusLine,
)

def _retryable_read_error(exc):
    if isinstance(exc, urllib.error.HTTPError):
        return False
    if isinstance(exc, _RETRYABLE_NET):
        return True
    if isinstance(exc, urllib.error.URLError):
        return isinstance(exc.reason, _RETRYABLE_NET)
    return False

def http(url, data=None, headers=None, timeout=10, retries=None):
    req = urllib.request.Request(url, data=data, headers=headers or {})
    # Never retry anything that sends or changes: only pure GET reads with no body.
    is_read = data is None and req.get_method() == 'GET'
    attempts = (4 if retries is None else max(1, int(retries))) if is_read else 1
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read()
        except Exception as e:
            if attempt >= attempts or not _retryable_read_error(e):
                raise
            wait = min(6, 2 * attempt)
            print('http GET retry %d/%d for %s after %s: %s (waiting %ds)' % (
                attempt, attempts - 1, url, type(e).__name__, e, wait), flush=True)
            time.sleep(wait)

# Stand-in alert chat webhook receiver with a large TCP listen backlog and unique per-message filenames.
CHAT_FAKE = r'''
import http.server, itertools, os, time

SEQ = itertools.count(1)

def stamp():
    return '%.6f-%06d' % (time.time(), next(SEQ))

class Server(http.server.ThreadingHTTPServer):
    request_queue_size = 128
    allow_reuse_address = True
    daemon_threads = True

class Chat(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
        with open('/www/posts/' + stamp(), 'wb') as f:
            f.write(body)
        data = b'ok\n'
        self.send_response(200)
        self.send_header('Content-Type', 'text/plain')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

os.makedirs('/www/posts', exist_ok=True)
Server(('0.0.0.0', 8080), Chat).serve_forever()
'''

# ---------------------------------------------------------------- shared by the alert proofs that load this file
def logs(container):
    """A container's whole log, stdout and stderr in the order docker gives them."""
    return subprocess.run(DOCKER + ['logs', container], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors='replace').stdout

def when(stamp):
    """Epoch seconds of an RFC 3339 stamp, as Grafana's log and the mail catcher write it. None if it is not one."""
    m = re.match(r'(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:?\d\d)$', stamp or '')
    if not m: return None
    t = calendar.timegm(time.strptime(m.group(1), '%Y-%m-%dT%H:%M:%S')) + float(m.group(2) or 0)
    zone = m.group(3)
    if zone != 'Z':
        t -= (1 if zone[0] == '+' else -1) * (int(zone[1:3]) * 3600 + int(zone[-2:]) * 60)
    return t

def clock(t): return time.strftime('%H:%M:%S', time.gmtime(t)) + '.%03dZ' % int(t % 1 * 1000)

def routing_since(said):
    """When Grafana took the routing from the files, by its own log: its first "Applying new configuration to
    Alertmanager" after it finished reading them. None if the log does not show it."""
    at = said.rfind('finished to provision alerting')
    if at < 0: return None
    for line in said[at:].splitlines()[1:]:
        if 'Applying new configuration to Alertmanager' in line:
            stamp = re.search(r'\bt=(\S+)', line)
            return when(stamp.group(1)) if stamp else None
    return None

def wait_routing(container, seconds=300):
    """The wait between "Grafana answers" and the first pushed line. Grafana 12.3.0 answers its health check before it
    USES the routing from the files: provisioning only writes it to the database, and the running Alertmanager takes it
    at its next sync (every 60 s). The time it took it, or None after `seconds` or when Grafana stops."""
    end = time.time() + seconds
    while time.time() < end:
        since = routing_since(logs(container))
        if since:
            return since
        if not running(container):
            return None
        time.sleep(5)
    return None

def routing_shown(since, sent):
    """(the line to print, failures): was the routing from the files in use when the first line was pushed (sent)?
    since: what wait_routing gave. Not shown is a failure, never a pass."""
    if since and since < sent:
        return 'routing from the files in use since %s, first line pushed %s' % (clock(since), clock(sent)), []
    why = ('Grafana applied it at %s, the first line was pushed at %s' % (clock(since), clock(sent)) if since
           else "Grafana's log does not show that it was applied")
    return 'routing from the files NOT SHOWN in use at the push', ['the routing from the files was not in use at the push: ' + why]

def strangers(got, ours=(LIVE_TO, TEST_TO)):
    """The mails that went to anyone but the fleet's person or the tester, or to nobody we can name."""
    return [m for m in got if not m['to'] or any(a not in ours for a in m['to'])]

def stranger_faults(got, since=None):
    """One failure line for mail to a stranger. Mail sent before our routing came into use (since) was the built-in
    routing's and is not judged: a rule that fails from its first evaluation can get that far."""
    odd = [m for m in strangers(got) if not since or (when(m['at']) or since) >= since]
    if not odd: return []
    return ['mail to a stranger: %d, to %s, %s' % (len(odd), sorted({a for m in odd for a in m['to']}), [m['subject'] for m in odd][:3])]

def keep_one(out, grafana, get_mails, posts):
    """Writes one variant's Grafana log (added to), mails and chat messages into out. Never ends the run."""
    os.makedirs(out, exist_ok=True)
    def mail_file():
        got = get_mails()   # read first: a failed read must not empty what an earlier one wrote
        with open(out + '/mails.json', 'w') as f: json.dump(got, f, indent=1)
    def log_file():
        with open(out + '/grafana.log', 'a') as f: f.write(logs(grafana))
    for what, write_it in (('log', log_file), ('mails', mail_file), ('chat', lambda: shutil.copytree(posts, out + '/chat', dirs_exist_ok=True))):
        try:
            write_it()
        except (Exception, SystemExit) as e:
            print('could not keep the %s of %s: %s' % (what, out, e))

STARTED = []   # (variant, its work folder) of every variant whose containers are up
KEPT = ['']    # where keep() writes: the --save folder, or a new temporary one

def keep(net):
    if STARTED and not KEPT[0]:   # a proof that borrows these helpers, with a main() of its own
        KEPT[0] = tempfile.mkdtemp(prefix=TAG + '-kept-')
        print('logs, mails and chat messages are kept in', KEPT[0])
    for v, work in STARTED:
        keep_one(os.path.join(KEPT[0], os.path.basename(os.path.dirname(work)) + '-' + v), '%s-%s-grafana' % (TAG, v),
                 lambda: mails(v, net), work + '/www/posts')

def clean(net):
    keep(net)   # what each variant did is written out BEFORE its containers go
    del STARTED[:]
    ids = subprocess.run(DOCKER + ['ps', '-aq', '--filter', 'label=' + TAG], capture_output=True, text=True).stdout.split()
    if ids: subprocess.run(DOCKER + ['rm', '-f', '-v'] + ids, capture_output=True)
    subprocess.run(DOCKER + ['network', 'rm', net], capture_output=True)
    vols = subprocess.run(DOCKER + ['volume', 'ls', '-q', '--filter', 'label=' + TAG], capture_output=True, text=True).stdout.split()
    if vols: subprocess.run(DOCKER + ['volume', 'rm', '-f'] + vols, capture_output=True)

def write(path, text, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f: f.write(text)
    os.chmod(path, mode)

def compose_grafana(work, settings, compose_text):
    env = {'full': {'GRAFANA_SMTP_ENABLED': 'true', 'GRAFANA_SMTP_HOST': HOST, 'GRAFANA_SMTP_USER': LOGIN, 'HELD_ORDER_EMAIL_LIVE': LIVE_TO, 'HELD_ORDER_EMAIL_TEST': TEST_TO},
           'none': {}}
    env['no-key'] = env['full']
    env['no-address'] = {'GRAFANA_SMTP_ENABLED': 'true', 'GRAFANA_SMTP_HOST': HOST, 'GRAFANA_SMTP_USER': LOGIN}
    write(work + '/proof.env', ''.join('%s=%s\n' % kv for kv in env[settings].items()))
    write(work + '/docker-compose.yml', compose_text)
    # --env-file and a bare process environment: the server's own .env is never read.
    out = run(DOCKER + ['compose', '--project-directory', work, '-f', work + '/docker-compose.yml', '--env-file', work + '/proof.env',
                        'config', '--format', 'json'], env={k: os.environ[k] for k in ('PATH', 'HOME', 'DOCKER_HOST') if k in os.environ})
    s = json.loads(out)['services']['grafana']
    return s['image'], dict(s['environment']), [a.replace('$$', '$') for a in s.get('entrypoint') or []]

def start_grafana(v, work, net, settings, compose_text, data):
    image, env, entry = compose_grafana(work, settings, compose_text)
    if settings != 'none' and env.get('GF_SMTP_HOST') != HOST:
        raise SystemExit('NOT RUN: compose does not hand GRAFANA_SMTP_HOST to Grafana')
    # The only changes to what compose gives: the mail catcher instead of the real mail server (its certificate is self-made), and no
    # calls home. Login, key, STARTTLS policy, sender and addresses are the shipped ones.
    env.update({'GF_SMTP_HOST': 'mail-%s:1025' % v, 'GF_SMTP_SKIP_VERIFY': 'true', 'GF_PLUGINS_PREINSTALL_DISABLED': 'true',
                'GF_ANALYTICS_CHECK_FOR_UPDATES': 'false', 'GF_ANALYTICS_REPORTING_ENABLED': 'false'})
    args = ['run', '-d', '--name', '%s-%s-grafana' % (TAG, v), '--network', net, '--label', TAG, '--memory', '768m',
            '-v', work + '/provisioning:/etc/grafana/provisioning:ro']
    for k, val in env.items():
        args += ['-e', '%s=%s' % (k, val)]
    if data:
        args += ['-v', data + ':/var/lib/grafana']
    args += ['--entrypoint', entry[0], image] + entry[1:] if entry else [image]
    d(*args)

def start_variant(v, base, net, data_from, volume=None):
    change, settings, mode, _ = VARIANTS[v]
    work = os.path.join(base, v)
    files = {p: open(os.path.join(REPO, p)).read() for p in PATCHED + ('docker-compose.yml', WAYBACK)}
    if change: change(files)
    # "lost" proves what a failed query does after a cleared order has left its group, which takes one group interval:
    # 5 minutes here instead of the shipped hour. The hour itself is proved by "digest".
    if mode == 'lost': files[POLICY] = cut(files[POLICY], LIVE_SLOT, LIVE_SLOT.replace('1h', '5m'))
    prov = work + '/provisioning'
    shutil.copytree(os.path.join(REPO, 'grafana/provisioning'), prov, ignore=shutil.ignore_patterns('secrets'))
    for p in PATCHED:
        write(os.path.join(prov, os.path.relpath(p, 'grafana/provisioning')), files[p])
    write(prov + '/secrets/local-live-alerts-webhook-url', 'http://chat-%s:8080/cgi-bin/alert' % v)
    if settings in ('full', 'no-address'):
        write(prov + '/secrets/smtp-key', KEY + '\n')
    for root, dirs, names in os.walk(work):   # Grafana runs as user 472: readable whatever the runner's umask
        os.chmod(root, 0o755)
        for f in names:
            os.chmod(os.path.join(root, f), 0o644)
    www = work + '/www'
    write(www + '/chat.py', CHAT_FAKE)
    os.makedirs(www + '/posts'); os.chmod(www, 0o755); os.chmod(www + '/posts', 0o777)
    certs = work + '/certs'; os.makedirs(certs)
    run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '2', '-subj', '/CN=mail-' + v,
         '-keyout', certs + '/key.pem', '-out', certs + '/cert.pem'])
    os.chmod(certs, 0o755); os.chmod(certs + '/key.pem', 0o644); os.chmod(certs + '/cert.pem', 0o644)
    STARTED.append((v, work))
    common = ['--network', net, '--label', TAG]
    d('run', '-d', '--name', '%s-%s-chat' % (TAG, v), *common, '--network-alias', 'chat-' + v, '--memory', '128m',
      '-v', www + ':/www', PY_IMAGE, 'python', '-u', '/www/chat.py')
    d('run', '-d', '--name', '%s-%s-mail' % (TAG, v), *common, '--network-alias', 'mail-' + v, '--memory', '256m', '-v', certs + ':/certs:ro',
      '-e', 'MP_SMTP_TLS_CERT=/certs/cert.pem', '-e', 'MP_SMTP_TLS_KEY=/certs/key.pem', '-e', 'MP_SMTP_REQUIRE_STARTTLS=true',
      '-e', 'MP_SMTP_AUTH=%s:%s' % (LOGIN, KEY), MAIL_IMAGE)
    if data_from:
        shutil.copytree(data_from, work + '/data', symlinks=True)
        run(['chown', '-R', '472:0', work + '/data'])
        run(['chmod', '-R', 'u+rwX,go-rwx', work + '/data'])   # it holds users, tokens and stored secrets
        volume = work + '/data'
    start_grafana(v, work, net, settings, files['docker-compose.yml'], volume)
    return work, files

API = {'X-Forwarded-Email': 'proof@example.invalid'}

def wait_up(v, net, seconds=600):
    name = '%s-%s-grafana' % (TAG, v)
    end = time.time() + seconds
    while time.time() < end:
        if not running(name):
            return False
        try:
            if http('http://%s:3000/api/health' % ip(name, net), headers=API, timeout=3, retries=1)[0] == 200:
                return True
        except Exception:
            pass
        time.sleep(3)
    return False

# Every made-up line is stamped this many seconds in the past, on top of its age. Grafana counts lines only up to the
# second a rule run was SCHEDULED, though the run starts some seconds later (about 6 to 9). One request can land in
# between: fresh stamps are then left out of that run while older lines are counted, and the ones left out wait for the
# message group's 5 minute step, longer than this proof waits. Stamped back, a run sees all of the request or none.
BACK = 30

def push(loki, names, ages=None, cases=CASES, ids=IDS):
    """Oldest first, so Loki accepts the older lines; ONE request, every line at least BACK seconds old, so no rule run
    sees half of them (a late one would wait for the policy's 5 minute group interval)."""
    now = time.time_ns()
    resources = []
    attr = lambda k, val: {'key': k, 'value': {'stringValue': val}}
    for name in sorted(names, key=lambda n: -cases[n][2]):
        env, tenant, age, (code, text), _, _ = cases[name]
        seconds = ages[name] if ages else age * 60
        svc = 'merchant-coop' if code == '7306' else 'dsp'
        for copy in range(2 if name in TWICE else 1):
            ts = str(now - (BACK + seconds) * 10**9 - (2 - copy) * 10**9)
            res = [attr('service.name', svc), attr('deployment.environment.name', env), attr('service.namespace', 'external')]
            if tenant: res.append(attr('service.tenant.name', tenant))
            line = text(ids[name])
            rec = {'timeUnixNano': ts, 'observedTimeUnixNano': ts, 'severityNumber': 21, 'severityText': 'Fatal',
                   'body': {'stringValue': line}, 'attributes': [attr('scope_name', SCOPE[code]), attr('OrderId', ids[name])]}
            resources.append({'resource': {'attributes': res}, 'scopeLogs': [{'scope': {'name': SCOPE[code]}, 'logRecords': [rec]}]})
    sent = time.time()
    http('http://%s:3100/otlp/v1/logs' % loki, json.dumps({'resourceLogs': resources}).encode(), {'Content-Type': 'application/json'})
    return sent

def chat_alerts(base, v):
    out, posts = [], os.path.join(base, v, 'www', 'posts')
    for f in sorted(os.listdir(posts)):
        try:
            post = json.loads(open(os.path.join(posts, f), errors='replace').read(), strict=False)
        except ValueError:
            continue
        out += [a for a in post.get('alerts', []) if a.get('status') == 'firing']
    return out

def mails(v, net):
    url = 'http://%s:8025/api/v1/' % ip('%s-%s-mail' % (TAG, v), net)
    out = []
    for m in json.loads(http(url + 'messages?limit=200')[1])['messages'] or []:
        full = json.loads(http(url + 'message/' + m['ID'])[1])
        body = full.get('HTML') or ''
        text = full.get('Text') or ''
        if not text.strip():   # Grafana sends HTML only: strip it, for the printout
            plain = re.sub(r'(?s)<(style|head)\b.*?</\1>|<!--.*?-->', ' ', body)
            plain = html.unescape(re.sub(r'<br\s*/?>', '\n', plain))
            text = '\n'.join(l.strip() for l in re.sub(r'<[^>]+>', ' ', plain).splitlines() if l.strip())
        out.append({'id': m['ID'], 'at': m.get('Created'), 'to': [a['Address'] for a in (full.get('To') or []) + (full.get('Bcc') or [])],
                    'subject': full.get('Subject', ''), 'text': text, 'html': body})
    return out

def go_back(v, base, net):
    """README "Way back" on the same data. Returns (failures, [])."""
    name, volume = '%s-%s-grafana' % (TAG, v), '%s-data-%s' % (TAG, v)
    d('volume', 'create', '--label', TAG, volume)
    work, files = start_variant(v, base, net, None, volume)

    def there():
        g = 'http://%s:3000' % ip(name, net)
        groups = json.loads(http(g + '/api/prometheus/grafana/api/v1/rules', headers=API)[1])['data']['groups']
        rules = [r['name'] for grp in groups for r in grp['rules']]
        points = [c['name'] for c in json.loads(http(g + '/api/v1/provisioning/contact-points', headers=API)[1])]
        return rules, sorted(set(p for p in points if p.startswith('fleet-held-orders')))

    if not wait_up(v, net): return ['grafana did not start with the new files'], []
    time.sleep(20)
    rules, points = there()
    if HELD_TITLE not in rules or len(points) != 2: return ['nothing to take back: the new files were not loaded'], []
    keep(net)
    d('rm', '-f', name)
    added = run(['git', '-C', REPO, 'log', '--diff-filter=A', '--format=%H', '--', HELD]).split()[-1]
    alerting = work + '/provisioning/alerting'
    shutil.rmtree(alerting); os.makedirs(alerting); os.chmod(alerting, 0o755)
    for path in run(['git', '-C', REPO, 'ls-tree', '--name-only', added + '^', RULES]).split():
        write(os.path.join(alerting, os.path.basename(path)), run(['git', '-C', REPO, 'show', added + '^:' + path]) + '\n')
    write(os.path.join(alerting, os.path.basename(WAYBACK)), files[WAYBACK])
    start_grafana(v, work, net, 'none', files['docker-compose.yml'], volume)   # mail off, the pinned image stays
    if not wait_up(v, net): return ['grafana did not start on the way back'], []
    time.sleep(20)
    if not running(name): return ['grafana did not start on the way back (it stopped again)'], []
    rules, points = there()
    bad = []
    if HELD_TITLE in rules: bad.append('the held rule is still there')
    if points: bad.append('fleet contact points still there: %s' % points)
    if len([r for r in rules if r.startswith('Local Critical')]) != 6: bad.append('our alerts: not 6 Critical rules after the way back')
    return bad, []

def judge(v, base, net, up, since=None, before=()):
    """Returns (list of failures, lines 'who got what'). since: see stranger_faults. before (lost only): the ids of the
    mails already sent when Loki was stopped."""
    change, settings, mode, _ = VARIANTS[v]
    name = '%s-%s-grafana' % (TAG, v)
    if not up:
        p = subprocess.run(DOCKER + ['logs', '--tail', '15', name], capture_output=True, text=True)
        return ['grafana did not start: ' + (p.stdout + p.stderr)[-900:]], []
    bad, table = [], []
    g = 'http://%s:3000' % ip(name, net)
    rules = {r['name']: r.get('health') for grp in json.loads(http(g + '/api/prometheus/grafana/api/v1/rules', headers=API)[1])['data']['groups'] for r in grp['rules']}
    crit = [n for n in rules if n.startswith('Local Critical')]
    if len(crit) != 6: bad.append('our alerts: %d of 6 Critical rules loaded' % len(crit))
    if mode != 'lost': bad += ['our alerts: rule "%s" is in error' % n for n in crit if rules[n] == 'error']
    if HELD_TITLE not in rules: bad.append('held rule not loaded')
    elif mode == 'lost': pass   # Loki is stopped by now
    elif mode == 'broken' and rules[HELD_TITLE] != 'error': bad.append('the broken held rule does not show an error')
    elif mode != 'broken' and rules[HELD_TITLE] == 'error': bad.append('held rule is in error')
    top = json.loads(http(g + '/api/v1/provisioning/policies', headers=API)[1]).get('receiver')
    if top != 'local-platform-lead': bad.append('top route is %s, not our chat' % top)
    if settings == 'no-key':
        p = subprocess.run(DOCKER + ['logs', name], capture_output=True, text=True)
        if 'held-order mail is OFF' not in p.stdout + p.stderr: bad.append('no "held-order mail is OFF" line in the log')
    chat, every = chat_alerts(base, v), mails(v, net)
    bad += stranger_faults(every, since)   # every mail: a stranger must get none of the courier rule's either
    every = [m for m in every if COURIER_SUBJECT not in m['subject']]
    got = [m for m in every if not strangers([m])]   # from here on only mail to the fleet's person or the tester counts
    fleet_in_chat = [a for a in chat if a['labels'].get('team') == 'fleet']
    if mode == 'broken' and not fleet_in_chat: bad.append('our chat did not hear that the held rule fails')
    if mode not in ('broken', 'lost') and fleet_in_chat: bad.append('a fleet alert reached our chat')
    # A broken query lists no order, so any mail to the fleet is about the rule's own failure: only a missing route does that.
    if mode == 'broken' and got: bad.append('the fleet was mailed about the held rule\'s own failure (%d emails)' % len(got))
    if mode == 'lost':
        held = [m for m in got if LIVE_TO in m['to'] and IDS['live-held'] in m['text'] + m['html']]
        first, again = [m for m in held if m['id'] in before], [m for m in held if m['id'] not in before]
        if not first: bad.append('the held order was never mailed, so nothing is proved')
        if len(first) > 1: bad.append('the held order was mailed %d times before Loki stopped' % len(first))
        if again: bad.append('the cleared order was mailed again after Loki stopped (%d emails)' % len(again))
        if len(got) != len(held): bad.append('unexpected email: %d other' % (len(got) - len(held)))
        if not fleet_in_chat: bad.append('our chat did not hear that the held rule fails')
        return bad, table
    for case, (env, tenant, age, _line, want, want_chat) in CASES.items():
        i = IDS[case]
        if mode != 'normal': want = None
        mine = [m for m in got if i in m['text'] or i in m['html']]
        heard = [a for a in chat if a['labels'].get('alertname', '').startswith('Local Critical') and i in a['labels'].get('event', '')]
        who = ', '.join(sorted({'live person' if LIVE_TO in m['to'] else 'tester' if TEST_TO in m['to'] else 'SOMEONE ELSE'
                                for m in every if i in m['text'] or i in m['html']})) or '-'
        table.append('  %-18s fleet email: %-14s our chat: %s' % (case, who, 'yes' if heard else '-'))
        if bool(heard) != want_chat: bad.append('%s: our chat %s' % (case, 'did not hear of it' if want_chat else 'heard of it (too old for the window)'))
        if len(mine) != (1 if want else 0):
            bad.append('%s: fleet email count %d, wanted %d' % (case, len(mine), 1 if want else 0))
        elif want:
            m, to = mine[0], LIVE_TO if want == 'live' else TEST_TO
            if m['to'] != [to]: bad.append('%s: fleet email went to %s' % (case, m['to']))
            if m['subject'].startswith('TEST') != (want == 'test'): bad.append('%s: wrong subject %r' % (case, m['subject']))
            link = '%s/#/orders/%s' % (LINK[tenant], i)
            if link not in m['text'] and link not in m['html']: bad.append('%s: the link %s is not in the email' % (case, link))
            if 'DSP_RECEIPT' in m['text'] + m['html']: bad.append('%s: the log line is in the email' % case)
    stray = [m['subject'] for m in got if not any(i in m['text'] + m['html'] for i in IDS.values())]
    if stray: bad.append('unexpected email(s) with no made-up order number: %s' % stray[:3])
    if mode == 'normal' and len(got) != 2: bad.append('wanted one live list and one test list, got %d emails' % len(got))
    if mode != 'normal' and got: bad.append('unexpected email: %d sent, wanted none' % len(got))
    if v == 'shipped' and any(n for n in got):
        first = next((m for m in got if IDS['live-held'] in m['text']), got[0])
        table.append('  --- the live email ---\n  Subject: %s\n  %s' % (first['subject'], first['text'].replace('\n', '\n  ')))
    return bad, table

def many(net, loki, batch, up, since):
    """Ten orders held at once make ONE email that lists all ten. An eleventh, logged once, waits for the next hourly
    email and is in it. Returns ({variant: (failures, [])}, when the first ten were pushed)."""
    res = {v: ([] if up[v] else ['grafana did not start'], []) for v in batch}
    names = list(MANY)
    has = lambda m, name: MANY_IDS[name] in m['text'] + m['html']
    live = lambda v: [m for m in mails(v, net) if LIVE_TO in m['to']]
    start = push(loki, names[:10], cases=MANY, ids=MANY_IDS)
    print('batch', batch, ': ten held lines pushed, waiting 200 s')
    time.sleep(200)
    for v in batch:
        if res[v][0]: continue
        got = live(v)
        if len(got) != 1: res[v][0].append('ten orders made %d emails, wanted 1' % len(got))
        elif not all(has(got[0], n) for n in names[:10]): res[v][0].append('the one email does not list all ten orders')
    push(loki, names[10:], cases=MANY, ids=MANY_IDS)
    print('batch', batch, ': an eleventh pushed, waiting 420 s')
    time.sleep(420)
    for v in batch:
        if not res[v][0] and len(live(v)) != 1: res[v][0].append('the eleventh order was mailed before the next hourly email')
    if any(not res[v][0] for v in batch):
        print('batch', batch, ': waiting for the hourly email')
        time.sleep(max(0, start + 3900 - time.time()))
        for v in batch:
            if res[v][0]: continue
            got = live(v)
            if len(got) != 2: res[v][0].append('after an hour: %d emails, wanted 2' % len(got))
            elif not any(has(m, names[10]) for m in got): res[v][0].append('the eleventh order never got its email')
    for v in batch:
        if up[v]: res[v][0].extend(stranger_faults(mails(v, net), since.get(v)))
    return res, start

def start_loki(base, net):
    write(os.path.join(base, 'loki-config.yaml'), open(os.path.join(REPO, 'loki-config.yaml')).read())
    if d('network', 'inspect', net, '--format', '{{.Internal}}') != 'true': raise SystemExit('NOT RUN: the network is not internal')
    d('run', '-d', '--name', TAG + '-loki', '--network', net, '--network-alias', 'loki', '--label', TAG, '--memory', '768m',
      '--tmpfs', '/tmp/loki:rw,mode=1777,size=300m', '-v', base + '/loki-config.yaml:/etc/loki/local-config.yaml:ro',
      LOKI_IMAGE, '-config.file=/etc/loki/local-config.yaml')
    loki = ip(TAG + '-loki', net)
    for _ in range(60):
        try:
            if http('http://%s:3100/ready' % loki, timeout=3, retries=1)[0] == 200: return loki
        except Exception:
            time.sleep(2)
    raise SystemExit('NOT RUN: loki never became ready')

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--only'); ap.add_argument('--batch', type=int, default=5); ap.add_argument('--data-from'); ap.add_argument('--keep', action='store_true')
    ap.add_argument('--save')
    a = ap.parse_args()
    names = a.only.split(',') if a.only else list(VARIANTS)
    if any(n not in VARIANTS for n in names): raise SystemExit('unknown variant; known: ' + ', '.join(VARIANTS))
    def stop(sig, frame):   # `timeout -s INT` signals twice: the second must not cut short the saving in "finally"
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        raise KeyboardInterrupt
    signal.signal(signal.SIGINT, stop)
    if subprocess.run(['docker', 'info'], capture_output=True).returncode: DOCKER[:0] = ['sudo', '-n']
    d('info', '--format', '{{.ServerVersion}}')
    base = tempfile.mkdtemp(prefix=TAG + '-'); os.chmod(base, 0o755)
    KEPT[0] = a.save or tempfile.mkdtemp(prefix=TAG + '-kept-')
    os.makedirs(KEPT[0], exist_ok=True)
    net, results = TAG + '-net', {}
    shown, unshown = {}, set()   # per variant that pushed: what shows the routing was in use; those where nothing does
    print('repo', REPO, '| work', base, '| logs, mails and chat messages are kept in', KEPT[0])
    try:
        back = [v for v in names if VARIANTS[v][2] == 'back']
        for v in back:
            clean(net)
            d('network', 'create', '--internal', net)
            results[v] = go_back(v, os.path.join(base, v + '-back'), net)
        normal = [v for v in names if VARIANTS[v][2] not in ('lost', 'back', 'many', 'early')]
        alone = [[v for v in names if VARIANTS[v][2] == mode] for mode in ('lost', 'many', 'early')]
        batches = [normal[i:i + a.batch] for i in range(0, len(normal), a.batch)] + [b for b in alone if b]
        for n, batch in enumerate(batches):
            clean(net)
            d('network', 'create', '--internal', net)
            loki = start_loki(base, net)
            for v in batch:
                start_variant(v, os.path.join(base, str(n)), net, a.data_from)
            up = {v: wait_up(v, net) for v in batch}
            for v in batch:
                if up[v]:   # no run() here: a container that has just stopped is judged below, it must not end the run
                    said = subprocess.run(DOCKER + ['exec', '%s-%s-grafana' % (TAG, v), 'grafana', 'server', '-v'], capture_output=True, text=True)
                    print(v, 'grafana', said.stdout.strip() or said.stderr.strip()[-200:])
            mode, since, before = VARIANTS[batch[0]][2], {}, {}
            alive = [v for v in batch if up[v] and running('%s-%s-grafana' % (TAG, v))]
            if mode != 'early':   # "early" is the switch-off: it pushes without this wait
                for v in alive:
                    since[v] = wait_routing('%s-%s-grafana' % (TAG, v))
                    if not since[v]: continue
                    # Nothing is pushed yet. Only a failing rule can have sent mail, through Grafana's built-in routing.
                    said = [m for m in strangers(mails(v, net)) if (when(m['at']) or since[v]) < since[v]]
                    if said: print(v, 'before our routing was in use, mailed by the built-in one (not judged):', [(m['to'], m['subject']) for m in said])
                alive = [v for v in alive if running('%s-%s-grafana' % (TAG, v))]   # one that has stopped did not start
            if mode == 'many':
                res, sent = many(net, loki, batch, up, since)
                results.update(res)
            elif mode == 'early':
                sent = push(loki, ['live-held'])
                print('batch', batch, ': pushed as soon as Grafana answered, without the wait for its routing')
                for v in batch:
                    if v in alive: since[v] = wait_routing('%s-%s-grafana' % (TAG, v))
                    results[v] = ([] if v in alive else ['grafana did not start'], [])
            else:
                if mode == 'lost':
                    # 120 s short of the 90 minute window (BACK included): mailed at once, out of the window about two minutes
                    # later, long before Loki is stopped.
                    sent = push(loki, ['live-held'], ages={'live-held': 90 * 60 - 150})
                    print('batch', batch, ': one held line pushed, waiting 420 s, then stopping Loki for 360 s')
                    time.sleep(420)
                    before = {v: {m['id'] for m in mails(v, net)} for v in batch}
                    d('stop', TAG + '-loki')
                    time.sleep(360)   # more than one group interval, so a repeat cannot still be waiting to go out
                else:
                    sent = push(loki, list(CASES))
                    print('batch', batch, ': lines pushed, waiting 200 s')
                    time.sleep(200)
                for v in batch:
                    results[v] = judge(v, os.path.join(base, str(n)), net, up[v] and running('%s-%s-grafana' % (TAG, v)),
                                       since.get(v), before.get(v, set()))
            for v in alive:
                shown[v], why = routing_shown(since.get(v), sent)
                print(v + ':', shown[v])
                if why:
                    unshown.add(v)
                    results[v][0][:0] = why
    finally:
        clean(net)
        if not a.keep: shutil.rmtree(base, ignore_errors=True)
    wrong = 0
    for v in VARIANTS:
        if v not in results:
            print('\nNOT RUN  %s' % v); continue
        bad, table = results[v]
        must = VARIANTS[v][3]
        if v in unshown and must != NOT_IN_USE:   # red whatever else it shows: a switch-off red for its own words too
            ok, word = False, 'RED: the routing from the files was not shown in use at the push'
        elif must is None:
            ok, word = not bad, 'GREEN' if not bad else 'RED (wanted green)'
        else:
            ok = any(must in b for b in bad)
            word = 'RED, as it must be' if ok else 'NOT RED FOR "%s" (the switch-off proves nothing)' % must
        wrong += not ok
        print('\n%s  %s: %s' % ('ok  ' if ok else 'FAIL', v, word))
        if v in shown: print('   ' + shown[v])
        if v == 'shipped': print('\n'.join(table))
        for b in bad: print('   -', b)
    print('\nlogs, mails and chat messages of every variant:', KEPT[0])
    ran = len(results)
    print('\n%d of %d variants run, %d wrong' % (ran, len(VARIANTS), wrong))
    sys.exit(1 if wrong or ran < len(VARIANTS) else 0)

if __name__ == '__main__':
    main()
