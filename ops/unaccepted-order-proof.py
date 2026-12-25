#!/usr/bin/env python3
"""Proof of the unaccepted-order alert (T-1224) without ringing anyone. Needs Docker with the compose plugin, openssl, and
this repo's git history (a real clone: the way-back variant reads the files from before this change).

Each variant gets its OWN throwaway Loki (the rule counts every Eat Me line, so variants must not see each other's lines),
a throwaway Grafana (image, environment, start command and mounts as docker-compose.yml gives them), a stand-in for
Pushover AT ITS REAL NAME (api.pushover.net, certificate made here), a receiver in place of our alert chat, and the stack's
own alert-sink, on its own Docker network with NO ROUTE OUT. Made-up lines in the exact text seen in the central log.
What counts is what the stand-ins RECEIVED, never Grafana's word.

  one          one "Placed -> Ending" line for Eat Me: one ring with the agreed text
  two-apart    two identical lines 2 minutes apart: two rings, the second while the first alert is still open
  three        three identical lines within one minute: three rings
  same-ms      two identical lines with the SAME millisecond time stamp (only observed_timestamp differs): two rings
  quiet-30     one line, then 30 quiet minutes: one ring, no repeat, no "over"
  none         "PendingPayment -> Ending", a kitchen-rejected order's line, and another live restaurant's line: nobody
  dev          a test box line: our own alert chat, marked TEST; never the person
  lost-loki    one line, then Loki stops: our own chat hears that the rule fails; the person gets nothing more
  person-off   no line in .env: Pushover gets nothing, alert-sink logs one line without the text
  no-files     the line in .env, no key file: Grafana starts, the log says NOT REACHED, Pushover accepts nothing
  way-back     README "Way back" on the same data: the rule and both contact point entries are gone
  off-*        one protection removed; must be RED, and red for the stated case

As in held-order-email-proof.py, whose helpers do it: no line is pushed until Grafana's log says it applied the routing
from the files. Every variant that pushes prints that time and the time of its first push, and is RED where it is not
shown (way-back pushes nothing). There is no mail catcher here, so nothing is said about mail. Each variant's Grafana log
and what the stand-ins received are written to the --save folder. The switch-off that proves the check itself is
off-routing-wait, in that script.

The kit (run.sh) starts this inside rootless Docker's network namespace on build1: it reaches containers by address.
usage: unaccepted-order-proof.py [--only v1,v2] [--parallel N] [--keep] [--save DIR]
Exit 0 only when every variant was run and behaved as wanted. A variant that was not run is listed as NOT RUN.
"""
import argparse, concurrent.futures, importlib.util, json, os, shutil, subprocess, sys, tempfile, threading, time

def load(name, file):
    spec = importlib.util.spec_from_file_location(name, os.path.join(os.path.dirname(os.path.abspath(__file__)), file))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

H = load('held', 'held-order-email-proof.py')   # docker, http, cut helpers
D = load('person', 'duty-person-proof.py')      # stand-ins (chat, Pushover, alert-sink) and the compose-made Grafana
D.H = H                                         # one docker command list and one set of helpers for both
REPO = H.REPO
TAG = H.TAG = D.TAG = 't1224-unacc'
ALERTING = 'grafana/provisioning/alerting/'
RULE = ALERTING + 'local-restaurant-order-alerts.yaml'
LIVE = ALERTING + 'local-live-alerts.yaml'
NOTSET = ALERTING + 'local-restaurant-person.yaml'
PUSH = 'grafana/restaurant-person/pushover.yaml'
WAYBACK = 'ops/unaccepted-order-way-back.yaml'
COMPOSE = 'docker-compose.yml'
PATCHED = (RULE, LIVE, NOTSET, PUSH, WAYBACK, COMPOSE)
TITLE = 'Local order not accepted by the restaurant'
CONTACTS_LINE = 'RESTAURANT_PERSON_CONTACTS=./grafana/restaurant-person/pushover.yaml\n'
# The agreed text (Mai, 24 Dec 07:25 and 09:45). Every sentence must reach the phone as written.
SAY = ["Eat Me didn't accept an order and it was cancelled. Ring them now: is the kitchen tablet signed in?",
       'Open Orders on the kitchen screen: the newest one marked Cancelled is it.']
