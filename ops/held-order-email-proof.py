#!/usr/bin/env python3
"""Proof of the held-order email (T-1223) without mailing or paging anyone. Needs Docker with the compose plugin and openssl.

For each variant it starts a THROWAWAY Grafana (image, environment and start command as docker-compose.yml gives them), a
mail catcher that requires STARTTLS and the exact login and key, and a receiver in place of our alert chat, all next to a
throwaway Loki on a Docker network with NO ROUTE OUT. It pushes made-up log lines and prints who got what.

  shipped, unconfigured, no-key, no-address, broken-query, lost-loki, way-back   must be GREEN
  off-*   one protection removed; must be RED, and red for the stated reason

lost-loki: a held order is mailed, leaves the window, and only then Loki is stopped: the fleet must not hear of it again.
way-back: Grafana is started with these files, then again on the SAME data as README "Way back" says (the alerting files
from before this change, taken from git, plus ops/held-order-way-back.yaml): the rule and contact points must be gone.

usage: held-order-email-proof.py [--only v1,v2] [--batch N] [--data-from DIR] [--keep]
  --data-from  start each Grafana from a copy of this Grafana data folder (a copy of the real database: run as root, on
               the server that has it). Without it the database is empty.
Exit 0 only when every variant was run and behaved as wanted. A variant that was not run is listed as NOT RUN.
"""
import argparse, html, json, os, re, shutil, subprocess, sys, tempfile, time, urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TAG = 't1223-proof'
LOKI_IMAGE = os.environ.get('LOKI_IMAGE', 'grafana/loki:latest')
MAIL_IMAGE = os.environ.get('MAIL_IMAGE', 'axllent/mailpit:v1.35.1')
HTTPD_IMAGE = os.environ.get('HTTPD_IMAGE', 'prom/prometheus')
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
    'off-fleet-filter':      (off_fleet_filter,      'full',        'normal', 'other-live-fleet: fleet email'),
    'off-window':            (off_window,            'full',        'normal', 'live-held-60min'),
    'off-top-route':         (off_top_route,         'full',        'normal', 'top route'),
    'off-fault-guard':       (off_fault_guard,       'full',        'broken', 'unexpected email'),
    'off-key-guard':         (off_key_guard,         'no-key',      'nomail', 'did not start'),
    'off-address-semicolon': (off_address_semicolon, 'no-address',  'nomail', 'did not start'),
    'off-error-state':       (off_error_state,       'full',        'lost',   'mailed again'),
    'off-way-back-file':     (off_way_back,          'full',        'back',   'still there'),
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

def http(url, data=None, headers=None, timeout=10):
    req = urllib.request.Request(url, data=data, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read()

def clean(net):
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
    write(www + '/cgi-bin/alert', '#!/bin/sh\necho "Content-type: text/plain"; echo\ncat > /www/posts/$(date -u +%s).$$\necho ok\n', 0o755)
    os.makedirs(www + '/posts'); os.chmod(www, 0o755); os.chmod(www + '/cgi-bin', 0o755); os.chmod(www + '/posts', 0o777)
    certs = work + '/certs'; os.makedirs(certs)
    run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '2', '-subj', '/CN=mail-' + v,
         '-keyout', certs + '/key.pem', '-out', certs + '/cert.pem'])
    os.chmod(certs, 0o755); os.chmod(certs + '/key.pem', 0o644); os.chmod(certs + '/cert.pem', 0o644)
    common = ['--network', net, '--label', TAG]
    d('run', '-d', '--name', '%s-%s-chat' % (TAG, v), *common, '--network-alias', 'chat-' + v, '--memory', '64m',
      '--entrypoint', '/bin/httpd', '-v', www + ':/www', HTTPD_IMAGE, '-f', '-p', '8080', '-h', '/www')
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
            if http('http://%s:3000/api/health' % ip(name, net), headers=API, timeout=3)[0] == 200:
                return True
        except Exception:
            pass
        time.sleep(3)
    return False

