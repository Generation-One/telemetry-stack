#!/usr/bin/env python3
"""Proof of the person as second receiver (T-1224) without ringing or mailing anyone. Needs Docker with the compose plugin,
openssl, this repo's git history, and for the watcher's tests bash, curl, jq and python3.

For each variant it starts a THROWAWAY Grafana (image, environment, start command and mounts as docker-compose.yml gives
them), a stand-in for Pushover AT ITS REAL NAME (api.pushover.net, with a certificate made here), a receiver in place of
our alert chat and the stack's own alert-sink, next to a throwaway Prometheus (fed made-up probe results) and Loki (made-up
log lines), on a Docker network with NO ROUTE OUT. The probe rules' "for" is set to 0s, so that nobody waits 15 minutes:
how long a thing must be down is not what is proved here.

  before         the files as they were before this change: what our chat got then
  person-on      set up: who rings, who gets an ordinary message, who gets nothing; our chat gets what it got before;
                 one address comes back and the person hears it without ringing
  not-set-up     no line in .env: nothing for Pushover, alert-sink logs one line without the alert's text
  files-missing  the line in .env but no files: Grafana starts, our chat is told, Pushover accepts nothing
  old-container  the new alerting files in a container made from the old docker-compose.yml: Grafana starts
  one-file       ONLY the new local-live-alerts.yaml over the earlier files, old container: Grafana starts
  blind          Prometheus never readable: the person is rung, with no address
  lost-probes    all healthy, then Prometheus stops: one ring for each server on the list and one quiet message
  switch-on      on one database: not set up, then set up, then taken out again, as the README's roll-out does it
  way-back       README "Way back": both contact points are gone
  bad-name       a name in .env with no file behind it: compose refuses
  watcher        watch-observability/test/test.sh
  install        watch-observability/install.sh in a throwaway container: the person only when both files are filled
  off-*          one protection removed; must be RED, and red for the stated reason

The watcher variants need no Docker. For the others, on a host whose Docker is rootless (build1), start the script inside
Docker's network namespace: it reaches containers by their addresses.

usage: duty-person-proof.py [--only v1,v2] [--batch N] [--keep]
Exit 0 only when every variant was run and behaved as wanted. A variant that was not run is listed as NOT RUN.
"""
import argparse, importlib.util, json, os, shutil, subprocess, sys, tempfile, time, urllib.parse

spec = importlib.util.spec_from_file_location('held', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'held-order-email-proof.py'))
H = importlib.util.module_from_spec(spec)
spec.loader.exec_module(H)

REPO = H.REPO
TAG = H.TAG = 't1224-person'
PY_IMAGE = os.environ.get('PY_IMAGE', 'python:3.12-slim')
PROM_IMAGE = os.environ.get('HTTPD_IMAGE', 'prom/prometheus')
ALERTING = 'grafana/provisioning/alerting/'
LIVE = ALERTING + 'local-live-alerts.yaml'
DUTY = ALERTING + 'local-duty-person.yaml'
PUSHOVER = 'grafana/duty-person/pushover.yaml'
WAYBACK = 'ops/duty-person-way-back.yaml'
SINK = 'alert-sink/www/cgi-bin/duty-person'
COMPOSE = 'docker-compose.yml'
WATCH = 'watch-observability/watch-observability.sh'
PATCHED = (LIVE, DUTY, PUSHOVER, WAYBACK, SINK, COMPOSE)
CONTACTS_LINE = 'DUTY_PERSON_CONTACTS=./grafana/duty-person/pushover.yaml\n'
# Plainly fake values.
USER_VALUE, SENDER_VALUE = 'FAKE-USER-VALUE', 'FAKE-SENDER-VALUE'

RING, QUIET = 2, 0
NA, UN = 'Local service not answering', 'Local service reports Unhealthy'
TNA, TUN = 'Local test box (dev1) service not answering', 'Local test box (dev1) service reports Unhealthy'
HAND = 'Proof hand rule'
TEST_ADDRESS = 'http://alert-sink:8080/test-ok'
EAT = 'https://local.eatmeimfamous.com/merchant/api/health/status'

# name: (job, address, alert name, what the person gets: RING, QUIET or None)
PROBES = {
    'eat-me':             ('local-probes', EAT, NA, RING),
    'eat-me-kitchen':     ('local-probes', 'https://local.eatmeimfamous.com/merchant/kitchen/', NA, RING),
    'delivery-company':   ('local-probes', 'https://fleet.the-local.one/api/health/status', NA, RING),
    'restaurant-coop':    ('local-probes', 'https://merchant-mt.generation.one/api/discovery/staleness', NA, RING),
    'network-centre':     ('local-probes', 'https://noc.generation.one/health/ready', NA, RING),
    'route-server':       ('local-probes', 'https://osrm.mt.generation.one/route/v1/driving/14.5146,35.8989;14.5016,35.9122?overview=false', NA, RING),
    'sign-in-kitchen':    ('local-probes', 'https://apt2.the-local.one/debug/ready', NA, RING),
    'sign-in-fleet':      ('local-probes', 'https://fogbox-cmt.generation.one/debug/healthz', NA, RING),
    'test-address':       ('local-probes', TEST_ADDRESS, NA, RING),
    'delivery-coop':      ('local-probes', 'https://dsp-mt.generation.one/api/discovery/staleness', NA, QUIET),
    'search':             ('local-probes', 'https://search.the-local.one/health/ready', NA, QUIET),
    'link-server':        ('local-probes', 'https://r-api.the-local.one/.well-known/apple-app-site-association', NA, QUIET),
    'sign-in-coop':       ('local-probes', 'https://srv2.generation.one/debug/ready', NA, QUIET),
    'other-restaurant':   ('local-probes', 'https://rjb.apt4.the-local.one/merchant/api/health/status', NA, QUIET),
    'eat-me-unhealthy':   ('local-health', EAT, UN, QUIET),
    'test-box-down':      ('dev1-probes', 'https://red-fleet.the-local.one/api/health/status', TNA, None),
    'test-box-unhealthy': ('dev1-health', 'https://dev1a.generation.one/merchant/api/health/status', TUN, None),
}