PRINT = threading.Lock()
SENT = threading.local()   # .first: when this variant's thread pushed its first line

def say(*a):
    with PRINT: print(*a, flush=True)

# ---------------------------------------------------------------- the made-up lines (text as the central log shows it)
PLACED = '({t}) [[redacted]] Scheduled cancel applied, Placed -> Ending'
UNPAID = '({t}) [[redacted]] Scheduled cancel applied, PendingPayment -> Ending'
REJECTED = '({t}) [[redacted]] Placed -> Ending, publishing notification'   # the kitchen's own way (ChangeOrderStatus)
SKIPPED = '({t}) [[redacted]] Skipping scheduled cancellation; the order left PendingPayment (Placed) after its payment check'
EATME = ('prod', 'eatme')
OTHER = ('prod', 'rjb')            # another live restaurant
DEV = ('dev', 'eatmeimfamous')     # dev1's Eat Me

def push(loki, lines):
    """lines: (text, (env, tenant), age in ms, extra ns for observed_timestamp). ONE request, oldest first."""
    now_ms = time.time_ns() // 10**6
    attr = lambda k, val: {'key': k, 'value': {'stringValue': val}}
    resources = []
    for text, (env, tenant), age_ms, extra in sorted(lines, key=lambda l: -l[2]):
        ts = (now_ms - age_ms) * 10**6                     # whole milliseconds, as the Hub's lines are
        res = [attr('service.name', 'merchant'), attr('deployment.environment.name', env), attr('service.namespace', 'external'),
               attr('service.tenant.name', tenant)]
        rec = {'timeUnixNano': str(ts), 'observedTimeUnixNano': str(ts + 400000 + extra), 'severityNumber': 9,
               'severityText': 'Information', 'body': {'stringValue': text},
               'attributes': [attr('scope_name', 'G1.Merchant.Hub.Domains.Orders.Services.OrderStateService')]}
        resources.append({'resource': {'attributes': res}, 'scopeLogs': [{'scope': {'name': 'OrderStateService'}, 'logRecords': [rec]}]})
    SENT.first = getattr(SENT, 'first', None) or time.time()
    H.http('http://%s:3100/otlp/v1/logs' % loki, json.dumps({'resourceLogs': resources}).encode(), {'Content-Type': 'application/json'})

def placed(where=EATME, age_ms=0, extra=0, t=7): return (PLACED.format(t=t), where, age_ms, extra)

# ---------------------------------------------------------------- the switch-offs (each in a copy of the files)
def cut(f, path, old, new=''): f[path] = H.cut(f[path], old, new)
def off_query_label(f):
    cut(f, RULE, 'service_tenant_name, cancelled_at) (', 'service_tenant_name) (')
def off_group_label(f):
    cut(f, LIVE, "          - ['service_tenant_name', '=', 'eatme']\n        group_by: ['alertname', 'cancelled_at']",
        "          - ['service_tenant_name', '=', 'eatme']\n        group_by: ['alertname']")
def off_observed(f):
    cut(f, RULE, '{{ if .observed_timestamp }}{{ .observed_timestamp }}{{ else }}{{ __timestamp__ | unixEpochNanos }}{{ end }}',
        '{{ __timestamp__ | unixEpochNanos }}')
def off_match_short(f): cut(f, RULE, '|= `Scheduled cancel applied, Placed -> Ending`', '|= `Scheduled cancel applied`')
def off_tenant_query(f): cut(f, RULE, '| deployment_environment_name="dev" or service_tenant_name="eatme" ')
def off_tenant_route(f):
    cut(f, LIVE, "          - ['team', '=', 'restaurant-orders']\n          - ['service_tenant_name', '=', 'eatme']\n",
        "          - ['team', '=', 'restaurant-orders']\n")
def off_repeat(f):
    cut(f, LIVE, "group_by: ['alertname', 'cancelled_at']\n        group_wait: 30s\n        group_interval: 5m\n        repeat_interval: 4h",
        "group_by: ['alertname', 'cancelled_at']\n        group_wait: 30s\n        group_interval: 1m\n        repeat_interval: 2m")
def off_resolve(f):
    cut(f, PUSH, '        disableResolveMessage: true\n', '        disableResolveMessage: false\n')
def off_stand_in(f):
    f[LIVE] = H.cut_block(f[LIVE], '  # THE RESTAURANT PERSON (T-1224;', 'policies:\n')