def push(loki, names, ages=None, cases=CASES, ids=IDS):
    """Oldest first, so Loki accepts the older lines; ONE request, so no rule run sees half of them (a late one would
    wait for the policy's 5 minute group interval)."""
    now = time.time_ns()
    resources = []
    attr = lambda k, val: {'key': k, 'value': {'stringValue': val}}
    for name in sorted(names, key=lambda n: -cases[n][2]):
        env, tenant, age, (code, text), _, _ = cases[name]
        seconds = ages[name] if ages else age * 60
        svc = 'merchant-coop' if code == '7306' else 'dsp'
        for copy in range(2 if name in TWICE else 1):
            ts = str(now - seconds * 10**9 - (2 - copy) * 10**9)
            res = [attr('service.name', svc), attr('deployment.environment.name', env), attr('service.namespace', 'external')]
            if tenant: res.append(attr('service.tenant.name', tenant))
            line = text(ids[name])
            rec = {'timeUnixNano': ts, 'observedTimeUnixNano': ts, 'severityNumber': 21, 'severityText': 'Fatal',
                   'body': {'stringValue': line}, 'attributes': [attr('scope_name', SCOPE[code]), attr('OrderId', ids[name])]}
            resources.append({'resource': {'attributes': res}, 'scopeLogs': [{'scope': {'name': SCOPE[code]}, 'logRecords': [rec]}]})
    http('http://%s:3100/otlp/v1/logs' % loki, json.dumps({'resourceLogs': resources}).encode(), {'Content-Type': 'application/json'})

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
        out.append({'to': [a['Address'] for a in (full.get('To') or []) + (full.get('Bcc') or [])], 'subject': full.get('Subject', ''),
                    'text': text, 'html': body})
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

def judge(v, base, net, up):
    """Returns (list of failures, lines 'who got what')."""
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
    chat, got = chat_alerts(base, v), [m for m in mails(v, net) if COURIER_SUBJECT not in m['subject']]
    fleet_in_chat = [a for a in chat if a['labels'].get('team') == 'fleet']
    if mode == 'broken' and not fleet_in_chat: bad.append('our chat did not hear that the held rule fails')
    if mode not in ('broken', 'lost') and fleet_in_chat: bad.append('a fleet alert reached our chat')
    if mode == 'lost':
        n = sum(1 for m in got if IDS['live-held'] in m['text'] + m['html'])
        if n == 0: bad.append('the held order was never mailed, so nothing is proved')
        if n > 1: bad.append('a cleared order was mailed again when the query failed (%d emails)' % n)
        if len(got) != n: bad.append('unexpected email: %d other' % (len(got) - n))
        if not fleet_in_chat: bad.append('our chat did not hear that the held rule fails')
        return bad, table
    for case, (env, tenant, age, _line, want, want_chat) in CASES.items():
        i = IDS[case]
        if mode != 'normal': want = None
        mine = [m for m in got if i in m['text'] or i in m['html']]
        heard = [a for a in chat if a['labels'].get('alertname', '').startswith('Local Critical') and i in a['labels'].get('event', '')]
        who = ', '.join(sorted({'live person' if LIVE_TO in m['to'] else 'tester' if TEST_TO in m['to'] else 'SOMEONE ELSE' for m in mine})) or '-'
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

def many(net, loki, batch, up):
    """Ten orders held at once make ONE email that lists all ten. An eleventh, logged once, waits for the next hourly
    email and is in it. Returns {variant: (failures, [])}."""
    res = {v: ([] if up[v] else ['grafana did not start'], []) for v in batch}
    names = list(MANY)
    has = lambda m, name: MANY_IDS[name] in m['text'] + m['html']
    live = lambda v: [m for m in mails(v, net) if LIVE_TO in m['to']]
    start = time.time()
    push(loki, names[:10], cases=MANY, ids=MANY_IDS)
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
    return res