def t7306(i): return H.T7306.format(id=i)
def t7708(i): return H.T7708.format(id=i)

# The "box" label of each made-up probe, as prometheus.yml gives it.
BOX = {'eat-me': 'apt2', 'eat-me-kitchen': 'apt2', 'delivery-company': 'cmt', 'restaurant-coop': 'srv2', 'network-centre': 'srv2',
       'route-server': 'osrm-mt-1', 'sign-in-kitchen': 'apt2', 'sign-in-fleet': 'cmt', 'test-address': 'observability',
       'delivery-coop': 'srv2', 'search': 'srv2', 'link-server': 'srv2', 'sign-in-coop': 'srv2', 'other-restaurant': 'apt4',
       'eat-me-unhealthy': 'apt2', 'test-box-down': 'dev1', 'test-box-unhealthy': 'dev1'}

# name: (env, tenant, age, (code, text), what the person gets, how the person's message prints it)
LOGS = {
    'critical-coop':  ('prod', None,        0, ('7306', t7306), QUIET, 'merchant-coop  7306'),
    'critical-fleet': ('prod', 'localcoop', 0, ('7708', t7708), QUIET, 'dsp localcoop 7708'),
    'critical-demo':  ('prod', 'demo',      0, ('7708', t7708), None,  'dsp demo 7708'),
    'critical-test':  ('dev',  'dev1a',     0, ('7708', t7708), None,  'dsp dev1a 7708'),
}
IDS = {name: '00000000-0000-4000-8000-%012d' % (122700 + n) for n, name in enumerate(LOGS)}

HAND_RULE = """apiVersion: 1
groups:
  - orgId: 1
    name: proof-hand
    folder: Local live alerts
    interval: 1m
    rules:
      - uid: proof-hand-rule
        title: Proof hand rule
        condition: C
        data:
          - refId: A
            relativeTimeRange: { from: 300, to: 0 }
            datasourceUid: prometheus
            model: { refId: A, instant: true, expr: 'vector(1)' }
          - refId: C
            datasourceUid: __expr__
            model: { refId: C, type: threshold, expression: A, conditions: [ { evaluator: { type: gt, params: [0] } } ] }
        for: 0s
        noDataState: OK
        execErrState: OK
"""

# The stand-in: our chat on 8080, Pushover on 443 (TLS), made-up probe results on 9100.
FAKE = r'''
import email.parser, email.policy, http.server, json, os, ssl, threading, time

def stamp():
    return '%.6f' % time.time()

class Base(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass
    def body(self):
        return self.rfile.read(int(self.headers.get('Content-Length') or 0))
    def answer(self, code, data, kind='application/json'):
        self.send_response(code)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

class Chat(Base):
    def do_POST(self):
        open('/out/chat/' + stamp(), 'wb').write(self.body())
        self.answer(200, b'ok\n')

class Pushover(Base):
    def do_POST(self):
        head = b'Content-Type: ' + self.headers.get('Content-Type', '').encode() + b'\r\n\r\n'
        message = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(head + self.body())
        fields = {p.get_param('name', header='content-disposition'): p.get_payload(decode=True).decode('utf-8', 'replace')
                  for p in message.iter_parts()}
        ok = self.path == '/1/messages.json' and fields.get('user') == 'FAKE-USER-VALUE' and fields.get('token') == 'FAKE-SENDER-VALUE'
        fields['accepted'] = ok
        open('/out/person/' + stamp(), 'w').write(json.dumps(fields))
        self.answer(200 if ok else 400, b'{"status":1}' if ok else b'{"status":0}')

class Metrics(Base):
    def do_GET(self):
        try:
            data = open('/out/metrics', 'rb').read()
        except OSError:
            data = b''
        self.answer(200, data, 'text/plain; version=0.0.4; charset=utf-8')

def serve(port, handler, tls=False):
    server = http.server.ThreadingHTTPServer(('0.0.0.0', port), handler)
    if tls:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain('/certs/cert.pem', '/certs/key.pem')
        server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()

os.makedirs('/out/chat', exist_ok=True)
os.makedirs('/out/person', exist_ok=True)
serve(8080, Chat)
serve(9100, Metrics)
if os.path.exists('/certs/cert.pem'):
    serve(443, Pushover, tls=True)
while True:
    time.sleep(3600)
'''

# ---------------------------------------------------------------- the switch-offs
def cut(f, path, old, new=''): f[path] = H.cut(f[path], old, new)

def off_continue(f): cut(f, LIVE, "        continue: true\n")
def off_test(f): cut(f, LIVE, "          - ['env', '!=', 'test']\n")
def off_demo(f): cut(f, LIVE, "          - ['service_tenant_name', '!=', 'demo']\n")
def off_wake(f): f[LIVE] = H.cut_block(f[LIVE], '        routes:\n          # 1. ', '      # Orders with no courier')
def off_grouping(f): cut(f, LIVE, "group_by: ['alertname', 'box']", "group_by: ['alertname', 'instance']")
def off_blind(f): f[LIVE] = H.cut_block(f[LIVE], '          # 2. The watching itself is blind', '      # Orders with no courier')
def off_team(f):
    cut(f, LIVE, "          - ['team', '=', 'local-platform']\n          - ['env', '!=', 'test']\n", "          - ['env', '!=', 'test']\n")
def off_mount(f): f[COMPOSE] = H.cut_block(f[COMPOSE], '      - type: bind\n        source: ${DUTY_PERSON_CONTACTS', '    environment:\n      - GF_SERVER_ROOT_URL')
def off_not_set(f):
    cut(f, COMPOSE, 'export DUTY_PERSON_TO="$${DUTY_PERSON_TO:-not-set}" DUTY_PERSON_SENDER="$${DUTY_PERSON_SENDER:-not-set}"',
        'export DUTY_PERSON_TO DUTY_PERSON_SENDER')