def off_way_back(f): f[WAYBACK] = H.cut(f[WAYBACK], 'deleteRules:', 'ignored:').split('ignored:')[0]

# name: (switch-off, settings, scenario, words a switch-off must be red with)
VARIANTS = {
    'quiet-30':          (None,             'on',      'quiet',  None),
    'off-repeat':        (off_repeat,       'on',      'quiet',  'quiet-30: a repeat or an "over" message reached the person'),
    'off-resolve':       (off_resolve,      'on',      'quiet',  'quiet-30: a repeat or an "over" message reached the person'),
    'one':               (None,             'on',      'one',    None),
    'two-apart':         (None,             'on',      'two',    None),
    'three':             (None,             'on',      'three',  None),
    'same-ms':           (None,             'on',      'samems', None),
    'none':              (None,             'on',      'none',   None),
    'dev':               (None,             'on',      'dev',    None),
    'lost-loki':         (None,             'on',      'lost',   None),
    'person-off':        (None,             'off',     'one',    None),
    'no-files':          (None,             'nofiles', 'one',    None),
    'way-back':          (None,             'on',      'back',   None),
    'off-query-label':   (off_query_label,  'on',      'three',  'three: the person got 1 message(s), wanted 3'),
    'off-group-label':   (off_group_label,  'on',      'three',  'three: the person got 1 message(s), wanted 3'),
    'off-observed':      (off_observed,     'on',      'samems', 'same-ms: the person got 1 message(s), wanted 2'),
    'off-match-short':   (off_match_short,  'on',      'none',   'none: the person got 1 message(s), wanted 0'),
    'off-tenant-query':  (off_tenant_query, 'on',      'none',   'none: our chat heard of another restaurant'),
    'off-tenant-route':  (off_tenant_route, 'on',      'lost',   'lost-loki: the person was told of the failing rule'),
    'off-stand-in':      (off_stand_in,     'off',     'one',    'grafana did not start: the routes are refused'),
    'off-way-back-file': (off_way_back,     'on',      'back',   'still there'),
}

# ---------------------------------------------------------------- one variant's containers
def net_of(v): return '%s-net-%s' % (TAG, v)

def read(path):
    with open(os.path.join(REPO, path)) as f: return f.read()

def before_rev():
    return H.run(['git', '-C', REPO, 'log', '--diff-filter=A', '--format=%H', '--', RULE]).split()[-1] + '^'

def prepare(v, work, settings, files):
    """A copy of the stack's files for one variant. Returns the compose text."""
    shutil.rmtree(work + '/grafana', ignore_errors=True)
    shutil.copytree(os.path.join(REPO, 'grafana'), work + '/grafana', ignore=shutil.ignore_patterns('secrets'))
    for p in (RULE, LIVE, NOTSET, PUSH):
        H.write(os.path.join(work, p), files[p])
    secrets = work + '/grafana/provisioning/secrets'
    H.write(secrets + '/local-live-alerts-webhook-url', 'http://chat:8080/cgi-bin/alert')
    H.write(secrets + '/duty-person-sender', D.SENDER_VALUE + '\n')     # shared sender; the duty person stays OFF (no .env line)
    H.write(secrets + '/duty-person-to', D.USER_VALUE + '\n')
    if settings != 'nofiles':
        H.write(secrets + '/restaurant-person-to', D.USER_VALUE + '\n')
    H.write(work + '/proof.env', CONTACTS_LINE if settings in ('on', 'nofiles') else '')
    for name in ('duty-person', 'restaurant-person', 'alert'):
        H.write(work + '/alert-sink/cgi-bin/' + name, read('alert-sink/www/cgi-bin/' + name))
    D.readable(work + '/grafana')
    D.readable(work + '/alert-sink')
    return files[COMPOSE]