def start_loki(base, net):
    write(os.path.join(base, 'loki-config.yaml'), open(os.path.join(REPO, 'loki-config.yaml')).read())
    if d('network', 'inspect', net, '--format', '{{.Internal}}') != 'true': raise SystemExit('NOT RUN: the network is not internal')
    d('run', '-d', '--name', TAG + '-loki', '--network', net, '--network-alias', 'loki', '--label', TAG, '--memory', '768m',
      '--tmpfs', '/tmp/loki:rw,mode=1777,size=300m', '-v', base + '/loki-config.yaml:/etc/loki/local-config.yaml:ro',
      LOKI_IMAGE, '-config.file=/etc/loki/local-config.yaml')
    loki = ip(TAG + '-loki', net)
    for _ in range(60):
        try:
            if http('http://%s:3100/ready' % loki, timeout=3)[0] == 200: return loki
        except Exception:
            time.sleep(2)
    raise SystemExit('NOT RUN: loki never became ready')

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--only'); ap.add_argument('--batch', type=int, default=5); ap.add_argument('--data-from'); ap.add_argument('--keep', action='store_true')
    a = ap.parse_args()
    names = a.only.split(',') if a.only else list(VARIANTS)
    if any(n not in VARIANTS for n in names): raise SystemExit('unknown variant; known: ' + ', '.join(VARIANTS))
    if subprocess.run(['docker', 'info'], capture_output=True).returncode: DOCKER[:0] = ['sudo', '-n']
    d('info', '--format', '{{.ServerVersion}}')
    base = tempfile.mkdtemp(prefix=TAG + '-'); os.chmod(base, 0o755)
    net, results = TAG + '-net', {}
    print('repo', REPO, '| work', base)
    try:
        back = [v for v in names if VARIANTS[v][2] == 'back']
        for v in back:
            clean(net)
            d('network', 'create', '--internal', net)
            results[v] = go_back(v, os.path.join(base, v + '-back'), net)
        normal = [v for v in names if VARIANTS[v][2] not in ('lost', 'back', 'many')]
        lost = [v for v in names if VARIANTS[v][2] == 'lost']
        digest = [v for v in names if VARIANTS[v][2] == 'many']
        batches = [normal[i:i + a.batch] for i in range(0, len(normal), a.batch)] + ([lost] if lost else []) + ([digest] if digest else [])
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
            if VARIANTS[batch[0]][2] == 'many':
                results.update(many(net, loki, batch, up))
                continue
            if VARIANTS[batch[0]][2] == 'lost':
                # 150 s short of the 90 minute window: mailed at once, gone from the window two evaluations later.
                push(loki, ['live-held'], ages={'live-held': 90 * 60 - 150})
                print('batch', batch, ': one held line pushed, waiting 420 s, then stopping Loki for 360 s')
                time.sleep(420)
                d('stop', TAG + '-loki')
                time.sleep(360)   # more than one group interval, so a repeat cannot still be waiting to go out
            else:
                push(loki, list(CASES))
                print('batch', batch, ': lines pushed, waiting 200 s')
                time.sleep(200)
            for v in batch:
                results[v] = judge(v, os.path.join(base, str(n)), net, up[v] and running('%s-%s-grafana' % (TAG, v)))
    finally:
        clean(net)
        if not a.keep: shutil.rmtree(base, ignore_errors=True)
    wrong = 0
    for v in VARIANTS:
        if v not in results:
            print('\nNOT RUN  ' + v); continue
        bad, table = results[v]
        must = VARIANTS[v][3]
        if must is None:
            ok, word = not bad, 'GREEN' if not bad else 'RED (wanted green)'
        else:
            ok = any(must in b for b in bad)
            word = 'RED, as it must be' if ok else 'NOT RED FOR "%s" (the switch-off proves nothing)' % must
        wrong += not ok
        print('\n%s  %s: %s' % ('ok  ' if ok else 'FAIL', v, word))
        if v == 'shipped': print('\n'.join(table))
        for b in bad[:12]: print('   -', b)
    ran = len(results)
    print('\n%d of %d variants run, %d wrong' % (ran, len(VARIANTS), wrong))
    sys.exit(1 if wrong or ran < len(VARIANTS) else 0)

if __name__ == '__main__':
    main()