def off_sink(f): cut(f, SINK, 'head -c "${CONTENT_LENGTH:-0}" >/dev/null', 'head -c "${CONTENT_LENGTH:-0}" >&2')
def off_stand_in(f):
    f[LIVE] = H.cut_block(f[LIVE], '  - orgId: 1\n    name: local-duty-person-wake\n', 'policies:\n')
def off_way_back(f): f[WAYBACK] = f[WAYBACK].split('deleteContactPoints:')[0] if 'deleteContactPoints:' in f[WAYBACK] else H.cut(f[WAYBACK], 'deleteContactPoints:')

# name: (change, settings, files, mode, words a switch-off must be red with)
VARIANTS = {
    'before':             (None,         'off',     'before', 'normal', None),
    'person-on':          (None,         'on',      'new',    'normal', None),
    'not-set-up':         (None,         'off',     'new',    'normal', None),
    'files-missing':      (None,         'nofiles', 'new',    'normal', None),
    'old-container':      (None,         'off',     'old',    'normal', None),
    'one-file':           (None,         'off',     'one',    'normal', None),
    'off-one-file':       (off_stand_in, 'off',     'one',    'normal', 'did not start: the routes are refused'),
    'blind':              (None,         'on',      'new',    'blind',  None),
    'off-continue':       (off_continue, 'on',      'new',    'normal', 'eat-me: rang the person, but our chat did not hear'),
    'off-test':           (off_test,     'on',      'new',    'normal', 'test-box-down: the person got priority [0], wanted nothing'),
    'off-demo':           (off_demo,     'on',      'new',    'normal', 'critical-demo: the person got priority [0], wanted nothing'),
    'off-wake':           (off_wake,     'on',      'new',    'normal', 'eat-me: the person got priority [0], wanted 2'),
    'off-team':           (off_team,     'on',      'new',    'normal', 'hand rule: went to the person and not to our chat'),
    'off-mount':          (off_mount,    'on',      'new',    'normal', 'set up, but the contact points are'),
    'off-not-set':        (off_not_set,  'nofiles', 'new',    'normal', 'did not start: user key not found'),
    'off-sink':           (off_sink,     'off',     'new',    'normal', "alert text in alert-sink's log"),
    'off-blind':          (off_blind,    'on',      'new',    'blind',  'blind: the person got a quiet message, not a ring'),
    'lost-probes':        (None,         'on',      'new',    'lost',   None),
    'off-grouping':       (off_grouping, 'on',      'new',    'lost',   '9 rings for 5 servers'),
    'switch-on':          (None,         None,      'new',    'switch', None),
    'way-back':           (None,         None,      'new',    'back',   None),
    'off-way-back-file':  (off_way_back, None,      'new',    'back',   'still there'),
    'bad-name':           (None,         None,      'new',    'badname', None),
    'watcher':            (None,         None,      'new',    'watcher', None),
    'off-watcher-empty':  (('    [ -s "$TMP/$f" ] || return 1\n', ''), None, 'new', 'watcher', 'FAIL empty files: still nobody told'),
    'off-watcher-again':  ((' || [ $(((fails - NEED) % AGAIN)) = 0 ]; }', '; }'), None, 'new', 'watcher',
                           'FAIL   but again two runs later'),
    'off-watcher-alone':  (('if [ "$fails" -ge "$NEED" ] && { [ "$told" = 0 ]', 'if [ "$alerted" = 1 ] && [ "$fails" -ge "$NEED" ] && { [ "$told" = 0 ]'),
                           None, 'new', 'watcher', 'FAIL webhook down (the Arc host is down)'),
    'off-watcher-forget': (('printf \'%s\\n\' "$told" > "$STATE/person"\n', ''), None, 'new', 'watcher', 'FAIL   and the person is not told twice'),
    'install':            (None,         None,      'new',    'install', None),
    'off-install-remove': (('  rm -f "$dropin/duty-person.conf"\n', ''), None, 'new', 'install', 'emptied: the unit still asks'),
    'off-install-both':   (('duty-person-to ] && [ -s', 'duty-person-to ] || [ -s'), None, 'new', 'install', 'one file: the unit already asks'),
}

# ---------------------------------------------------------------- files
def read(path):
    with open(os.path.join(REPO, path)) as f:
        return f.read()

def git_show(rev, path): return H.run(['git', '-C', REPO, 'show', '%s:%s' % (rev, path)]) + '\n'

def before_rev():
    return H.run(['git', '-C', REPO, 'log', '--diff-filter=A', '--format=%H', '--', DUTY]).split()[-1] + '^'

def readable(top):
    for root, _dirs, names in os.walk(top):   # Grafana runs as user 472: readable whatever the runner's umask
        os.chmod(root, 0o755)
        for n in names:
            p = os.path.join(root, n)
            os.chmod(p, 0o755 if '/cgi-bin/' in p else 0o644)

def prepare(v, work, settings, files_of):
    """Writes a copy of the stack's files for one variant; returns the compose text to use."""
    change, _, _, mode, _ = VARIANTS[v]
    files = {p: read(p) for p in PATCHED}
    if change: change(files)
    shutil.rmtree(work + '/grafana', ignore_errors=True)
    shutil.copytree(os.path.join(REPO, 'grafana'), work + '/grafana', ignore=shutil.ignore_patterns('secrets'))
    for p in (LIVE, DUTY, PUSHOVER):
        H.write(os.path.join(work, p), files[p])
    live = files[LIVE]
    for old in ('for: 3m', 'for: 5m', 'for: 15m'):
        live = live.replace(old, 'for: 0s')
    alerting = work + '/' + ALERTING
    if files_of in ('before', 'one'):
        rev = before_rev()
        shutil.rmtree(alerting)
        os.makedirs(alerting)
        for path in H.run(['git', '-C', REPO, 'ls-tree', '--name-only', rev, ALERTING]).split():
            text = git_show(rev, path)
            if path == LIVE:
                for old in ('for: 3m', 'for: 5m', 'for: 15m'):
                    text = text.replace(old, 'for: 0s')
            H.write(os.path.join(work, path), text)
        if files_of == 'one':
            H.write(os.path.join(work, LIVE), live)
    else:
        H.write(os.path.join(work, LIVE), live)
    H.write(alerting + 'zz-proof-hand-rule.yaml', HAND_RULE)
    if mode == 'blind':
        source = work + '/grafana/provisioning/datasources/all.yaml'
        with open(source) as f:
            text = f.read()
        H.write(source, H.cut(text, 'http://prometheus:9090', 'http://prometheus-gone:9090'))
    secrets = work + '/grafana/provisioning/secrets'
    H.write(secrets + '/local-live-alerts-webhook-url', 'http://chat:8080/cgi-bin/alert')
    for name, value in (('duty-person-to', USER_VALUE), ('duty-person-sender', SENDER_VALUE)):
        if settings == 'on':
            H.write(secrets + '/' + name, value + '\n')
        elif os.path.exists(secrets + '/' + name):
            os.remove(secrets + '/' + name)
    H.write(work + '/proof.env', CONTACTS_LINE if settings in ('on', 'nofiles') else '')
    H.write(work + '/alert-sink/cgi-bin/duty-person', files[SINK])
    H.write(work + '/alert-sink/cgi-bin/alert', read('alert-sink/www/cgi-bin/alert'))
    readable(work + '/grafana')
    readable(work + '/alert-sink')
    return git_show(before_rev(), COMPOSE) if files_of in ('before', 'old', 'one') else files[COMPOSE]