def start_loki(v, work, net):
    H.write(work + '/loki-config.yaml', read('loki-config.yaml'))
    if H.d('network', 'inspect', net, '--format', '{{.Internal}}') != 'true': raise SystemExit('NOT RUN: the network is not internal')
    name = D.name_of(v, 'loki')
    H.d('run', '-d', '--name', name, '--network', net, '--network-alias', 'loki', '--label', TAG, '--memory', '512m',
        '--tmpfs', '/tmp/loki:rw,mode=1777,size=200m', '-v', work + '/loki-config.yaml:/etc/loki/local-config.yaml:ro',
        H.LOKI_IMAGE, '-config.file=/etc/loki/local-config.yaml')
    address = H.ip(name, net)
    for _ in range(90):
        try:
            if H.http('http://%s:3100/ready' % address, timeout=3)[0] == 200: return address
        except Exception:
            pass
        time.sleep(2)
    raise RuntimeError('loki never became ready')

def up_variant(v, base, settings, files, volume=None):
    work, net = os.path.join(base, v), net_of(v)
    os.makedirs(work, exist_ok=True); os.chmod(work, 0o755)
    H.d('network', 'create', '--internal', '--label', TAG, net)
    loki = start_loki(v, work, net)
    text = prepare(v, work, settings, files)          # first, as duty-person-proof.py does: alert-sink mounts its folder
    D.start_grafana(v, work, net, text, D.start_stand_ins(v, work, net), volume)
    return work, net, loki

def remove_variant(v):
    ids = subprocess.run(H.DOCKER + ['ps', '-aq', '--filter', 'name=^/?%s-%s-' % (TAG, v)], capture_output=True, text=True).stdout.split()
    if ids: subprocess.run(H.DOCKER + ['rm', '-f', '-v'] + ids, capture_output=True)
    subprocess.run(H.DOCKER + ['network', 'rm', net_of(v)], capture_output=True)

def clean_all():
    ids = subprocess.run(H.DOCKER + ['ps', '-aq', '--filter', 'label=' + TAG], capture_output=True, text=True).stdout.split()
    if ids: subprocess.run(H.DOCKER + ['rm', '-f', '-v'] + ids, capture_output=True)
    for kind in ('network', 'volume'):
        left = subprocess.run(H.DOCKER + [kind, 'ls', '-q', '--filter', 'label=' + TAG], capture_output=True, text=True).stdout.split()
        if left: subprocess.run(H.DOCKER + [kind, 'rm', '-f' if kind == 'volume' else '--'] + left, capture_output=True)

# ---------------------------------------------------------------- what arrived
def person(work):
    """Every post the Pushover stand-in received for the RESTAURANT person (by its title), accepted or not."""
    return [m for m in D.received(work, 'person') if 'did not accept' in m.get('title', '')]

def chat_ours(work):
    """Alert entries our chat received for this rule's team, firing or not."""
    return [a for post in D.received(work, 'chat') for a in post.get('alerts', []) if a.get('labels', {}).get('team') == 'restaurant-orders']

def firing_now(v, net):
    """Instances of the rule that Grafana holds as firing right now."""
    for g in D.api(v, net, '/api/prometheus/grafana/api/v1/rules')['data']['groups']:
        for r in g['rules']:
            if r['name'] == TITLE:
                return sum(1 for a in r.get('alerts') or [] if a.get('state', '').lower().startswith('alerting'))
    return -1

def rule_health(v, net):
    for g in D.api(v, net, '/api/prometheus/grafana/api/v1/rules')['data']['groups']:
        for r in g['rules']:
            if r['name'] == TITLE: return r.get('health') or 'ok'
    return None

def starved(v):
    p = subprocess.run(H.DOCKER + ['inspect', D.name_of(v, 'grafana'), '--format', '{{.State.OOMKilled}}'], capture_output=True, text=True)
    return p.stdout.strip() == 'true'

def not_up(v, why):
    """A Grafana that did not come up. Only one that stopped because it refused the routes is a result (off-stand-in needs
    it); slow (still running, silent), killed for memory or stopped for any other reason says nothing either way: NOT RUN, as
    #19's duty-person-proof.py decides it. The whole log is read: Grafana does not name the missing contact point."""
    if H.running(D.name_of(v, 'grafana')): return ['NOT RUN: Grafana did not answer in 600 s (a slow box)']
    if starved(v): return ['NOT RUN: Grafana was killed for memory']
    log = D.said(D.name_of(v, 'grafana'))
    if 'alerting.notifications.routes.invalidFormat' in log:
        return ['grafana did not start: the routes are refused %s: %s' % (why, log[-600:])]
    return ['NOT RUN: grafana did not start %s, for another reason: %s' % (why, log[-600:])]