def clean_env(): return {k: os.environ[k] for k in ('PATH', 'HOME', 'DOCKER_HOST') if k in os.environ}

def compose_service(work, text):
    H.write(work + '/docker-compose.yml', text)
    out = H.run(H.DOCKER + ['compose', '--project-directory', work, '-f', work + '/docker-compose.yml', '--env-file', work + '/proof.env',
                            'config', '--format', 'json'], env=clean_env())
    return json.loads(out)['services']['grafana']

# ---------------------------------------------------------------- containers
def name_of(v, what): return '%s-%s-%s' % (TAG, v, what)

def start_stand_ins(v, work, net):
    """Certificate, stand-in (chat and Pushover) and alert-sink for one variant. Returns the host names Grafana is given."""
    certs, out = work + '/certs', work + '/out'
    os.makedirs(certs, exist_ok=True)
    os.makedirs(out + '/chat', exist_ok=True)
    os.makedirs(out + '/person', exist_ok=True)
    H.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '2', '-subj', '/CN=api.pushover.net',
           '-addext', 'subjectAltName=DNS:api.pushover.net', '-keyout', certs + '/key.pem', '-out', certs + '/cert.pem'])
    os.chmod(certs, 0o755)
    for f in os.listdir(certs):
        os.chmod(os.path.join(certs, f), 0o644)
    H.write(work + '/fake.py', FAKE)
    H.d('run', '-d', '--name', name_of(v, 'fake'), '--network', net, '--label', TAG, '--memory', '128m', '-v', work + '/fake.py:/srv/fake.py:ro',
        '-v', certs + ':/certs:ro', '-v', out + ':/out', PY_IMAGE, 'python', '-u', '/srv/fake.py')
    H.d('run', '-d', '--name', name_of(v, 'sink'), '--network', net, '--label', TAG, '--memory', '64m', '-v', work + '/alert-sink:/www:ro',
        '--entrypoint', '/bin/httpd', PROM_IMAGE, '-f', '-v', '-p', '8080', '-h', '/www')
    fake = H.ip(name_of(v, 'fake'), net)
    return {'chat': fake, 'api.pushover.net': fake, 'alert-sink': H.ip(name_of(v, 'sink'), net)}

def start_grafana(v, work, net, text, hosts, volume=None):
    service = compose_service(work, text)
    env = dict(service['environment'])
    env.update({'SSL_CERT_FILE': '/certs/cert.pem', 'GF_PLUGINS_PREINSTALL_DISABLED': 'true',
                'GF_ANALYTICS_CHECK_FOR_UPDATES': 'false', 'GF_ANALYTICS_REPORTING_ENABLED': 'false'})
    args = ['run', '-d', '--name', name_of(v, 'grafana'), '--network', net, '--label', TAG, '--memory', '768m', '-v', work + '/certs:/certs:ro']
    for host, address in hosts.items():
        args += ['--add-host', '%s:%s' % (host, address)]
    for m in service.get('volumes') or []:
        if m['type'] == 'bind':
            args += ['-v', '%s:%s%s' % (m['source'], m['target'], ':ro' if m.get('read_only') else '')]
    if volume:
        args += ['-v', volume + ':/var/lib/grafana']
    for k, val in env.items():
        args += ['-e', '%s=%s' % (k, val)]
    entry = [a.replace('$$', '$') for a in service.get('entrypoint') or []]
    args += ['--entrypoint', entry[0], service['image']] + entry[1:] if entry else [service['image']]
    H.d(*args)

def start_shared(base, net, down):
    """Loki, and Prometheus fed by one stand-in whose made-up probe results are a file."""
    loki = H.start_loki(base, net)
    H.write(base + '/metrics/metrics', metrics(down))
    H.write(base + '/metrics/fake.py', FAKE)
    os.chmod(base + '/metrics', 0o777)
    H.write(base + '/prometheus.yml', "global:\n  scrape_interval: 5s\nscrape_configs:\n  - job_name: proof\n    honor_labels: true\n"
                                      "    static_configs:\n      - targets: ['metrics-fake:9100']\n")
    H.d('run', '-d', '--name', TAG + '-metrics', '--network', net, '--network-alias', 'metrics-fake', '--label', TAG, '--memory', '64m',
        '-v', base + '/metrics:/out', '-v', base + '/metrics/fake.py:/srv/fake.py:ro', PY_IMAGE, 'python', '-u', '/srv/fake.py')
    H.d('run', '-d', '--name', TAG + '-prometheus', '--network', net, '--network-alias', 'prometheus', '--label', TAG, '--memory', '256m',
        '-v', base + '/prometheus.yml:/etc/prometheus/prometheus.yml:ro', PROM_IMAGE, '--config.file=/etc/prometheus/prometheus.yml')
    address = H.ip(TAG + '-prometheus', net)
    query = urllib.parse.quote('count(probe_success) + count(probe_failed_due_to_cel)')
    for _ in range(60):
        try:
            got = json.loads(H.http('http://%s:9090/api/v1/query?query=%s' % (address, query), timeout=3)[1])['data']['result']
            if got and int(float(got[0]['value'][1])) == len(PROBES):
                return loki
        except Exception:
            pass
        time.sleep(2)
    raise SystemExit('NOT RUN: the made-up probe results never reached the throwaway Prometheus')

def metrics(down):
    lines = []
    for case, (job, address, _alert, _who) in PROBES.items():
        metric = 'probe_failed_due_to_cel' if job.endswith('health') else 'probe_success'
        bad = 1 if metric == 'probe_failed_due_to_cel' else 0
        extra = ',env="test"' if job.startswith('dev1') else ''
        lines.append('%s{job="%s",instance="%s",box="%s"%s} %d' % (metric, job, address, BOX[case], extra, bad if case in down else 1 - bad))
    return '\n'.join(sorted(lines)) + '\n'

# ---------------------------------------------------------------- what arrived
def received(work, what):
    top, out = work + '/out/' + what, []
    for f in sorted(os.listdir(top)):
        try:
            with open(os.path.join(top, f), errors='replace') as h:
                out.append(json.loads(h.read(), strict=False))
        except ValueError:
            continue
    return out

def chat(work): return [a for post in received(work, 'chat') for a in post.get('alerts', []) if a.get('status') == 'firing']

def heard(alerts, alert, key):
    return any(a['labels'].get('alertname') == alert and (a['labels'].get('instance', '') == key or (key and key in a['labels'].get('event', '')))
               for a in alerts)

def person_lines(messages):
    """(alert name, line, priority) for every line of every message Pushover accepted."""
    out = []
    for m in messages:
        if m.get('accepted'):
            title = m.get('title', '')
            alert = title.split(' (', 1)[1][:-1] if ' (' in title else title
            out += [(alert, line.strip(), int(m.get('priority', 0))) for line in m.get('message', '').splitlines() if line.strip()]
    return out

def said(container):
    p = subprocess.run(H.DOCKER + ['logs', container], capture_output=True, text=True)
    return p.stdout + p.stderr

def api(v, net, path):
    return json.loads(H.http('http://%s:3000%s' % (H.ip(name_of(v, 'grafana'), net), path), headers=H.API)[1])

def contact_types(v, net):
    """{contact point name: sorted types of its entries} for the person's two."""
    out = {}
    for c in api(v, net, '/api/v1/provisioning/contact-points'):
        if c['name'].startswith('local-duty-person'):
            out.setdefault(c['name'], []).append(c['type'])
    return {name: sorted(types) for name, types in out.items()}

def only(types, *wanted):
    return len(types) == 2 and all(t == sorted(wanted) for t in types.values())

def rule_names(v, net):
    return [r['name'] for g in api(v, net, '/api/prometheus/grafana/api/v1/rules')['data']['groups'] for r in g['rules']]

NOT_RUN = {}   # variant -> why its result says nothing either way: a slow or starved box is never red

def starved(v):
    p = subprocess.run(H.DOCKER + ['inspect', name_of(v, 'grafana'), '--format', '{{.State.OOMKilled}}'], capture_output=True, text=True)
    if p.stdout.strip() != 'true':
        return False
    NOT_RUN[v] = 'Grafana was killed for memory'
    return True

def wait_up(v, net, seconds=600):
    container, end = name_of(v, 'grafana'), time.time() + seconds
    while time.time() < end:
        if not H.running(container):
            starved(v)
            return False
        try:
            if H.http('http://%s:3000/api/health' % H.ip(container, net), headers=H.API, timeout=3)[0] == 200:
                time.sleep(5)
                return H.running(container)
        except Exception:
            pass
        time.sleep(3)
    if H.running(container):   # still up and silent: a slow box, which proves nothing either way
        NOT_RUN[v] = 'Grafana did not answer in %d s' % seconds
    else:
        starved(v)
    return False