def count(bad, case, got, want):
    if len(got) != want: bad.append('%s: the person got %d message(s), wanted %d' % (case, len(got), want))

def check_text(bad, case, msgs):
    for m in msgs:
        text = m.get('message', '')
        for s in SAY:
            if s not in text: bad.append('%s: the message does not say %r' % (case, s[:50]))
        if str(m.get('priority')) != '2': bad.append('%s: priority %s, wanted 2 (rings)' % (case, m.get('priority')))
        if not m.get('accepted'): bad.append('%s: Pushover refused the message (wrong key or sender)' % case)
        if 'Scheduled cancel' in text or 'redacted' in text: bad.append('%s: the log line is in the message' % case)

# ---------------------------------------------------------------- the scenarios
def scenario(v, work, net, loki, settings):
    """Pushes the scenario's lines over time and returns the failures."""
    kind = VARIANTS[v][2]
    bad = []
    if kind == 'one':
        push(loki, [placed()])
        time.sleep(210)
        got = person(work)
        if settings == 'on':
            count(bad, 'one', got, 1); check_text(bad, 'one', got)
        elif settings == 'off':
            if got: bad.append('person-off: %d message(s) reached Pushover while the person is not set up' % len(got))
            sink = D.said(D.name_of(v, 'sink'))
            if 'an alert was due to the restaurant person' not in sink: bad.append('person-off: alert-sink did not log the person copy')
            if 'Eat Me' in sink or 'Scheduled cancel' in sink: bad.append("person-off: alert text in alert-sink's log")
        else:
            if not got: bad.append('no-files: nothing was even tried: the person route is not there')
            if any(m.get('accepted') for m in got): bad.append('no-files: Pushover accepted a message without the key file')
    elif kind == 'two':
        push(loki, [placed()])
        time.sleep(150)
        count(bad, 'two-apart (after the first)', person(work), 1)
        if firing_now(v, net) != 1: bad.append('two-apart: the first alert is not open when the second order comes')
        push(loki, [placed()])                 # the same text, the same thread number
        time.sleep(210)
        got = person(work)
        count(bad, 'two-apart', got, 2); check_text(bad, 'two-apart', got)
        if firing_now(v, net) != 2: bad.append('two-apart: not two alerts open at the end')
    elif kind == 'three':
        push(loki, [placed(age_ms=0), placed(age_ms=20000), placed(age_ms=40000)])
        time.sleep(210)
        got = person(work)
        count(bad, 'three', got, 3); check_text(bad, 'three', got)
    elif kind == 'samems':
        push(loki, [placed(age_ms=0, extra=0), placed(age_ms=0, extra=469900)])
        time.sleep(210)
        got = person(work)
        count(bad, 'same-ms', got, 2); check_text(bad, 'same-ms', got)
    elif kind == 'quiet':
        push(loki, [placed()])
        time.sleep(210)
        count(bad, 'quiet-30 (first)', person(work), 1)
        time.sleep(1800)
        got = person(work)
        if len(got) > 1: bad.append('quiet-30: a repeat or an "over" message reached the person (%d messages)' % len(got))
        if not got: bad.append('quiet-30: the person was never told')
        if chat_ours(work): bad.append('quiet-30: our chat heard of an Eat Me order')
    elif kind == 'none':
        push(loki, [(UNPAID.format(t=7), EATME, 0, 0), (REJECTED.format(t=9), EATME, 0, 0), (SKIPPED.format(t=7), EATME, 0, 0),
                    placed(where=OTHER)])
        time.sleep(210)
        count(bad, 'none', person(work), 0)
        if chat_ours(work): bad.append('none: our chat heard of another restaurant or of a line that is not an unaccepted order')
    elif kind == 'dev':
        push(loki, [placed(where=DEV)])
        time.sleep(210)
        count(bad, 'dev', person(work), 0)
        ours = [a for a in chat_ours(work) if a.get('status') == 'firing']
        if len(ours) != 1: bad.append('dev: our chat got %d firing test alert(s), wanted 1' % len(ours))
        elif ours[0]['labels'].get('env') != 'test' or not ours[0].get('annotations', {}).get('summary', '').startswith('TEST box'):
            bad.append('dev: the test alert is not marked TEST')
    elif kind == 'lost':
        # 150 s short of the 10 minute window, as in held-order-email-proof.py: the person is told at once, the line leaves
        # the window, and only then Loki stops. The failing rule must reach our chat and never the person.
        push(loki, [placed(age_ms=(600 - 150) * 1000)])
        time.sleep(420)
        before = len(person(work))
        if before != 1: bad.append('lost-loki: the person got %d message(s) before Loki stopped, wanted 1' % before)
        H.d('stop', D.name_of(v, 'loki'))
        time.sleep(360)
        if len(person(work)) > before: bad.append('lost-loki: the person was told of the failing rule')
        failing = [a for a in chat_ours(work) if a.get('status') == 'firing' and not a['labels'].get('cancelled_at')]
        if not failing: bad.append('lost-loki: our chat did not hear that the rule fails')
    return bad