# ---------------------------------------------------------------- judging
def judge(v, work, net, up):
    """Returns (failures, lines 'who got what')."""
    _, settings, files_of, mode, _ = VARIANTS[v]
    if not up:
        starved(v)   # killed while the batch waited
        log = said(name_of(v, 'grafana'))
        why = 'another reason'
        if 'user key not found' in log: why = 'user key not found'
        # Grafana's log does not name the missing contact point: the same routes load in "one-file", so this is what differs.
        elif 'alerting.notifications.routes.invalidFormat' in log: why = 'the routes are refused'
        return ['grafana did not start: %s: %s' % (why, log[-900:])], []
    bad, table = [], []
    rules = rule_names(v, net)
    if len([r for r in rules if r.startswith('Local Critical')]) != 6: bad.append('our alerts: not 6 Critical rules loaded')
    for alert in (NA, UN, TNA, TUN, HAND):
        if alert not in rules: bad.append('rule not loaded: ' + alert)
    if api(v, net, '/api/v1/provisioning/policies').get('receiver') != 'local-platform-lead': bad.append('top route is not our chat')
    alerts, messages = chat(work), received(work, 'person')
    lines = person_lines(messages)
    # our chat: everything it got before this change
    for case, (_job, address, alert, _who) in PROBES.items():
        if mode == 'normal' and not heard(alerts, alert, address): bad.append('%s: our chat did not hear of it' % case)
    for case, log in LOGS.items():
        if not heard(alerts, 'Local Critical alert %sxx' % log[3][0][:2], IDS[case]): bad.append('%s: our chat did not hear of it' % case)
    if mode == 'normal' and not heard(alerts, HAND, ''): bad.append('hand rule: our chat did not hear of it')
    if mode == 'blind' and not heard(alerts, NA, ''): bad.append('blind: our chat did not hear of it')
    # the person
    wanted = settings == 'on' and files_of == 'new'
    log_text = said(name_of(v, 'grafana'))
    if files_of == 'new':
        word = {'on': 'duty person: ON', 'off': 'duty person: OFF', 'nofiles': 'duty person: NOT REACHED'}[settings]
        if word not in log_text: bad.append('the log does not say "%s"' % word)
    if wanted and not only(contact_types(v, net), 'pushover', 'webhook'):
        bad.append('set up, but the contact points are %s' % contact_types(v, net))
    if wanted and mode == 'normal':
        if (NA, 'firing: ' + EAT, RING) in lines and not heard(alerts, NA, EAT):
            bad.append('eat-me: rang the person, but our chat did not hear of it')
        if any(a == HAND for a, _line, _p in lines) and not heard(alerts, HAND, ''):
            bad.append('hand rule: went to the person and not to our chat')
        for case, (_job, address, alert, who) in PROBES.items():
            got = sorted({p for a, line, p in lines if a == alert and line == 'firing: ' + address})
            table.append('  %-20s person: %s' % (case, {2: 'RINGS', 0: 'message', None: '-'}[got[-1] if got else None]))
            if got != ([] if who is None else [who]):
                bad.append('%s: the person got priority %s, wanted %s' % (case, got or 'nothing', 'nothing' if who is None else who))
    if wanted:
        for case, log in LOGS.items():
            got = sorted({p for a, line, p in lines if a.startswith('Local Critical') and line == 'firing: ' + log[5]})
            table.append('  %-20s person: %s' % (case, {2: 'RINGS', 0: 'message', None: '-'}[got[-1] if got else None]))
            if got != ([] if log[4] is None else [log[4]]):
                bad.append('%s: the person got priority %s, wanted %s' % (case, got or 'nothing', 'nothing' if log[4] is None else log[4]))
        stray = sorted({a for a, _line, _p in lines if a == HAND or 'courier' in a or 'held' in a})
        if stray: bad.append('the person got alerts that are not ours: %s' % stray)
        if mode == 'blind' and (NA, 'firing: the check itself is failing', RING) not in lines:
            quiet = (NA, 'firing: the check itself is failing', QUIET) in lines
            bad.append('blind: the person got a quiet message, not a ring' if quiet else 'blind: nothing reached the person')
    elif settings == 'nofiles':
        if not messages: bad.append('nothing was even tried: the person route is not there')
        if any(m.get('accepted') for m in messages): bad.append('Pushover accepted a message without the files')
    elif messages:
        bad.append('%d messages reached Pushover while the person is not set up' % len(messages))
    if files_of != 'before' and settings == 'off':
        sink = said(name_of(v, 'sink'))
        if 'an alert was due to the duty person' not in sink: bad.append('alert-sink did not log the person copy')
        if 'eatmeimfamous' in sink or 'Local service' in sink: bad.append("alert text in alert-sink's log")
    return bad, table

def recovery(v, base, work, net):
    """The test address comes back: the person hears it, without ringing."""
    rings = sum(1 for m in received(work, 'person') if str(m.get('priority')) == '2')
    H.write(base + '/metrics/metrics', metrics(set(PROBES) - {'test-address'}))
    print('batch: the test address comes back, waiting 450 s')
    time.sleep(450)
    bad = []
    lines = person_lines(received(work, 'person'))
    if not any(line == 'resolved: ' + TEST_ADDRESS and p == -1 for _a, line, p in lines):
        bad.append('the person never heard that the test address came back')
    if sum(1 for m in received(work, 'person') if str(m.get('priority')) == '2') != rings:
        bad.append('the phone rang again when one address came back')
    return bad

def run_batch(batch, base, net, results):
    H.clean(net)
    H.d('network', 'create', '--internal', net)
    loki = start_shared(base, net, set(PROBES))
    works = {}
    for v in batch:
        _, settings, files_of, _, _ = VARIANTS[v]
        works[v] = os.path.join(base, v)
        os.makedirs(works[v], exist_ok=True)
        os.chmod(works[v], 0o755)
        text = prepare(v, works[v], settings, files_of)
        start_grafana(v, works[v], net, text, start_stand_ins(v, works[v], net))
    up = {v: wait_up(v, net) for v in batch}
    H.push(loki, list(LOGS), cases=LOGS, ids=IDS)
    print('batch', batch, ': up %s, lines pushed, waiting 200 s' % [v for v in batch if up[v]])
    time.sleep(200)
    for v in batch:
        results[v] = judge(v, works[v], net, up[v] and H.running(name_of(v, 'grafana')))
    if 'person-on' in batch and not results['person-on'][0]:
        results['person-on'][0].extend(recovery('person-on', base, works['person-on'], net))