def way_back(v, base, files):
    """README "Way back" on the same data."""
    volume = '%s-data-%s' % (TAG, v)
    H.d('volume', 'create', '--label', TAG, volume)
    work, net, _ = up_variant(v, base, 'on', files, volume)
    if not D.wait_up(v, net): return not_up(v, 'with the new files')
    time.sleep(20)
    types = sorted(c['type'] for c in D.api(v, net, '/api/v1/provisioning/contact-points') if c['name'] == 'restaurant-person')
    if rule_health(v, net) is None or types != ['pushover', 'webhook']:
        return ['nothing to take back: the new files were not loaded (contact point %s)' % types]
    H.write(os.path.join(D.KEPT[0], v, 'grafana-before-back.log'), H.logs(D.name_of(v, 'grafana')))
    H.d('rm', '-f', D.name_of(v, 'grafana'))
    rev = before_rev()
    alerting = work + '/' + ALERTING
    shutil.rmtree(alerting); os.makedirs(alerting)
    for path in H.run(['git', '-C', REPO, 'ls-tree', '--name-only', rev, ALERTING]).split():
        H.write(os.path.join(work, path), H.run(['git', '-C', REPO, 'show', '%s:%s' % (rev, path)]) + '\n')
    H.write(alerting + os.path.basename(WAYBACK), files[WAYBACK])
    H.write(work + '/proof.env', '')
    D.readable(work + '/grafana')
    old_compose = H.run(['git', '-C', REPO, 'show', '%s:%s' % (rev, COMPOSE)]) + '\n'
    hosts = {'chat': H.ip(D.name_of(v, 'fake'), net), 'api.pushover.net': H.ip(D.name_of(v, 'fake'), net),
             'alert-sink': H.ip(D.name_of(v, 'sink'), net)}
    D.start_grafana(v, work, net, old_compose, hosts, volume)
    if not D.wait_up(v, net): return not_up(v, 'on the way back')
    time.sleep(20)
    bad = []
    if rule_health(v, net) is not None: bad.append('the unaccepted-order rule is still there')
    left = [c['uid'] for c in D.api(v, net, '/api/v1/provisioning/contact-points') if c['name'] == 'restaurant-person']
    if left: bad.append('restaurant-person contact point entries still there: %s' % left)
    names = {c['name'] for c in D.api(v, net, '/api/v1/provisioning/contact-points')}
    if 'local-duty-person-ring' not in names: bad.append('the duty person went with it')
    if D.api(v, net, '/api/v1/provisioning/policies').get('receiver') != 'local-platform-lead': bad.append('top route is not our chat')
    return bad

def run_variant(v, base):
    change, settings, kind, _ = VARIANTS[v]
    files = {p: read(p) for p in PATCHED}
    try:
        if change: change(files)
        if kind == 'back':
            return way_back(v, base, files)
        work, net, loki = up_variant(v, base, settings, files)
        if not D.wait_up(v, net):
            return not_up(v, '')
        say(v, 'grafana', subprocess.run(H.DOCKER + ['exec', D.name_of(v, 'grafana'), 'grafana', 'server', '-v'],
                                         capture_output=True, text=True).stdout.strip())
        bad = []
        log = D.said(D.name_of(v, 'grafana'))
        word = {'on': 'restaurant person: ON', 'off': 'restaurant person: OFF', 'nofiles': 'restaurant person: NOT REACHED'}[settings]
        if word not in log: bad.append('the log does not say "%s"' % word)
        if 'duty person: OFF' not in log: bad.append('the duty person is not OFF in this proof')
        if rule_health(v, net) is None: bad.append('the rule is not loaded')
        types = sorted(c['type'] for c in D.api(v, net, '/api/v1/provisioning/contact-points') if c['name'] == 'restaurant-person')
        if types != (['pushover', 'webhook'] if settings in ('on', 'nofiles') else ['webhook']):
            bad.append('the restaurant-person contact point has %s' % types)
        if D.api(v, net, '/api/v1/provisioning/policies').get('receiver') != 'local-platform-lead': bad.append('top route is not our chat')
        since = D.routed(v)
        say(v, ': up, scenario', kind)
        SENT.first = None
        bad += scenario(v, work, net, loki, settings)
        line, why = H.routing_shown(since, SENT.first)
        D.SHOWN[v] = (line, why)
        say(v + ':', line)
        if not H.running(D.name_of(v, 'grafana')):   # its counts say nothing about the files
            return ['NOT RUN: Grafana stopped during the scenario (%s)' % ('killed for memory' if starved(v) else 'not for memory')]
        if kind not in ('lost',) and rule_health(v, net) == 'error': bad.append('the rule is in error')
        return bad
    except SystemExit as e:
        return ['NOT RUN: %s' % e]
    except Exception as e:   # a step that broke is never a red row
        return ['NOT RUN: %s: %s' % (type(e).__name__, str(e)[:300])]
    finally:
        D.keep_run(v, os.path.join(base, v))   # before its containers go
        remove_variant(v)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--only'); ap.add_argument('--parallel', type=int, default=6); ap.add_argument('--keep', action='store_true')
    ap.add_argument('--save')
    a = ap.parse_args()
    names = a.only.split(',') if a.only else list(VARIANTS)
    if any(n not in VARIANTS for n in names): raise SystemExit('unknown variant; known: ' + ', '.join(VARIANTS))
    if subprocess.run(['docker', 'info'], capture_output=True).returncode: H.DOCKER[:0] = ['sudo', '-n']
    H.d('info', '--format', '{{.ServerVersion}}')
    base = tempfile.mkdtemp(prefix=TAG + '-'); os.chmod(base, 0o755)
    D.KEPT[0] = a.save or tempfile.mkdtemp(prefix=TAG + '-kept-')
    os.makedirs(D.KEPT[0], exist_ok=True)
    say('repo', REPO, '| work', base, '| head', H.run(['git', '-C', REPO, 'rev-parse', 'HEAD']))
    say('Grafana logs and what arrived are kept in', D.KEPT[0])
    results = {}
    clean_all()
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=a.parallel) as pool:
            jobs = {pool.submit(run_variant, v, base): v for v in names}
            for job in concurrent.futures.as_completed(jobs):
                results[jobs[job]] = job.result()
                say('finished', jobs[job])
    finally:
        clean_all()
        if not a.keep: shutil.rmtree(base, ignore_errors=True)
    wrong = notrun = 0
    for v in VARIANTS:
        if v not in results:
            print('\nNOT RUN  ' + v); notrun += 1; continue
        bad = results[v]
        must = VARIANTS[v][3]
        line, why = D.SHOWN.get(v, ('', []))
        if any(b.startswith('NOT RUN') for b in bad):
            ok, word = False, 'NOT RUN (a step broke; never counted as red)'
            notrun += 1
        elif why:   # red whatever else it shows: a switch-off red for its own words too
            ok, word = False, 'RED: the routing from the files was not shown in use at the push'
            bad = why + bad
        elif must is None:
            ok, word = not bad, 'GREEN' if not bad else 'RED (wanted green)'
        else:
            ok = any(must in b for b in bad)
            word = 'RED, as it must be' if ok else 'NOT RED FOR "%s" (the switch-off proves nothing)' % must
        wrong += not ok
        print('\n%s  %s: %s' % ('ok  ' if ok else 'FAIL', v, word))
        if line: print('   ' + line)
        for b in bad[:12]: print('   -', b)
    ran = sum(1 for v in results if not any(b.startswith('NOT RUN') for b in results[v]))
    print('\n%d of %d variants run, %d wrong' % (ran, len(VARIANTS), wrong))
    sys.exit(1 if wrong or notrun or len(results) < len(VARIANTS) else 0)

if __name__ == '__main__':
    main()