def phases(v, base, net, results):
    """switch-on and way-back: one database, Grafana made again between steps."""
    H.clean(net)
    H.d('network', 'create', '--internal', net)
    mode = VARIANTS[v][3]
    start_shared(base, net, {'eat-me'})
    work = os.path.join(base, v)
    os.makedirs(work, exist_ok=True)
    os.chmod(work, 0o755)
    volume = '%s-data-%s' % (TAG, v)
    H.d('volume', 'create', '--label', TAG, volume)
    prepare(v, work, 'off', 'new')   # the sink's files must be there before the sink starts
    hosts = start_stand_ins(v, work, net)
    container = name_of(v, 'grafana')

    def make(settings, files_of):
        if subprocess.run(H.DOCKER + ['inspect', container], capture_output=True).returncode == 0:
            H.d('stop', '-t', '60', container)   # a clean stop: Grafana saves what it has already sent
            H.d('rm', container)
        text = prepare(v, work, settings, files_of)
        if files_of == 'back':
            rev = before_rev()
            H.write(os.path.join(work, LIVE), git_show(rev, LIVE))
            os.remove(os.path.join(work, DUTY))
            change = VARIANTS[v][0]
            files = {p: read(p) for p in PATCHED}
            if change: change(files)
            H.write(work + '/' + ALERTING + os.path.basename(WAYBACK), files[WAYBACK])
            readable(work + '/grafana')
            text = git_show(rev, COMPOSE)
        start_grafana(v, work, net, text, hosts, volume)
        if not wait_up(v, net):
            raise AssertionError('grafana did not start (%s, %s): %s' % (settings, files_of, said(container)[-600:]))

    bad = []
    try:
        if mode == 'switch':
            make('off', 'new')
            time.sleep(150)
            if not only(contact_types(v, net), 'webhook'): bad.append('not set up: the contact points are %s' % contact_types(v, net))
            if not heard(chat(work), NA, EAT): bad.append('not set up: our chat did not hear of it')
            if received(work, 'person'): bad.append('not set up: something reached Pushover')
            make('on', 'new')
            if not only(contact_types(v, net), 'pushover', 'webhook'): bad.append('set up: the contact points are %s' % contact_types(v, net))
            H.write(base + '/metrics/metrics', metrics({'eat-me', 'sign-in-fleet'}))
            time.sleep(200)
            address = PROBES['sign-in-fleet'][1]
            if not any(line == 'firing: ' + address and p == RING for _a, line, p in person_lines(received(work, 'person'))):
                bad.append('set up: a new outage did not ring the person')
            if not heard(chat(work), NA, address): bad.append('set up: our chat did not hear of it')
            make('off', 'new')
            if not only(contact_types(v, net), 'webhook'): bad.append('taken out: the contact points are %s' % contact_types(v, net))
        else:
            make('on', 'new')
            time.sleep(20)
            if not only(contact_types(v, net), 'pushover', 'webhook'):
                bad.append('nothing to take back: %s' % contact_types(v, net))
            make('off', 'back')
            time.sleep(20)
            left = contact_types(v, net)
            if left: bad.append('the contact points are still there: %s' % sorted(left))
            if api(v, net, '/api/v1/provisioning/policies').get('receiver') != 'local-platform-lead': bad.append('top route is not our chat')
            if len([r for r in rule_names(v, net) if r.startswith('Local Critical')]) != 6: bad.append('not 6 Critical rules after the way back')
    except AssertionError as e:
        bad.append(str(e))
    results[v] = (bad, [])

def lost_probes(v, base, net, results):
    """Everything healthy, then Prometheus goes away: Grafana turns every address it knows to "not answering"."""
    H.clean(net)
    H.d('network', 'create', '--internal', net)
    start_shared(base, net, set())
    work = os.path.join(base, v)
    os.makedirs(work, exist_ok=True)
    os.chmod(work, 0o755)
    text = prepare(v, work, 'on', 'new')
    start_grafana(v, work, net, text, start_stand_ins(v, work, net))
    bad = []
    if not wait_up(v, net):
        results[v] = (['grafana did not start: ' + said(name_of(v, 'grafana'))[-900:]], [])
        return
    print(v, ': all healthy, waiting 150 s')
    time.sleep(150)
    if received(work, 'person') or [a for a in chat(work) if a['labels'].get('alertname') != HAND]:
        bad.append('something was sent while everything was healthy')
    H.d('stop', TAG + '-prometheus')
    print(v, ': Prometheus stopped, waiting 300 s')
    time.sleep(300)
    messages = received(work, 'person')
    rings = [m for m in messages if str(m.get('priority')) == '2']
    quiet = [m for m in messages if str(m.get('priority')) == '0']
    servers = {BOX[case] for case, probe in PROBES.items() if probe[2] == NA and probe[3] == RING}
    heard_chat = {a['labels'].get('instance') for a in chat(work) if a['labels'].get('alertname') == NA}
    wanted_chat = {probe[1] for probe in PROBES.values() if probe[0] == 'local-probes'}
    table = ['  rings %d (servers on the list %d), quiet messages %d, addresses in our chat %d of %d'
             % (len(rings), len(servers), len(quiet), len(heard_chat & wanted_chat), len(wanted_chat))]
    if len(rings) != len(servers): bad.append('%d rings for %d servers' % (len(rings), len(servers)))
    if len(quiet) != 1: bad.append('%d quiet messages, wanted 1' % len(quiet))
    if wanted_chat - heard_chat: bad.append('our chat did not hear of %d addresses' % len(wanted_chat - heard_chat))
    results[v] = (bad, table)

def bad_name(v, base, results):
    """compose must refuse a contacts file that is not there, and accept the one that is (so the refusal means something)."""
    work = os.path.join(base, v)
    os.makedirs(work, exist_ok=True)
    text = prepare('person-on', work, 'on', 'new')
    text = '\n'.join(l for l in text.splitlines() if 'container_name:' not in l) + '\n'
    H.write(work + '/docker-compose.yml', text)
    args = H.DOCKER + ['compose', '-p', TAG + '-badname', '--project-directory', work, '-f', work + '/docker-compose.yml', '--env-file', work + '/proof.env']
    bad, first = [], ''

    def container():
        return subprocess.run(args + ['ps', '-a', '-q', 'grafana'], capture_output=True, text=True, env=clean_env()).stdout.strip()

    try:
        for line, must_work in ((CONTACTS_LINE, True), ('DUTY_PERSON_CONTACTS=./grafana/duty-person/no-such-file.yaml\n', False)):
            H.write(work + '/proof.env', line)
            p = subprocess.run(args + ['create', '--force-recreate', 'grafana'], capture_output=True, text=True, env=clean_env())
            if must_work and p.returncode: bad.append('compose refused the real file: ' + p.stderr[-400:])
            if not must_work and not p.returncode: bad.append('compose accepted a contacts file that is not there')
            if must_work:
                first = container()
            elif not first or container() != first:
                bad.append('the refused run did not leave the container that was there')
    finally:
        subprocess.run(args + ['down', '-v'], capture_output=True, env=clean_env())
    results[v] = (bad, [])

def watcher(v, base, results):
    change = VARIANTS[v][0]
    work = os.path.join(base, v)
    for folder in ('watch-observability', 'watch-status'):
        shutil.copytree(os.path.join(REPO, folder), os.path.join(work, folder))
    if change:
        script = os.path.join(work, WATCH)
        with open(script) as f:
            text = f.read()
        H.write(script, H.cut(text, change[0], change[1]), 0o755)
    p = subprocess.run(['bash', work + '/watch-observability/test/test.sh'], capture_output=True, text=True, timeout=600)
    out = p.stdout + p.stderr
    lines = out.strip().splitlines()
    last = lines[-1] if lines else ''
    if p.returncode or not last.endswith(', 0 failed'):
        bad = [l for l in lines if l.startswith('FAIL')] or ['the tests did not finish: ' + out[-400:]]
    else:
        bad = []
    results[v] = (bad, ['  ' + last])

INSTALL_STEPS = r'''
set -e
mkdir -p /stub /etc/watch-observability /etc/systemd/system
for t in systemctl curl jq; do printf '#!/bin/sh\nexit 0\n' > /stub/$t; chmod 755 /stub/$t; done
export PATH=/stub:$PATH
cd /w
echo http://127.0.0.1/hook > /etc/watch-observability/webhook-url
D=/etc/systemd/system/watch-observability.service.d/duty-person.conf
say() { if [ -e $D ]; then echo "STATE $1 asks=$(grep -c /etc/watch-observability/duty-person- $D)"; else echo "STATE $1 asks=0"; fi; }
bash install.sh >/dev/null; say empty
echo "MODES $(stat -c %a /etc/watch-observability/duty-person-to /etc/watch-observability/duty-person-sender | tr '\n' ' ')"
echo FAKE > /etc/watch-observability/duty-person-to
bash install.sh >/dev/null; say one
echo FAKE > /etc/watch-observability/duty-person-sender
bash install.sh >/dev/null; say both
: > /etc/watch-observability/duty-person-to
bash install.sh >/dev/null; say emptied
'''

def install_check(v, base, results):
    change = VARIANTS[v][0]
    work = os.path.join(base, v)
    shutil.copytree(os.path.join(REPO, 'watch-observability'), work)
    if change:
        with open(work + '/install.sh') as f:
            text = f.read()
        H.write(work + '/install.sh', H.cut(text, change[0], change[1]))
    readable(work)
    p = subprocess.run(H.DOCKER + ['run', '--rm', '--network', 'none', '--label', TAG, '-v', work + ':/w:ro', PY_IMAGE, 'bash', '-c', INSTALL_STEPS],
                       capture_output=True, text=True, timeout=600)
    got = dict(l.split()[1:3] for l in p.stdout.splitlines() if l.startswith('STATE '))
    bad = []
    if p.returncode or len(got) != 4:
        bad = ['install.sh did not finish: ' + (p.stdout + p.stderr)[-500:]]
    else:
        if got['empty'] != 'asks=0': bad.append('empty files: the unit already asks for them')
        if got['one'] != 'asks=0': bad.append('one file: the unit already asks for them')
        if got['both'] != 'asks=2': bad.append('both files: the unit does not ask for both')
        if got['emptied'] != 'asks=0': bad.append('emptied: the unit still asks for them')
        if 'MODES 600 600' not in p.stdout: bad.append('the two files are not 0600')
    results[v] = (bad, [])

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--only'); ap.add_argument('--batch', type=int, default=5); ap.add_argument('--keep', action='store_true')
    a = ap.parse_args()
    names = a.only.split(',') if a.only else list(VARIANTS)
    if any(n not in VARIANTS for n in names): raise SystemExit('unknown variant; known: ' + ', '.join(VARIANTS))
    in_docker = [v for v in names if VARIANTS[v][3] != 'watcher']
    if in_docker:
        if subprocess.run(['docker', 'info'], capture_output=True).returncode: H.DOCKER[:0] = ['sudo', '-n']
        H.d('info', '--format', '{{.ServerVersion}}')
    base = tempfile.mkdtemp(prefix=TAG + '-'); os.chmod(base, 0o755)
    net, results = TAG + '-net', {}
    print('repo', REPO, '| work', base)
    try:
        for v in [v for v in names if VARIANTS[v][3] == 'watcher']:
            watcher(v, base, results)
        normal = [v for v in names if VARIANTS[v][3] in ('normal', 'blind')]
        for n in range(0, len(normal), a.batch):
            top = os.path.join(base, str(n))
            os.makedirs(top); os.chmod(top, 0o755)
            run_batch(normal[n:n + a.batch], top, net, results)
        for v in [v for v in names if VARIANTS[v][3] == 'lost']:
            top = os.path.join(base, v + '-run')
            os.makedirs(top); os.chmod(top, 0o755)
            lost_probes(v, top, net, results)
        for v in [v for v in names if VARIANTS[v][3] in ('switch', 'back')]:
            top = os.path.join(base, v + '-run')
            os.makedirs(top); os.chmod(top, 0o755)
            phases(v, top, net, results)
        for v in [v for v in names if VARIANTS[v][3] == 'badname']:
            bad_name(v, base, results)
        for v in [v for v in names if VARIANTS[v][3] == 'install']:
            install_check(v, base, results)
    finally:
        if in_docker: H.clean(net)
        if not a.keep: shutil.rmtree(base, ignore_errors=True)
    for v in NOT_RUN:
        results.pop(v, None)
    wrong = 0
    for v in VARIANTS:
        if v not in results:
            print('\nNOT RUN  ' + v + (' (%s)' % NOT_RUN[v] if v in NOT_RUN else '')); continue
        bad, table = results[v]
        must = VARIANTS[v][4]
        if must is None:
            ok, word = not bad, 'GREEN' if not bad else 'RED (wanted green)'
        else:
            ok = any(must in b for b in bad)
            word = 'RED, as it must be' if ok else 'NOT RED FOR "%s" (the switch-off proves nothing)' % must
        wrong += not ok
        print('\n%s  %s: %s' % ('ok  ' if ok else 'FAIL', v, word))
        if v in ('person-on', 'lost-probes', 'off-grouping', 'watcher'): print('\n'.join(table))
        for b in bad[:12]: print('   -', b)
        if len(bad) > 12: print('   - and %d more' % (len(bad) - 12))
    print('\n%d of %d variants run, %d wrong' % (len(results), len(VARIANTS), wrong))
    sys.exit(1 if wrong or len(results) < len(VARIANTS) else 0)

if __name__ == '__main__':
    main()
