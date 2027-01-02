#!/usr/bin/env python3
"""Proof of WHEN THE DUTY PERSON IS RUNG (T-1224) without ringing or mailing anyone. Needs Docker with the compose plugin,
openssl, this repo's git history, and for the watcher's tests bash, curl, jq and python3.

For each variant it starts a THROWAWAY Grafana (image, environment, start command and mounts as docker-compose.yml gives
them), a stand-in for Pushover AT ITS REAL NAME (api.pushover.net, with a certificate made here), a receiver in place of
our alert chat and the stack's own alert-sink, next to a throwaway Prometheus that scrapes a made-up prober (relabelled as
the real one is) and a throwaway Loki with made-up log lines, on a Docker network with NO ROUTE OUT. Except in "timing",
how long a probe must be down is set to 0s, so that nobody waits 15 minutes.

  before          the files as they were before this change: what our chat got then
  person-on       set up, hours not set: who is rung and for what; our chat gets everything as before
  coop-only       only the delivery co-op is not answering: rung
  broken-query    one log query cannot be run: the chat is told (DatasourceError); the read-back and the morning check fail
  next-number     a phone number in the next-step line: refused, never sent, and the read-back fails
  quiet           lines that must ring nobody: test server, demo fleet, payout, 4 Stripe failures, one record line,
                  the text threshold, yesterday's cap
  closed          hours set, Eat Me closed now: only a paid order and the test address ring; chat hears everything
  opening         closed, then open: a fault still there rings at opening, not before
  timing          the SHIPPED delays: nothing before 15 minutes, rung after
  blind-lost      the prober stops answering: rung "cannot see", never "is down"
  blind-gone      Prometheus itself unreachable: the same
  blind-closed    the prober gone while Eat Me is closed: nobody rung
  short-blind     the SHIPPED delays: the prober gone for 8 minutes and back: nobody rung
  not-set-up      no line in .env: nothing for Pushover, alert-sink logs one line without the alert's text
  files-missing   the line in .env but no files: Grafana starts, chat as before, Pushover accepts nothing
  old-container   the new alerting files in a container made from the old docker-compose.yml: Grafana starts
  start-quiet     orders that must not ring as "never started" (healthy, searched, waiting, ended, cancelled, refunded, collected,
                  test server, another restaurant); then, in the same run, one that must
  start-story     Eat Me closed, the SHIPPED repeat: three stuck orders ring once; over; the next one rings anew; one more
                  while that is open is told at the 30 minute repeat
  switch-on       on one database: not set up, set up, taken out again
  way-back        README "Way back": the person's rules and contact points are gone
  bad-name        a name in .env with no file behind it: compose refuses
  watcher         watch-observability/test/test.sh
  install         watch-observability/install.sh in a throwaway container
  off-*           one protection removed; must be RED, and red for the stated reason
The read-back script (ops/duty-person-readback.sh) is run against person-on (must fail: no hours) and closed (must pass).

The watcher variants need no Docker. For the others, on a host whose Docker is rootless (build1), start the script inside
Docker's network namespace: it reaches containers by their addresses.

As in held-order-email-proof.py, whose helpers do it: no line is pushed, no made-up service is brought down and
Prometheus is not stopped until Grafana's log says it applied the routing from the files. Every variant that pushes,
and the others run with them in a batch, prints that time and is RED where it is not shown. way-back and the variants
without a Grafana push nothing and do not wait. There is no mail catcher here, so nothing is said about mail. Each
variant's Grafana log and what the stand-ins received are written to the --save folder. The switch-off that proves the
check itself is off-routing-wait, in that script.

usage: duty-person-proof.py [--only v1,v2] [--batch N] [--keep] [--save DIR]
Exit 0 only when every variant was run and behaved as wanted. A variant that was not run is listed as NOT RUN.
"""
import argparse, datetime, importlib.util, json, os, re, shutil, subprocess, sys, tempfile, time, zoneinfo

spec = importlib.util.spec_from_file_location('held', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'held-order-email-proof.py'))
H = importlib.util.module_from_spec(spec)
spec.loader.exec_module(H)

REPO = H.REPO
TAG = H.TAG = os.environ.get('PROOF_TAG') or 't1224-person'   # two copies side by side need two names (and two --only lists)
PY_IMAGE = os.environ.get('PY_IMAGE', 'python:3.12-slim')
PROM_IMAGE = os.environ.get('HTTPD_IMAGE', 'prom/prometheus')
ALERTING = 'grafana/provisioning/alerting/'
LIVE = ALERTING + 'local-live-alerts.yaml'
RULES = ALERTING + 'local-person-alerts.yaml'
DUTY = ALERTING + 'local-duty-person.yaml'
PUSHOVER = 'grafana/duty-person/pushover.yaml'
WAYBACK = 'ops/duty-person-way-back.yaml'
SINK = 'alert-sink/www/cgi-bin/duty-person'
COMPOSE = 'docker-compose.yml'
READBACK = 'ops/duty-person-readback.sh'
WRITER = 'ops/write-opening-hours.py'
CHECK = 'ops/duty-person-rules-check.py'
WATCH = 'watch-observability/watch-observability.sh'
PATCHED = (RULES, DUTY, PUSHOVER, WAYBACK, SINK, COMPOSE, READBACK, CHECK)
CONTACTS_LINE = 'DUTY_PERSON_CONTACTS=./grafana/duty-person/pushover.yaml\n'
HOURS_LINE = 'DUTY_PERSON_HOURS=./grafana/duty-person/opening-hours.server.yaml\n'
# Plainly fake values.
USER_VALUE, SENDER_VALUE, NEXT_VALUE = 'FAKE-USER-VALUE', 'FAKE-SENDER-VALUE', "FAKE-NEXT call whoever looks after the servers"
NUMBER_VALUE = 'FAKE-NEXT call +356 0000 1234'   # must be refused
NOT_RUN = {}   # variant -> why its result says nothing either way: a slow or starved box is never red
SHOWN = {}     # variant -> (what shows the routing from the files was in use, failures)
KEPT = ['']    # the --save folder, or a new temporary one; keep_run() writes nothing while it is empty

NA, UN = 'Local service not answering', 'Local service reports Unhealthy'
TNA, TUN = 'Local test box (dev1) service not answering', 'Local test box (dev1) service reports Unhealthy'
CHAT_STRIPE, CHAT_RECORD = 'Stripe catch-up is failing (NOC cannot ask Stripe)', 'The co-op signed record is being left out'
TEST_ADDRESS = 'http://alert-sink:8080/test-ok'
EAT = 'https://local.eatmeimfamous.com/merchant/api/health/status'
FLEET = 'https://fleet.the-local.one/api/health/status'

# name: (job, address, box, kind, the chat's alert name or None, which ring it belongs to or None)
PROBES = {
    'eat-me':           ('local-probes', EAT, 'apt2', 'merchant-hub', NA, 'down'),
    'eat-me-kitchen':   ('local-probes', 'https://local.eatmeimfamous.com/merchant/kitchen/', 'apt2', 'kitchen-screen', NA, 'down'),
    'delivery-company': ('local-probes', FLEET, 'cmt', 'dsp', NA, 'down'),
    'restaurant-coop':  ('local-probes', 'https://merchant-mt.generation.one/api/discovery/staleness', 'srv2', 'merchant-coop', NA, 'down'),
    'network-centre':   ('local-probes', 'https://noc.generation.one/health/ready', 'srv2', 'noc', NA, 'down'),
    'route-server':     ('local-probes', 'https://osrm.mt.generation.one/route/v1/driving/14.5146,35.8989;14.5016,35.9122?overview=false',
                         'osrm-mt-1', 'route-server', NA, 'down'),
    'sign-in-kitchen':  ('local-probes', 'https://apt2.the-local.one/debug/ready', 'apt2', 'front-door', NA, 'down'),
    'sign-in-fleet':    ('local-probes', 'https://fogbox-cmt.generation.one/debug/healthz', 'cmt', 'front-door', NA, 'down'),
    'test-address':     ('local-probes', TEST_ADDRESS, 'observability', 'TEST', NA, 'test'),
    'delivery-coop':    ('local-probes', 'https://dsp-mt.generation.one/api/discovery/staleness', 'srv2', 'dsp-coop', NA, 'down'),
    'search':           ('local-probes', 'https://search.the-local.one/health/ready', 'srv2', 'search', NA, None),
    'link-server':      ('local-probes', 'https://r-api.the-local.one/.well-known/apple-app-site-association', 'srv2', 'link-server', NA, None),
    'sign-in-coop':     ('local-probes', 'https://srv2.generation.one/debug/ready', 'srv2', 'front-door', NA, None),
    'other-restaurant': ('local-probes', 'https://rjb.apt4.the-local.one/merchant/api/health/status', 'apt4', 'merchant-hub', NA, None),
    'eat-me-says':      ('local-person-health', EAT, 'apt2', 'merchant-hub', None, 'unhealthy'),
    'fleet-says':       ('local-person-health', FLEET, 'cmt', 'dsp', None, 'unhealthy'),
    'eat-me-health':    ('local-health', EAT, 'apt2', 'merchant-hub', UN, None),
    'test-box':         ('dev1-probes', 'https://red-fleet.the-local.one/api/health/status', 'dev1', 'dsp', TNA, None),
    'test-box-says':    ('dev1-health', 'https://dev1a.generation.one/merchant/api/health/status', 'dev1', 'merchant-hub', TUN, None),
}

# which ring: words in the message's title
TITLES = {'down': 'ordering or delivery is down', 'unhealthy': 'orders cannot be taken or delivered', 'blind': 'cannot see whether ordering works',
          'paid': 'a paid order is not getting through', 'stripe': 'Stripe is not answering us', 'record': 'the app is refusing every card',
          'prices': 'delivery orders have stopped', 'signup': 'cannot sign up today', 'start': 'a delivery order was never started', 'test': 'TEST: nothing is wrong'}

def order(n): return '00000000-0000-4000-8000-%012d' % (122900 + n)
def day(back=0): return (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=back)).strftime('%Y-%m-%d')

PAID_NOC = ("Order %s of agent FAKEAGENT was paid (12.50 EUR, payment p1, intent pi_1) but its result hasn't reached the co-op after 0:03:00: "
            "the co-op did not answer (timeout). The NOC keeps trying (giving up at 24 hours).")
PAID_PENDING = ("Order %s: payment status for intent pi_2 still unknown 31 minutes after it reached PendingPayment (403). The order is neither "
                "placed nor cancelled; money may have been taken. A person must look.")
PAID_UNVERIFIED = ("Order %s: payment record for intent pi_3 could not be verified on resync (bad-signature). The order is held (neither placed "
                   "nor cancelled). A person must look.")
STRIPE = 'Stripe event catch-up failed listing events after evt_%d; the cursor stays there'
RECORD = 'Refusing to serve stored signedRecord (EXPIRED: past its date); omitting signedRecord from GET /api/discovery.'
PRICES = ('DSP_PLATFORM_FIXED_FEE_INVALID (7701): DSP pricing and ordering stopped because the stored platformPricing fixedFee setting is '
          'invalid or unreadable; fix the platformPricing setting to resume.')
CAP = 'COOP_SMS_DAILY_ALERT (7532): %s coop=FAKEKEY daily hard cap reached; sends are refused (count=100, hardCap=100).'
THRESHOLD = 'COOP_SMS_DAILY_ALERT (7532): %s coop=FAKEKEY daily threshold reached (count=50, threshold=50, hardCap=100).'
PAYOUT = 'PAYOUT_HELD (7306): Payout %s was held after a final gateway refusal (SYNTHETIC).'

def lines(which):
    """[(service, env, tenant, severity, age in seconds, text)]"""
    if which == 'all':
        return ([('global-noc', 'prod', None, 'Fatal', 0, PAID_NOC % order(1)),
                 ('merchant', 'prod', 'eatme', 'Fatal', 0, PAID_PENDING % order(2)),
                 ('merchant', 'prod', 'eatme', 'Fatal', 0, PAID_UNVERIFIED % order(3))]
                + [('global-noc', 'prod', None, 'Warning', 60 * k, STRIPE % k) for k in range(1, 6)]
                + [('merchant-coop', 'prod', None, 'Warning', 10, RECORD), ('merchant-coop', 'prod', None, 'Warning', 660, RECORD),
                   ('dsp', 'prod', 'localcoop', 'Fatal', 0, PRICES),
                   ('merchant-coop', 'prod', None, 'Fatal', 0, CAP % day())])
    if which == 'quiet':
        return ([('merchant', 'dev', 'dev1a', 'Fatal', 0, PAID_PENDING % order(4)),
                 ('merchant', 'prod', 'demo', 'Fatal', 0, PAID_UNVERIFIED % order(5)),
                 ('merchant-coop', 'prod', None, 'Fatal', 0, PAYOUT % order(6))]
                + [('global-noc', 'prod', None, 'Warning', 60 * k, STRIPE % k) for k in range(1, 5)]
                + [('merchant-coop', 'prod', None, 'Warning', 10, RECORD),
                   ('merchant-coop', 'prod', None, 'Fatal', 0, THRESHOLD % day()),
                   ('merchant-coop', 'prod', None, 'Fatal', 0, CAP % day(1)),
                   ('dsp', 'dev', 'dev1a', 'Fatal', 0, PRICES)])
    if which == 'opening':   # Stripe failing and the co-op record, from before now; "again" keeps them coming
        return ([('global-noc', 'prod', None, 'Warning', 60 * k, STRIPE % k) for k in range(1, 6)]
                + [('merchant-coop', 'prod', None, 'Warning', 120 * k, RECORD) for k in range(0, 9)])
    if which == 'again':
        return [('global-noc', 'prod', None, 'Warning', 0, STRIPE % 9), ('merchant-coop', 'prod', None, 'Warning', 0, RECORD)]
    if which == 'timing':
        return [('dsp', 'prod', 'localcoop', 'Fatal', 0, PRICES)]
    return []

# "Never started": the Hub's line and what answers it (texts as in G1.Merchant.Hub and G1.Dsp, 27 Dec 2026).
CHAT_START = 'An accepted order has no start at the fleet'
def hub(n, age, env='prod', tenant='eatme', text='Successfully started delivery tracking for order %s'):
    return ('merchant', env, tenant, 'Information', age, text % order(n))
def dsp(n, age, text='Lookahead scheduled for %s: searchStart=2026-01-01T00:00:00.0000000Z, reason=now'):
    return ('dsp', 'prod', 'localcoop', 'Information', age, text % order(n))
START_QUIET = [hub(20, 600), dsp(20, 601),              # healthy, the fleet's line first
               hub(21, 0),                              # accepted just now: not 5 minutes old at the first look
               hub(22, 900), dsp(22, 1320),             # old and healthy: its answer is older than the Hub's window
               hub(23, 600, env='dev'), hub(24, 600, tenant='demo'),
               hub(25, 600), dsp(25, 500, 'Merchant cancel: order %s cannot cancel in state New'),
               hub(26, 600), dsp(26, 500, 'Order %s ADMIN FORCE New -> Ended'),
               hub(27, 600), dsp(27, 500, 'Cancelled order %s due to route failure (NoRoute): [redacted]'),
               hub(28, 600), hub(28, 500, text='Refund notice r1 (12.50 EUR) applied to finished order %s: payment status set to CancelledAndRefunded'),
               hub(29, 600), hub(29, 500, text='Delivery picked up for order %s. UtcPickedup=01/01/2026 00:00:00, EtcSeconds=600'),
               hub(35, 600), dsp(35, 599, 'Order %s is Cargo, not Courier; skipping lookahead scheduling'),
               hub(36, 600), dsp(36, 500, '[x] Driver search requested for order %s')]   # restarted before it wrote its plan

ALL_DOWN = set(PROBES)
# scenario -> (which probes are down, which lines, which rings are wanted)
SCENARIOS = {
    'all':        (ALL_DOWN, 'all', {'down', 'unhealthy', 'test', 'paid', 'stripe', 'record', 'prices', 'signup'}),
    'quiet':      (set(), 'quiet', set()),
    'coop-only':  ({'delivery-coop'}, 'none', {'down'}),
    'closed':     (ALL_DOWN, 'all', {'paid', 'test'}),
    'opening':    ({'eat-me'}, 'opening', {'down', 'stripe', 'record'}),
    'timing':     ({'eat-me', 'eat-me-says'}, 'timing', {'down', 'unhealthy', 'prices'}),
    'blind-lost': (set(), 'none', {'blind'}),
    'blind-gone': (set(), 'none', {'blind'}),
    'blind-closed': (set(), 'none', set()),
    'short-blind':  (set(), 'none', set()),
}

# The stand-in: our chat on 8080, Pushover on 443 (TLS), a made-up prober on 9100.
FAKE = r'''
import email.parser, email.policy, http.server, itertools, json, os, ssl, threading, time, urllib.parse

SEQ = itertools.count(1)

def stamp():
    return '%.6f-%06d' % (time.time(), next(SEQ))

class Server(http.server.ThreadingHTTPServer):
    request_queue_size = 128
    allow_reuse_address = True
    daemon_threads = True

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
        with open('/out/chat/' + stamp(), 'wb') as f:
            f.write(self.body())
        self.answer(200, b'ok\n')
    def do_GET(self):   # the co-op's public address as the morning check reads it: a made-up signed record, a week to go
        if self.path != '/api/discovery':
            return self.answer(404, b'not here\n', 'text/plain')
        until = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() + 7 * 86400))
        self.answer(200, json.dumps({'signedRecord': {'signerKey': 'FAKE', 'expiresAt': until,
                                                      'signature': {'entries': [{'algorithm': 'FAKE', 'bytes': 'FAKE'}]}}}).encode())

class Pushover(Base):
    def do_POST(self):
        head = b'Content-Type: ' + self.headers.get('Content-Type', '').encode() + b'\r\n\r\n'
        message = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(head + self.body())
        fields = {p.get_param('name', header='content-disposition'): p.get_payload(decode=True).decode('utf-8', 'replace')
                  for p in message.iter_parts()}
        ok = self.path == '/1/messages.json' and fields.get('user') == 'FAKE-USER-VALUE' and fields.get('token') == 'FAKE-SENDER-VALUE'
        fields['accepted'] = ok
        with open('/out/person/' + stamp(), 'w') as f:
            f.write(json.dumps(fields))
        self.answer(200 if ok else 400, b'{"status":1}' if ok else b'{"status":0}')

class Prober(Base):
    def do_GET(self):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        job, target = query.get('j', [''])[0], query.get('target', [''])[0]
        state = json.load(open('/out/state.json'))
        if state['lost']:
            return self.answer(500, b'prober gone\n', 'text/plain')
        bad = job + '|' + target in state['down']
        if job.endswith('health'):
            text = 'probe_success 1\nprobe_failed_due_to_cel %d\n' % bad
        else:
            text = 'probe_success %d\n' % (not bad)
        self.answer(200, text.encode(), 'text/plain; version=0.0.4; charset=utf-8')

def serve(port, handler, tls=False):
    server = Server(('0.0.0.0', port), handler)
    if tls:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain('/certs/cert.pem', '/certs/key.pem')
        server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    threading.Thread(target=server.serve_forever, daemon=True).start()

os.makedirs('/out/chat', exist_ok=True)
os.makedirs('/out/person', exist_ok=True)
serve(8080, Chat)
serve(9100, Prober)
if os.path.exists('/certs/cert.pem'):
    serve(443, Pushover, tls=True)
while True:
    time.sleep(3600)
'''

# ---------------------------------------------------------------- the switch-offs
def cut(f, path, old, new=''): f[path] = H.cut(f[path], old, new)

def in_rule(f, uid, old, new=''):
    """Edit one rule's block of the person rules only."""
    text = f[RULES]
    at = text.index('      - uid: %s\n' % uid)
    end = min(x for x in (text.find('      - uid: ', at + 10), text.find('\ncontactPoints:', at)) if x > 0)
    f[RULES] = text[:at] + H.cut(text[at:end], old, new) + text[end:]

def off_for_down(f): in_rule(f, 'local-person-ordering-down', 'for: 15m', 'for: 3m')
def off_for_unhealthy(f): in_rule(f, 'local-person-unhealthy', 'for: 15m', 'for: 3m')
def off_for_prices(f): in_rule(f, 'local-person-prices-stopped', 'for: 15m', 'for: 3m')
def off_muted(f): in_rule(f, 'local-person-ordering-down', '          mute_time_intervals: [eat-me-closed]\n')
def off_money_env(f): in_rule(f, 'local-person-money-order', 'deployment_environment_name!="dev" | ')
def off_money_demo(f): in_rule(f, 'local-person-money-order', ' | service_tenant_name!="demo"')
def off_stripe_count(f): in_rule(f, 'local-person-money-stripe', 'params: [4]', 'params: [0]')
def off_record_window(f):
    in_rule(f, 'local-person-money-coop-record', '\n                and sum(count_over_time({service_name="merchant-coop"} |= `omitting signedRecord from GET /api/discovery` | deployment_environment_name!="dev" [5m] offset 10m))')
def off_cap_day(f): in_rule(f, 'local-person-sms-cap', ' | cap_today="yes"')
def off_cap_text(f): in_rule(f, 'local-person-sms-cap', '|= `daily hard cap reached; sends are refused`', '|= `(7532)`')
def off_blind(f): in_rule(f, 'local-person-blind', 'execErrState: Alerting', 'execErrState: KeepLast')
def off_blind_muted(f): in_rule(f, 'local-person-blind', '          mute_time_intervals: [eat-me-closed]\n')
def off_for_blind(f): in_rule(f, 'local-person-blind', 'for: 15m', 'for: 3m')
def off_delivery_coop(f): in_rule(f, 'local-person-ordering-down', r'|dsp-mt\.generation\.one')
def broken_query(f):
    for uid in ('local-person-money-order', 'local-chat-check-money-order'):
        in_rule(f, uid, 'count_over_time(', 'count_over_time_broken(')
def off_check(f):
    broken_query(f); in_rule(f, 'local-chat-check-money-order', 'execErrState: Error', 'execErrState: KeepLast')
def off_money_muted(f):
    in_rule(f, 'local-person-money-order', '          repeat_interval: 4h\n', '          repeat_interval: 4h\n          mute_time_intervals: [eat-me-closed]\n')
def off_next_guard(f):
    f[COMPOSE] = H.cut_block(f[COMPOSE], "        elif printf '%s' \"$$next\"", '        fi\n        export DUTY_PERSON_NEXT')
def off_readback_query(f):
    broken_query(f); cut(f, READBACK, 'python3 ops/duty-person-rules-check.py --log-hours 0 ||', 'true ||')
def off_morning_count(f): cut(f, CHECK, 'WANTED = 10\n', 'WANTED = 0\n')
START = 'local-person-order-not-started'
def off_start(old, new=''): return lambda f: in_rule(f, START, old, new)
def off_mount(f): f[COMPOSE] = H.cut_block(f[COMPOSE], '      - type: bind\n        source: ${DUTY_PERSON_CONTACTS', '      # Eat Me\'s opening hours')
def off_not_set(f):
    cut(f, COMPOSE, 'export DUTY_PERSON_TO="$${DUTY_PERSON_TO:-not-set}" DUTY_PERSON_SENDER="$${DUTY_PERSON_SENDER:-not-set}"',
        'export DUTY_PERSON_TO DUTY_PERSON_SENDER')
def off_sink(f): cut(f, SINK, 'head -c "${CONTENT_LENGTH:-0}" >/dev/null', 'head -c "${CONTENT_LENGTH:-0}" >&2')
def off_readback(f): cut(f, READBACK, 'no "the opening hours', 'echo "the opening hours')
def off_way_back(f): f[WAYBACK] = f[WAYBACK].split('deleteRules:')[0] if 'deleteRules:' in f[WAYBACK] else H.cut(f[WAYBACK], 'deleteRules:')

# name: (change, settings, files, scenario or mode, words a switch-off must be red with)
VARIANTS = {
    'before':              (None,              'off',     'before', 'all',        None),
    'person-on':           (None,              'on',      'new',    'all',        None),
    'not-set-up':          (None,              'off',     'new',    'all',        None),
    'files-missing':       (None,              'nofiles', 'new',    'all',        None),
    'old-container':       (None,              'off',     'old',    'all',        None),
    'off-mount':           (off_mount,         'on',      'new',    'all',        'set up, but the phone entry is not there'),
    'off-not-set':         (off_not_set,       'nofiles', 'new',    'all',        'did not start: user key not found'),
    'off-sink':            (off_sink,          'off',     'new',    'all',        "alert text in alert-sink's log"),
    'off-readback':        (off_readback,      'on',      'new',    'all',        'the read-back passed without opening hours'),
    'coop-only':           (None,              'on',      'new',    'coop-only',  None),
    'off-delivery-coop':   (off_delivery_coop, 'on',      'new',    'coop-only',  'delivery-coop: down on its own, and nobody was rung'),
    'quiet':               (None,              'on',      'new',    'quiet',      None),
    'broken-query':        (broken_query,      'on',      'new',    'quiet',      None),
    'off-check':           (off_check,         'on',      'new',    'quiet',      'a query that cannot run was told to nobody'),
    'off-readback-query':  (off_readback_query, 'on',     'new',    'quiet',      'the read-back passed a query that Loki refuses'),
    'next-number':         (None,              'number',  'new',    'coop-only',  None),
    'off-next-guard':      (off_next_guard,    'number',  'new',    'coop-only',  'a phone number left in a ring'),
    'off-money-muted':     (off_money_muted,   'on',      'new',    'closed',     "not rung for ['paid']"),
    'off-morning-count':   (off_morning_count, 'on',      'new',    'closed',     'the morning check passed with no rules'),
    'off-money-env':       (off_money_env,     'on',      'new',    'quiet',      "rung for ['paid']"),
    'off-money-demo':      (off_money_demo,    'on',      'new',    'quiet',      "rung for ['paid']"),
    'off-stripe-count':    (off_stripe_count,  'on',      'new',    'quiet',      "rung for ['stripe']"),
    'off-record-window':   (off_record_window, 'on',      'new',    'quiet',      "rung for ['record']"),
    'off-cap-day':         (off_cap_day,       'on',      'new',    'quiet',      "rung for ['signup']"),
    'off-cap-text':        (off_cap_text,      'on',      'new',    'quiet',      "rung for ['signup']"),
    'closed':              (None,              'on',      'new',    'closed',     None),
    'off-muted':           (off_muted,         'on',      'new',    'closed',     "rung for ['down']"),
    'blind-lost':          (None,              'on',      'new',    'blind-lost', None),
    'blind-gone':          (None,              'on',      'new',    'blind-gone', None),
    'off-blind':           (off_blind,         'on',      'new',    'blind-gone', "not rung for ['blind']"),
    'blind-closed':        (None,              'on',      'new',    'blind-closed', None),
    'off-blind-muted':     (off_blind_muted,   'on',      'new',    'blind-closed', "rung for ['blind']"),
    'short-blind':         (None,              'on',      'new',    'short-blind', None),
    'off-for-blind':       (off_for_blind,     'on',      'new',    'short-blind', "rung for ['blind']"),
    'opening':             (None,              'on',      'new',    'opening',    None),
    'timing':              (None,              'on',      'new',    'timing',     None),
    'off-for-down':        (off_for_down,      'on',      'new',    'timing',     "rung before 15 minutes for ['down']"),
    'off-for-unhealthy':   (off_for_unhealthy, 'on',      'new',    'timing',     "rung before 15 minutes for ['unhealthy']"),
    'off-for-prices':      (off_for_prices,    'on',      'new',    'timing',     "rung before 15 minutes for ['prices']"),
    'start-quiet': (None, 'on', 'new', 'start-quiet', None),
    'off-start-fleet-line': (off_start('Lookahead scheduled for |'), 'on', 'new', 'start-quiet', 'rung with nothing stuck'),
    'off-start-wait': (off_start(' offset 5m'), 'on', 'new', 'start-quiet', 'rung with nothing stuck'),
    'off-start-window': (off_start('[13h]', '[12h]'), 'on', 'new', 'start-quiet', 'rung with nothing stuck'),
    'off-start-env': (off_start('{service_name="merchant", deployment_environment_name!="dev"}', '{service_name="merchant"}'), 'on', 'new', 'start-quiet', 'rung with nothing stuck'),
    'off-start-tenant': (off_start(' | service_tenant_name="eatme"'), 'on', 'new', 'start-quiet', 'rung with nothing stuck'),
    'off-start-cargo': (off_start('not Courier; skipping lookahead|'), 'on', 'new', 'start-quiet', 'rung with nothing stuck'),
    'off-start-cancelled': (off_start('Merchant cancel: |'), 'on', 'new', 'start-quiet', 'rung with nothing stuck'),
    'off-start-ended': (off_start('ADMIN FORCE .* -> Ended|'), 'on', 'new', 'start-quiet', 'rung with nothing stuck'),
    'off-start-route': (off_start('due to route failure|'), 'on', 'new', 'start-quiet', 'rung with nothing stuck'),
    'off-start-refund': (off_start('applied to (?:non-)?finished order |'), 'on', 'new', 'start-quiet', 'rung with nothing stuck'),
    'off-start-picked': (off_start('|Delivery picked up for order '), 'on', 'new', 'start-quiet', 'rung with nothing stuck'),
    'off-start-search': (off_start('|Driver search requested for order '), 'on', 'new', 'start-quiet', 'rung with nothing stuck'),
    'start-story': (None, 'on', 'new', 'start-story', None),
    'off-start-count': (off_start('count(\n', 'sum by (order_id) (\n'), 'on', 'new', 'start-story', 'one ring says it '),
    'off-start-clear': (off_start('group_interval: 1m', 'group_interval: 15m'), 'on', 'new', 'start-story', 'the next stuck order did not ring anew'),
    'off-start-repeat': (off_start('repeat_interval: 30m', 'repeat_interval: 2h'), 'on', 'new', 'start-story', 'an order stuck while the first is open was not told in 33 minutes'),
    'off-start-muted': (off_start('# mute_time_intervals', 'mute_time_intervals'), 'on', 'new', 'start-story', 'three stuck orders: 0 rings'),
    'switch-on':           (None,              None,      'new',    'switch',     None),
    'way-back':            (None,              None,      'new',    'back',       None),
    'off-way-back-file':   (off_way_back,      None,      'new',    'back',       'still there'),
    'bad-name':            (None,              None,      'new',    'badname',    None),
    'watcher':             (None, None, 'new', 'watcher', None),
    'off-watcher-empty':   (('    [ -s "$TMP/$f" ] || return 1\n', ''), None, 'new', 'watcher', 'FAIL empty files, 4 failures'),
    'off-watcher-early':   (('if [ "$fails" -ge "$PNEED" ] && person_set; then', 'if [ "$fails" -ge "$NEED" ] && person_set; then'),
                            None, 'new', 'watcher', 'FAIL 3 failures (10 minutes)'),
    'off-watcher-closed':  (('  return 1\n}\n\n# next_line', '  return 0\n}\n\n# next_line'), None, 'new', 'watcher', 'FAIL closed:'),
    'off-watcher-nohours': (('log "opening hours NOT SET: rung at any hour"; return 0;', 'return 1;'), None, 'new', 'watcher', 'FAIL 4th failure'),
    'off-watcher-reopen':  (('    if ! open_now; then\n      rung=0\n', '    if ! open_now; then\n      :\n'), None, 'new', 'watcher',
                            'FAIL still down when it next opens'),
    'off-watcher-again':   ((' || [ $((fails - rung)) -ge "$AGAIN" ]', ''), None, 'new', 'watcher', 'FAIL   but again two runs later'),
    'off-watcher-alone':   (('if [ "$fails" -ge "$PNEED" ] && person_set; then',
                             'if [ "$alerted" = 1 ] && [ "$fails" -ge "$PNEED" ] && person_set; then'), None, 'new', 'watcher',
                            'FAIL webhook down (the Arc host is down)'),
    'off-watcher-next':    (('  elif printf \'%s\' "$n" | grep -qE', '  elif false && printf \'%s\' "$n" | grep -qE'), None, 'new', 'watcher',
                            'FAIL   but the number is not sent'),
    'off-watcher-forget':  (('printf \'%s\\n\' "$rung" > "$STATE/person"\n', ''), None, 'new', 'watcher', 'FAIL   not twice'),
    'install':             (None, None, 'new', 'install', None),
    'off-install-remove':  (('  rm -f "$dropin/duty-person.conf"\n', ''), None, 'new', 'install', 'emptied: the unit still asks'),
    'off-install-next':    (('if [ -s "$next" ] && tr', 'if false && tr'), None, 'new', 'install', 'a number in the next line was accepted'),
    'off-install-both':    (('duty-person-to ] && [ -s', 'duty-person-to ] || [ -s'), None, 'new', 'install', 'one file: the unit already asks'),
}
BROKEN = ('broken-query', 'off-check', 'off-readback-query')   # a log query that cannot be run, on purpose
CHECK_PAID = 'The watch on paid orders cannot read the logs'
# run one at a time, or with their own waits
NORMAL = ('all', 'coop-only', 'quiet', 'closed', 'blind-lost', 'blind-gone', 'blind-closed')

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

def write_hours(work, start_in, end_in):
    """The shipped writer, for a window that opens `start_in` minutes from now (Malta) and closes `end_in` from now."""
    now = datetime.datetime.now(zoneinfo.ZoneInfo('Europe/Malta'))
    a, b = (now + datetime.timedelta(minutes=m) for m in (start_in, end_in))
    H.run([sys.executable, os.path.join(REPO, WRITER), '--open', 'mon-sun %s-%s' % (a.strftime('%H:%M'), b.strftime('%H:%M')),
           '--out', work + '/grafana/duty-person/opening-hours.server.yaml', '--watcher-out', work + '/watcher-hours'])

def prepare(v, work, settings, files_of, shortened=True, hours=None):
    """Writes a copy of the stack's files for one variant; returns the compose text to use."""
    change, _, _, mode, _ = VARIANTS[v]
    files = {p: read(p) for p in PATCHED}
    if change and mode not in ('watcher', 'install'): change(files)
    shutil.rmtree(work + '/grafana', ignore_errors=True)
    shutil.copytree(os.path.join(REPO, 'grafana'), work + '/grafana', ignore=shutil.ignore_patterns('secrets', '*.server.yaml'))
    alerting = work + '/' + ALERTING
    for p in (RULES, DUTY, PUSHOVER):
        H.write(os.path.join(work, p), files[p])
    live = read(LIVE)
    if files_of == 'before':
        rev = before_rev()
        shutil.rmtree(alerting)
        os.makedirs(alerting)
        for path in H.run(['git', '-C', REPO, 'ls-tree', '--name-only', rev, ALERTING]).split():
            H.write(os.path.join(work, path), git_show(rev, path))
        live = git_show(rev, LIVE)
    shorten = [LIVE] + ([] if files_of == 'before' else [RULES])
    H.write(os.path.join(work, LIVE), live)
    if shortened:
        for p in shorten:
            with open(os.path.join(work, p)) as f:
                text = f.read()
            for old in ('for: 3m', 'for: 5m', 'for: 15m'):
                text = text.replace(old, 'for: 0s')
            H.write(os.path.join(work, p), text)
    secrets = work + '/grafana/provisioning/secrets'
    H.write(secrets + '/local-live-alerts-webhook-url', 'http://chat:8080/cgi-bin/alert')
    next_value = NUMBER_VALUE if settings == 'number' else NEXT_VALUE
    for name, value in (('duty-person-to', USER_VALUE), ('duty-person-sender', SENDER_VALUE), ('duty-person-next', next_value)):
        if settings in ('on', 'number'):
            H.write(secrets + '/' + name, value + '\n')
        elif os.path.exists(secrets + '/' + name):
            os.remove(secrets + '/' + name)
    env = CONTACTS_LINE if settings in ('on', 'nofiles', 'number') else ''
    if hours:
        write_hours(work, *hours)
        env += HOURS_LINE
    H.write(work + '/proof.env', env)
    H.write(work + '/alert-sink/cgi-bin/duty-person', files[SINK])
    H.write(work + '/alert-sink/cgi-bin/alert', read('alert-sink/www/cgi-bin/alert'))
    H.write(work + '/' + READBACK, files[READBACK])
    H.write(work + '/' + CHECK, files[CHECK])
    readable(work + '/grafana')
    readable(work + '/alert-sink')
    return git_show(before_rev(), COMPOSE) if files_of in ('before', 'old') else files[COMPOSE]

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

def set_probes(base, down, lost=False):
    keys = sorted(PROBES[c][0] + '|' + PROBES[c][1] for c in down)
    H.write(base + '/metrics/state.json', json.dumps({'down': keys, 'lost': lost}))

def prometheus_config():
    out = ['global:', '  scrape_interval: 5s', '  scrape_timeout: 4s', 'scrape_configs:']
    for job in sorted({p[0] for p in PROBES.values()}):
        out += ['  - job_name: %s' % job, '    metrics_path: /probe', '    params: { j: [%s] }' % job, '    static_configs:']
        for _name, (j, address, box, kind, _chat, _ring) in PROBES.items():
            if j != job:
                continue
            env = ', env: test' if job.startswith('dev1') else ''
            out += ['      - labels: { box: %s, kind: %s%s }' % (box, kind, env), "        targets: ['%s']" % address]
        out += ['    relabel_configs:', '      - source_labels: [__address__]', '        target_label: __param_target',
                '      - source_labels: [__param_target]', '        target_label: instance',
                '      - target_label: __address__', '        replacement: metrics-fake:9100']
    return '\n'.join(out) + '\n'

def start_shared(base, net, down, lost=False):
    """Loki, the made-up prober and Prometheus. Returns Loki's address."""
    loki = H.start_loki(base, net)
    os.makedirs(base + '/metrics', exist_ok=True)
    os.chmod(base + '/metrics', 0o777)
    set_probes(base, down, lost)
    H.write(base + '/metrics/fake.py', FAKE)
    H.write(base + '/prometheus.yml', prometheus_config())
    H.d('run', '-d', '--name', TAG + '-metrics', '--network', net, '--network-alias', 'metrics-fake', '--label', TAG, '--memory', '64m',
        '-v', base + '/metrics:/out', '-v', base + '/metrics/fake.py:/srv/fake.py:ro', PY_IMAGE, 'python', '-u', '/srv/fake.py')
    H.d('run', '-d', '--name', TAG + '-prometheus', '--network', net, '--network-alias', 'prometheus', '--label', TAG, '--memory', '256m',
        '-v', base + '/prometheus.yml:/etc/prometheus/prometheus.yml:ro', PROM_IMAGE, '--config.file=/etc/prometheus/prometheus.yml')
    address = H.ip(TAG + '-prometheus', net)
    for _ in range(60):
        try:
            got = json.loads(H.http('http://%s:9090/api/v1/query?query=count(up)' % address, timeout=3, retries=1)[1])['data']['result']
            if got and int(float(got[0]['value'][1])) == len(PROBES):
                return loki
        except Exception:
            pass
        time.sleep(2)
    raise SystemExit('NOT RUN: the made-up probes never reached the throwaway Prometheus')

def push(loki, entries):
    """ONE request, oldest first, so no rule run sees half of them."""
    now = time.time_ns()
    attr = lambda k, val: {'key': k, 'value': {'stringValue': val}}
    resources = []
    for n, (service, env, tenant, severity, age, text) in enumerate(sorted(entries, key=lambda e: -e[4])):
        res = [attr('service.name', service), attr('deployment.environment.name', env), attr('service.namespace', 'external')]
        if tenant: res.append(attr('service.tenant.name', tenant))
        ts = str(now - age * 10**9 - (len(entries) - n) * 10**6)
        record = {'timeUnixNano': ts, 'observedTimeUnixNano': ts, 'severityNumber': 21 if severity == 'Fatal' else 13,
                  'severityText': severity, 'body': {'stringValue': text}}
        resources.append({'resource': {'attributes': res}, 'scopeLogs': [{'scope': {'name': 'proof'}, 'logRecords': [record]}]})
    if resources:
        H.http('http://%s:3100/otlp/v1/logs' % loki, json.dumps({'resourceLogs': resources}).encode(), {'Content-Type': 'application/json'})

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
alerts_of = chat

def heard(alerts, alert, key):
    return any(a['labels'].get('alertname', '') == alert and (a['labels'].get('instance', '') == key or (key and key in a['labels'].get('event', '')))
               for a in alerts)

def rings(work):
    """{which: [messages]} of what Pushover accepted as ringing."""
    out = {}
    for m in received(work, 'person'):
        if m.get('accepted') and str(m.get('priority')) == '2':
            which = next((k for k, words in TITLES.items() if words in m.get('title', '')), 'unknown: ' + m.get('title', ''))
            out.setdefault(which, []).append(m)
    return out

def said(container):
    p = subprocess.run(H.DOCKER + ['logs', container], capture_output=True, text=True)
    return p.stdout + p.stderr

def api(v, net, path):
    return json.loads(H.http('http://%s:3000%s' % (H.ip(name_of(v, 'grafana'), net), path), headers=H.API)[1])

def contact_types(v, net):
    return sorted(c['type'] for c in api(v, net, '/api/v1/provisioning/contact-points') if c['name'] == 'local-duty-person-ring')

def rule_health(v, net):
    return {r['name']: r.get('health') for g in api(v, net, '/api/prometheus/grafana/api/v1/rules')['data']['groups'] for r in g['rules']}

RING_RULES = ('Ordering or delivery down for 15 minutes', 'Eat Me or the delivery company cannot take orders for 15 minutes')

def wait_probe_window(variants, net, margin=15, timeout=150):
    """Wait until every multi-service ring rule on `variants` has >= `margin` seconds (more than two 5 s Prometheus
    scrape rounds) before its next evaluation, so set_probes() cannot land mid-scrape across an evaluation.
    Returns (True, detail) on success or (False, reason) so the caller marks the batch NOT RUN rather than red."""
    end = time.time() + timeout
    last_why = 'timed out waiting for a safe evaluation window'
    while time.time() < end:
        left_all, ok = [], True
        for v in variants:
            if not H.running(name_of(v, 'grafana')):
                return False, '%s: Grafana stopped while waiting for a safe evaluation window' % v
            try:
                groups = api(v, net, '/api/prometheus/grafana/api/v1/rules')['data']['groups']
            except Exception as e:
                last_why = '%s: could not read rules API: %s' % (v, e)
                ok = False
                break
            seen = {}
            for g in groups:
                period = float(g.get('interval') or 0)
                for r in g.get('rules') or ():
                    if r.get('name') in RING_RULES:
                        seen[r['name']] = (H.when(r.get('lastEvaluation')), period)
            missing = [n for n in RING_RULES if n not in seen]
            if missing:
                last_why = '%s: ring rule(s) missing from rules API: %s' % (v, missing)
                ok = False
                break
            now = time.time()
            for name, (t_eval, period) in seen.items():
                if not t_eval or t_eval < 1_000_000_000 or t_eval > now + 10 or period < margin * 2:
                    last_why = '%s: unusable lastEvaluation/interval for %s (%r, %r)' % (v, name, t_eval, period)
                    ok = False
                    break
                age = max(0.0, now - t_eval)
                if age >= period:
                    last_why = '%s: evaluation overdue for %s (age %.1f s >= %.0f s)' % (v, name, age, period)
                    ok = False
                    break
                left_all.append(period - age)
            if not ok:
                break
        if ok and left_all and min(left_all) >= margin:
            return True, 'next ring-rule eval in %.1f s (margin >= %d s)' % (min(left_all), margin)
        if ok and left_all:
            last_why = 'next ring-rule eval in %.1f s (< %d s margin)' % (min(left_all), margin)
        time.sleep(1)
    return False, last_why

def person_titles():
    return [t.strip() for t in re.findall(r'(?m)^        title: (.+)$', read(RULES))]

def chat_titles():
    text = read(RULES)
    group = text[text.index('    name: local-person-chat\n'):text.index('\ncontactPoints:')]
    return [t.strip() for t in re.findall(r'(?m)^        title: (.+)$', group)]

TWINS = {'local-chat-order-not-started': 'local-person-order-not-started',
         'local-chat-check-money-order': 'local-person-money-order', 'local-chat-check-prices': 'local-person-prices-stopped',
         'local-chat-check-sms-cap': 'local-person-sms-cap', 'local-chat-stripe-catchup': 'local-person-money-stripe',
         'local-chat-signed-record': 'local-person-money-coop-record'}

def queries():
    """{rule uid: its Loki query}, as written."""
    out = {}
    for block in re.split(r'(?m)^      - uid: ', read(RULES))[1:]:
        if 'datasourceUid: P8E80F9AEF21F6940' in block and 'expr: |-\n' in block:
            out[block.split('\n', 1)[0]] = block.split('expr: |-\n', 1)[1].split('\n          - refId:', 1)[0]
    return out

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
            if H.http('http://%s:3000/api/health' % H.ip(container, net), headers=H.API, timeout=3, retries=1)[0] == 200:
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

def routed(v):
    """When this variant's Grafana applied the routing from the files, or None. Nothing is pushed before this returns.
    For a Grafana on an empty database: a restart on data that already holds the same routing writes no such line."""
    return H.wait_routing(name_of(v, 'grafana'))

def routed_all(batch, up):
    """{variant: routed(variant)} of those whose Grafana is up. One that stops during the wait is left out: it did not
    start, and is judged as that."""
    since = {v: routed(v) for v in batch if up[v]}
    return {v: at for v, at in since.items() if H.running(name_of(v, 'grafana'))}

def show(v, since, at, event='first line pushed'):
    """Notes and prints whether the routing from the files was in use at `at`. Not shown is red (main)."""
    line, why = H.routing_shown(since, at)
    SHOWN[v] = (line.replace('first line pushed', event), why)
    print(v + ':', SHOWN[v][0])

def keep_run(v, work, mails=None):
    """This variant's Grafana log and what the stand-ins received (mails: a way to read them, where there is a mail
    catcher), written out before its containers go. Never ends the run."""
    if not KEPT[0]: return
    top = os.path.join(KEPT[0], v)
    steps = [('log', lambda: H.write(top + '/grafana.log', H.logs(name_of(v, 'grafana')))),
             ('received', lambda: os.path.isdir(work + '/out') and shutil.copytree(work + '/out', top + '/received', dirs_exist_ok=True))]
    if mails:
        steps.append(('mails', lambda: H.write(top + '/mails.json', json.dumps(mails(), indent=1))))
    for what, write_it in steps:
        try:
            write_it()
        except (Exception, SystemExit) as e:
            print('could not keep %s of %s: %s' % (what, v, e))

def start_failure(v):
    starved(v)
    log = said(name_of(v, 'grafana'))
    why = 'user key not found' if 'user key not found' in log else 'another reason'
    return 'grafana did not start: %s: %s' % (why, log[-900:])

# ---------------------------------------------------------------- judging
def rule_faults(v, net, files_of, mode):
    have = rule_health(v, net)
    bad = []
    if len([r for r in have if r.startswith('Local Critical')]) != 6: bad.append('our alerts: not 6 Critical rules loaded')
    if files_of != 'before':
        missing = [t for t in person_titles() if t not in have]
        if missing: bad.append('rules not loaded: %s' % missing)
        twins = [t for t in chat_titles() if have.get(t) == 'error']
        if twins and v not in BROKEN: bad.append('a log query cannot be run: %s' % twins)
        apart = [c for c, q in TWINS.items() if queries().get(c) != queries().get(q) or queries().get(q) is None]
        if apart: bad.append('a twin does not run the query of its rule: %s' % apart)
    return bad

def chat_faults(work, scenario, files_of):
    down, which, _wanted = SCENARIOS[scenario]
    alerts, bad = chat(work), []
    for case in down:
        job, address, _box, _kind, name, _ring = PROBES[case]
        if name and scenario != 'blind-gone' and not heard(alerts, name, address): bad.append('%s: our chat did not hear of it' % case)
    for n, (_service, env, _tenant, severity, _age, text) in enumerate(lines(which)):
        if severity != 'Fatal': continue
        key = next((k for k in (order(i) for i in range(1, 7)) if k in text), 'DSP pricing' if 'DSP_PLATFORM' in text else
                   'daily hard cap' if 'daily hard cap' in text else 'daily threshold')
        if not any(a['labels'].get('alertname', '').startswith('Local Critical') and key in a['labels'].get('event', '') for a in alerts):
            bad.append('line %d: our chat did not hear of it' % n)
    if files_of == 'new' and which == 'all':
        for name in (CHAT_STRIPE, CHAT_RECORD):
            if not any(a['labels'].get('alertname') == name for a in alerts): bad.append('our chat did not get: ' + name)
    if files_of == 'new' and which == 'quiet':
        if any(a['labels'].get('alertname') in (CHAT_STRIPE, CHAT_RECORD) for a in alerts):
            bad.append('our chat was told of 4 failures or one record line')
    if scenario == 'blind-gone' and not heard(alerts, NA, ''):
        missed = [case for case, probe in PROBES.items() if probe[0] == 'local-probes' and not heard(alerts, NA, probe[1])]
        if missed:
            bad.append('blind: our chat did not hear of it (missing: %s)' % ', '.join(missed))
    if scenario in ('blind-lost', 'blind-closed', 'short-blind'):
        for case, probe in PROBES.items():
            if probe[0] == 'local-probes' and not heard(alerts, NA, probe[1]): bad.append('%s: our chat did not hear of it' % case)
    if [a for a in alerts if a['labels'].get('team') == 'duty-person']: bad.append("a person's rule reached our chat")
    return bad

def phone_faults(work, got, next_words=NEXT_VALUE):
    """What every ring must be, and what no message may hold."""
    bad = []
    messages = received(work, 'person')
    if any(m.get('accepted') and str(m.get('priority')) != '2' for m in messages): bad.append('the person got a message that does not ring')
    for m in (x for ms in got.values() for x in ms):
        if (m.get('retry'), m.get('expire')) != ('60', '3600'): bad.append('a ring without retry and expire')
        if '0000 1234' in m.get('message', ''): bad.append('a phone number left in a ring')
        if 'Next: ' + next_words not in m.get('message', ''): bad.append('a ring without the next step')
    text = json.dumps(messages)
    for secret in [order(i) for i in range(1, 7)] + ['12.50', 'pi_1', 'evt_', 'signedRecord']:
        if secret in text: bad.append('a phone message holds "%s"' % secret)
    for which in ('paid', 'stripe', 'record'):
        for m in got.get(which, []):
            if "Don't refund anything in Stripe." not in m.get('message', ''): bad.append(which + ': the money text is not there')
    return sorted(set(bad))

def who_rang(got, wanted, prefix=''):
    bad = []
    extra, missing = sorted(set(got) - wanted), sorted(wanted - set(got))
    if extra: bad.append('%srung for %s' % (prefix, extra))
    if missing: bad.append('%snot rung for %s' % (prefix, missing))
    return bad

def address_faults(got, down):
    """Each address on the list is named in its ring, and no other address is."""
    bad = []
    for which in ('down', 'unhealthy', 'test'):
        text = '\n'.join(m.get('message', '') for m in got.get(which, []))
        for case in down:
            if PROBES[case][5] == which and which in got and PROBES[case][1] not in text: bad.append('%s: not named in the %s ring' % (case, which))
    listed = {p[1] for p in PROBES.values() if p[5]}
    everything = '\n'.join(m.get('message', '') for ms in got.values() for m in ms)
    for case, probe in PROBES.items():
        if probe[1] not in listed and probe[1] in everything: bad.append('%s: named in a ring' % case)
    return bad

# The morning check (the read-back runs it too) asks the live co-op for its signed record. There is no way out here.
COOP = {'COOP_DISCOVERY_URL': 'http://chat:8080/api/discovery'}

def readback(v, work, **more):
    p = subprocess.run(['bash', work + '/' + READBACK], capture_output=True, text=True, timeout=300,
                       env=dict(clean_env(), GRAFANA_CONTAINER=name_of(v, 'grafana'), **COOP, **more))
    return p.returncode, p.stdout + p.stderr

def morning(v, work, **more):
    p = subprocess.run(['python3', work + '/' + CHECK], capture_output=True, text=True, timeout=600,
                       env=dict(clean_env(), GRAFANA_CONTAINER=name_of(v, 'grafana'), **COOP, **more))
    return p.returncode, p.stdout + p.stderr

def table_of(got):
    return ['  rung for %-9s %d message(s)' % (k, len(got[k])) for k in sorted(got)] or ['  nobody rung']

def judge(v, work, net, up):
    """The NORMAL scenarios. Returns (failures, lines)."""
    _, settings, files_of, scenario, _ = VARIANTS[v]
    if not up:
        return [start_failure(v)], []
    down, _which, wanted = SCENARIOS[scenario]
    bad = rule_faults(v, net, files_of, scenario) + chat_faults(work, scenario, files_of)
    got = rings(work)
    log = said(name_of(v, 'grafana'))
    if files_of == 'new':
        word = {'on': 'duty person: ON', 'number': 'duty person: ON', 'off': 'duty person: OFF', 'nofiles': 'duty person: NOT REACHED'}[settings]
        if word not in log: bad.append('the log does not say "%s"' % word)
        hours = 'duty person: opening hours mon-sun' if scenario in ('closed', 'blind-closed') else 'opening hours NOT SET'
        if hours not in log: bad.append('the log does not say "%s"' % hours)
    types = contact_types(v, net)
    phone = settings in ('on', 'nofiles', 'number') and files_of == 'new'
    if files_of != 'before' and types != (['pushover', 'webhook'] if phone else ['webhook']):
        bad.append('%s: %s' % ('set up, but the phone entry is not there' if phone else 'not set up, but there is a phone entry', types))
    if settings == 'on' and files_of == 'new':
        bad += who_rang(got, wanted) + phone_faults(work, got)
        if scenario == 'all': bad += address_faults(got, down)
        if scenario == 'coop-only' and not any(PROBES['delivery-coop'][1] in m.get('message', '') for m in got.get('down', [])):
            bad.append('delivery-coop: down on its own, and nobody was rung')
    elif settings == 'number':
        bad += who_rang(got, wanted) + phone_faults(work, got, '(the next step was refused')
        if 'next step REFUSED' not in log: bad.append('the log does not say the next step was refused')
        code, out = readback(v, work)
        if code == 0 or 'holds a phone number' not in out: bad.append('the read-back passed a phone number in the next line: ' + out[-400:])
    elif settings == 'nofiles':
        messages = received(work, 'person')
        if not messages: bad.append('nothing was even tried on the phone')
        if any(m.get('accepted') for m in messages): bad.append('Pushover accepted a message without the files')
    elif received(work, 'person'):
        bad.append('%d messages reached Pushover while nothing is set up' % len(received(work, 'person')))
    if files_of == 'new' and settings == 'off':
        sink = said(name_of(v, 'sink'))
        if 'an alert was due to the duty person' not in sink: bad.append('alert-sink did not log the person copy')
        if 'eatmeimfamous' in sink or 'Stripe' in sink: bad.append("alert text in alert-sink's log")
    if v in ('person-on', 'off-readback'):
        code, out = readback(v, work)
        if code == 0: bad.append('the read-back passed without opening hours')
        elif 'MISSING: the opening hours' not in out or 'MISSING: the next-step' in out or 'MISSING: DUTY_PERSON' in out:
            bad.append('the read-back named the wrong things: ' + out[-400:])
    if v in BROKEN:
        if not any(a['labels'].get('alertname') == 'DatasourceError' and a['labels'].get('rulename') == CHECK_PAID for a in alerts_of(work)):
            bad.append('a query that cannot run was told to nobody')
        code, out = readback(v, work)
        if code == 0 or 'local-person-money-order' not in out:
            bad.append('the read-back passed a query that Loki refuses: ' + out[-400:])
        code, out = morning(v, work)
        if code == 0 or 'local-person-money-order' not in out: bad.append('the morning check passed a query that cannot run: ' + out[-400:])
    if v in ('closed', 'off-morning-count'):
        code, out = morning(v, work)
        if code != 0 or 'PASS' not in out: bad.append('the morning check failed a complete set-up: ' + out[-400:])
        code, out = morning(v, work, RULES_PATH='/nonexistent')
        if code == 0: bad.append('the morning check passed with no rules')
    if v == 'closed':
        code, out = readback(v, work)
        if code != 0 or 'PASS' not in out: bad.append('the read-back failed a complete set-up: ' + out[-400:])
        # its other two checks must be able to fail: something on the list that nobody watches, a server that sends nothing
        code, out = readback(v, work, RING_HOSTS='nobody-watches.example', RING_SERVICES='nobody-logs')
        if code == 0 or 'never rung: nobody-watches.example' not in out or 'no log line from nobody-logs' not in out:
            bad.append('the read-back passed something that is not watched or not logging: ' + out[-400:])
        os.utime(work + '/grafana/provisioning/secrets/duty-person-next')   # changed after Grafana started
        code, out = readback(v, work)
        if code == 0 or 'MISSING: a restart' not in out: bad.append('the read-back passed a value changed after the start: ' + out[-400:])
    return bad, table_of(got) if settings == 'on' else []

def run_batch(batch, base, net, results):
    """Variants of one scenario."""
    scenario = VARIANTS[batch[0]][3]
    down, which, _wanted = SCENARIOS[scenario]
    H.clean(net)
    H.d('network', 'create', '--internal', net)
    loki = start_shared(base, net, set())
    works, kept = {}, set()
    try:
        for v in batch:
            _, settings, files_of, _, _ = VARIANTS[v]
            works[v] = os.path.join(base, v)
            os.makedirs(works[v], exist_ok=True)
            os.chmod(works[v], 0o755)
            # closed: opens three hours from now
            text = prepare(v, works[v], settings, files_of, hours=(180, 300) if scenario in ('closed', 'blind-closed') else None)
            start_grafana(v, works[v], net, text, start_stand_ins(v, works[v], net))
        up = {v: wait_up(v, net) for v in batch}
        since = routed_all(batch, up)
        need_window = [v for v in batch if up[v] and scenario == 'all' and VARIANTS[v][1] == 'on' and VARIANTS[v][2] == 'new' and VARIANTS[v][4] is None]
        if need_window:
            ok, detail = wait_probe_window(need_window, net)
            if not ok:
                for v in batch:
                    NOT_RUN[v] = 'safe probe window not available: ' + detail
                    results[v] = ([], [])
                    keep_run(v, works[v])
                    kept.add(v)
                return
            print('batch', batch, ': safe probe window:', detail)
        entries = lines(which)
        sent = time.time()
        if scenario == 'blind-gone':
            H.d('stop', TAG + '-prometheus')
        elif down or scenario in ('blind-lost', 'blind-closed'):
            set_probes(base, down, lost=scenario in ('blind-lost', 'blind-closed'))
        push(loki, entries)
        print('batch', batch, ': up %s, %d lines pushed, waiting 210 s' % ([v for v in batch if up[v]], len(entries)))
        time.sleep(210)
        for v in batch:
            try:
                results[v] = judge(v, works[v], net, up[v] and H.running(name_of(v, 'grafana')))
                if v in since: show(v, since[v], sent, 'first line pushed' if entries else 'no lines here, the wait for rings began')
            finally:
                keep_run(v, works[v])
                kept.add(v)
    finally:
        for v, work in works.items():
            if v not in kept:
                keep_run(v, work)

def timed(batch, base, net, results):
    """timing and opening: looked at twice. Before: nothing yet. After: rung."""
    scenario = VARIANTS[batch[0]][3]
    down, which, wanted = SCENARIOS[scenario]
    H.clean(net)
    H.d('network', 'create', '--internal', net)
    loki = start_shared(base, net, set())
    works, kept, started = {}, set(), time.time()
    try:
        for v in batch:
            works[v] = os.path.join(base, v)
            os.makedirs(works[v], exist_ok=True)
            os.chmod(works[v], 0o755)
            # opening: Eat Me opens 10 minutes from now (whole minutes, so 9 to 10)
            text = prepare(v, works[v], 'on', 'new', shortened=scenario != 'timing', hours=(10, 200) if scenario == 'opening' else None)
            start_grafana(v, works[v], net, text, start_stand_ins(v, works[v], net))
        up, first = {}, None
        for v in batch:
            up[v] = wait_up(v, net)
            first = first or time.time()
        since = routed_all(batch, up)
        sent = time.time()
        set_probes(base, down)
        push(loki, lines(which))
        ready = time.time()
        # timing: nothing can be 15 minutes old before the first Grafana has been up that long (first look at 14), and a rule cut
        # to 3 minutes needs about 6 after the lines. opening: Eat Me opens 9 to 10 minutes after the start, and a muted alert is
        # sent at its group's next step, up to 5 minutes after that. A batch too slow for those says nothing either way.
        early_at, late_at = (first + 840, ready + 1200) if scenario == 'timing' else (started + 480, started + 1050)
        if ready + (390 if scenario == 'timing' else 90) > early_at:
            for v in batch:
                NOT_RUN[v] = 'the batch took %d s to start, too long for these timings' % (ready - started)
                results[v] = ([], [])
                keep_run(v, works[v])
                kept.add(v)
            return
        def wait_until(when):
            while when > time.time():
                time.sleep(max(0, min(100, when - time.time())))
                if scenario == 'opening':
                    push(loki, lines('again'))

        print('batch', batch, ': first look in %d s' % max(0, early_at - time.time()))
        wait_until(early_at)
        early = {v: set(rings(works[v])) for v in batch}
        heard_early = {v: chat(works[v]) for v in batch}
        print('batch', batch, ': second look in %d s' % max(0, late_at - time.time()))
        wait_until(late_at)
        for v in batch:
            if v in since: show(v, since[v], sent)
            keep_run(v, works[v])
            kept.add(v)
            if not up[v] or not H.running(name_of(v, 'grafana')):
                results[v] = ([start_failure(v)], [])
                continue
            got = rings(works[v])
            bad = rule_faults(v, net, 'new', scenario)
            if scenario == 'timing':
                if early[v]: bad.append('rung before 15 minutes for %s' % sorted(early[v]))
                if not any(a['labels'].get('alertname') == NA for a in heard_early[v]): bad.append('our chat had not heard of it at the first look')
            else:
                if early[v]: bad.append('rung before opening for %s' % sorted(early[v]))
                for name in (NA, CHAT_STRIPE, CHAT_RECORD):
                    if not any(a['labels'].get('alertname') == name for a in heard_early[v]): bad.append('our chat had not heard before opening: ' + name)
            bad += who_rang(got, wanted) + phone_faults(works[v], got)
            results[v] = (bad, table_of(got))
    finally:
        for v, work in works.items():
            if v not in kept:
                keep_run(v, work)

def short_blind(batch, base, net, results):
    """The shipped delays: the prober goes away for 8 minutes and comes back. Our chat hears of it; nobody is rung."""
    H.clean(net)
    H.d('network', 'create', '--internal', net)
    start_shared(base, net, set())
    works, kept = {}, set()
    try:
        for v in batch:
            works[v] = os.path.join(base, v)
            os.makedirs(works[v], exist_ok=True)
            os.chmod(works[v], 0o755)
            text = prepare(v, works[v], 'on', 'new', shortened=False)
            start_grafana(v, works[v], net, text, start_stand_ins(v, works[v], net))
        up = {v: wait_up(v, net) for v in batch}
        since = routed_all(batch, up)
        time.sleep(90)
        gone = time.time()
        set_probes(base, set(), lost=True)
        print('batch', batch, ': prober gone, waiting 480 s')
        time.sleep(480)
        set_probes(base, set())
        print('batch', batch, ': prober back, waiting 240 s')
        time.sleep(240)
        for v in batch:
            if v in since: show(v, since[v], gone, 'prober taken away')
            keep_run(v, works[v])
            kept.add(v)
            if not up[v] or not H.running(name_of(v, 'grafana')):
                results[v] = ([start_failure(v)], [])
                continue
            got = rings(works[v])
            bad = rule_faults(v, net, 'new', 'short-blind') + chat_faults(works[v], 'short-blind', 'new')
            results[v] = (bad + who_rang(got, set()), table_of(got))
    finally:
        for v, work in works.items():
            if v not in kept:
                keep_run(v, work)

def start_run(batch, base, net, results):
    """start-quiet and start-story, step by step on one Loki. Eat Me is closed all the time."""
    story = VARIANTS[batch[0]][3] == 'start-story'
    H.clean(net)
    H.d('network', 'create', '--internal', net)
    loki = start_shared(base, net, set())
    works, seen = {v: os.path.join(base, v) for v in batch}, {v: [] for v in batch}
    try:
        for v, work in works.items():
            os.makedirs(work, exist_ok=True)
            os.chmod(work, 0o755)
            text = prepare(v, work, 'on', 'new', hours=(180, 300))
            if not story:   # shorter windows, in the shipped order, so that "old" is minutes and not half a day
                with open(work + '/' + RULES) as f:
                    rule = f.read()
                H.write(work + '/' + RULES, H.cut(rule, '[12h]', '[20m]').replace('[13h]', '[40m]'))
            start_grafana(v, work, net, text, start_stand_ins(v, work, net))
        up = {v: wait_up(v, net) for v in batch}
        since, sent = routed_all(batch, up), time.time()
        # (lines, seconds until the look): nothing stuck; three stuck; over; the next one; one more while it is open
        steps = [(START_QUIET, 210), ([dsp(21, 0)] + [hub(n, 600) for n in (30, 31, 32)] + [dsp(30, 500, 'Order %s ADMIN FORCE New -> Initializing')], 180)]
        if story:
            steps += [([dsp(n, 0) for n in (30, 31, 32)], 240), ([hub(33, 600)], 180), ([hub(34, 600)], 1980)]
        for entries, wait in steps:
            pushed = time.time()
            push(loki, entries)
            print('batch', batch, ': %d lines pushed, waiting %d s' % (len(entries), wait))
            time.sleep(wait)
            for v, work in works.items():
                seen[v].append((len(rings(work).get('start', [])), any(a['labels'].get('alertname') == CHAT_START for a in chat(work))))
        for v, work in works.items():
            if v in since: show(v, since[v], sent)
            if not up[v] or not H.running(name_of(v, 'grafana')):
                results[v] = ([start_failure(v)], [])
                continue
            got, n = rings(work), [s[0] for s in seen[v]]
            bad = rule_faults(v, net, 'new', 'start') + phone_faults(work, got) + who_rang(got, {'start'})
            if n[0] or seen[v][0][1]: bad.append('rung with nothing stuck')
            if n[1] - n[0] != 1: bad.append('three stuck orders: %d rings' % (n[1] - n[0]))
            if not seen[v][1][1]: bad.append('our chat did not hear of the stuck orders')
            says = max([m.get('message', '').count('no courier is being asked') for m in got.get('start', [])] or [0])
            if says > 1: bad.append('one ring says it %d times' % says)
            if '00000000-0000-4000' in json.dumps(received(work, 'person')): bad.append('a phone message holds an order number')
            table = table_of(got)
            if story:
                if n[2] != n[1]: bad.append('rung again although it was over')
                if n[3] - n[2] != 1: bad.append('the next stuck order did not ring anew')
                if n[4] - n[3] != 1: bad.append('an order stuck while the first is open was not told in 33 minutes' if n[4] == n[3] else
                                                'an order stuck while the first is open: %d rings' % (n[4] - n[3]))
                else: table.append('  told %.1f minutes after it was stuck' % ((float(sorted(os.listdir(work + '/out/person'))[-1].split('-')[0]) - pushed) / 60))
            results[v] = (bad, table)
    finally:
        for v, work in works.items():
            keep_run(v, work)

def phases(v, base, net, results):
    """switch-on and way-back: one database, Grafana made again between steps."""
    H.clean(net)
    H.d('network', 'create', '--internal', net)
    mode = VARIANTS[v][3]
    start_shared(base, net, set())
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
            if KEPT[0]: H.write(os.path.join(KEPT[0], v, 'grafana-before-%s-%s.log' % (settings, files_of)), H.logs(container))
            H.d('rm', container)
        text = prepare(v, work, settings, 'new')
        if files_of == 'back':
            rev = before_rev()
            alerting = work + '/' + ALERTING
            shutil.rmtree(alerting)
            os.makedirs(alerting)
            for path in H.run(['git', '-C', REPO, 'ls-tree', '--name-only', rev, ALERTING]).split():
                H.write(os.path.join(work, path), git_show(rev, path).replace('for: 3m', 'for: 0s').replace('for: 15m', 'for: 0s'))
            files = {p: read(p) for p in PATCHED}
            if VARIANTS[v][0]: VARIANTS[v][0](files)
            H.write(alerting + os.path.basename(WAYBACK), files[WAYBACK])
            readable(work + '/grafana')
            text = git_show(rev, COMPOSE)
        start_grafana(v, work, net, text, hosts, volume)
        if not wait_up(v, net):
            raise AssertionError('grafana did not start (%s, %s): %s' % (settings, files_of, said(container)[-600:]))

    bad = []
    try:
        if mode == 'switch':
            make('off', 'new')
            if not routed(v):
                raise AssertionError('grafana routing from files not shown (off, new): %s' % said(container)[-600:])
            set_probes(base, {'eat-me'})
            time.sleep(150)
            if contact_types(v, net) != ['webhook']: bad.append('not set up: the entries are %s' % contact_types(v, net))
            if not heard(chat(work), NA, EAT): bad.append('not set up: our chat did not hear of it')
            if received(work, 'person'): bad.append('not set up: something reached Pushover')
            make('on', 'new')
            if contact_types(v, net) != ['pushover', 'webhook']: bad.append('set up: the entries are %s' % contact_types(v, net))
            set_probes(base, {'eat-me', 'sign-in-fleet'})
            time.sleep(420)   # the ringing group steps every 5 minutes
            address = PROBES['sign-in-fleet'][1]
            if not any(address in m.get('message', '') for m in rings(work).get('down', [])): bad.append('set up: a new outage did not ring')
            if not heard(chat(work), NA, address): bad.append('set up: our chat did not hear of it')
            make('off', 'new')
            if contact_types(v, net) != ['webhook']: bad.append('taken out: the entries are %s' % contact_types(v, net))
        else:
            make('on', 'new')
            time.sleep(20)
            if contact_types(v, net) != ['pushover', 'webhook'] or not set(person_titles()) <= set(rule_health(v, net)):
                bad.append('nothing to take back: %s' % contact_types(v, net))
            make('off', 'back')
            time.sleep(20)
            left = contact_types(v, net)
            if left: bad.append('the contact points are still there: %s' % left)
            stayed = sorted(set(person_titles()) & set(rule_health(v, net)))
            if stayed: bad.append('rules still there: %s' % stayed)
            if len([r for r in rule_health(v, net) if r.startswith('Local Critical')]) != 6: bad.append('not 6 Critical rules after the way back')
    except AssertionError as e:
        bad.append(str(e))
    finally:
        keep_run(v, work)
    results[v] = (bad, [])

def bad_name(v, base, results):
    """compose must refuse a contacts or hours file that is not there, and leave the container that was there."""
    work = os.path.join(base, v)
    os.makedirs(work, exist_ok=True)
    text = prepare(v, work, 'on', 'new', hours=(180, 300))
    text = '\n'.join(l for l in text.splitlines() if 'container_name:' not in l) + '\n'
    H.write(work + '/docker-compose.yml', text)
    args = H.DOCKER + ['compose', '-p', TAG + '-badname', '--project-directory', work, '-f', work + '/docker-compose.yml', '--env-file', work + '/proof.env']
    bad, first = [], ''

    def container():
        return subprocess.run(args + ['ps', '-a', '-q', 'grafana'], capture_output=True, text=True, env=clean_env()).stdout.strip()

    try:
        rows = ((CONTACTS_LINE + HOURS_LINE, True),
                ('DUTY_PERSON_CONTACTS=./grafana/duty-person/no-such-file.yaml\n' + HOURS_LINE, False),
                (CONTACTS_LINE + 'DUTY_PERSON_HOURS=./grafana/duty-person/no-such-hours.yaml\n', False))
        for line, must_work in rows:
            H.write(work + '/proof.env', line)
            p = subprocess.run(args + ['create', '--force-recreate', 'grafana'], capture_output=True, text=True, env=clean_env())
            if must_work and p.returncode: bad.append('compose refused the real files: ' + p.stderr[-400:])
            if not must_work and not p.returncode: bad.append('compose accepted a file that is not there')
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
        shutil.copytree(os.path.join(REPO, folder), os.path.join(work, folder), ignore=shutil.ignore_patterns('opening-hours'))
    if change:
        script = os.path.join(work, WATCH)
        with open(script) as f:
            text = f.read()
        H.write(script, H.cut(text, change[0], change[1]), 0o755)
    p = subprocess.run(['bash', work + '/watch-observability/test/test.sh'], capture_output=True, text=True, timeout=900)
    out = p.stdout + p.stderr
    rows = out.strip().splitlines()
    last = rows[-1] if rows else ''
    if p.returncode or not last.endswith(', 0 failed'):
        bad = [l for l in rows if l.startswith('FAIL')] or ['the tests did not finish: ' + out[-400:]]
    else:
        bad = []
    results[v] = (bad, ['  ' + last])

INSTALL_STEPS = r'''
set -e
mkdir -p /stub /etc/watch-observability /etc/systemd/system
for t in systemctl curl jq; do printf '#!/bin/sh\nexit 0\n' > /stub/$t; chmod 755 /stub/$t; done
export PATH=/stub:$PATH
cp -r /w /tmp/i && cd /tmp/i
echo http://127.0.0.1/hook > /etc/watch-observability/webhook-url
D=/etc/systemd/system/watch-observability.service.d/duty-person.conf
say() { if [ -e $D ]; then echo "STATE $1 asks=$(grep -c /etc/watch-observability/duty-person- $D)"; else echo "STATE $1 asks=0"; fi; }
bash install.sh >/dev/null; say empty
echo "MODES $(stat -c %a /etc/watch-observability/duty-person-to /etc/watch-observability/duty-person-sender | tr '\n' ' ')"
echo FAKE > /etc/watch-observability/duty-person-to
bash install.sh >/dev/null; say one
echo FAKE > /etc/watch-observability/duty-person-sender
bash install.sh >/dev/null; say both
echo FAKE > /etc/watch-observability/duty-person-next
printf '# hours: test\nthu 600 1380\n' > opening-hours
bash install.sh | grep -q '^opening hours: test$' && echo "HOURS said"
echo 'call +356 0000 1234' > /etc/watch-observability/duty-person-next
if bash install.sh >/dev/null 2>&1; then echo "NUMBER accepted"; else echo "NUMBER refused"; fi
echo FAKE > /etc/watch-observability/duty-person-next
[ -s /usr/local/lib/watch-observability/opening-hours ] && echo "HOURS placed"
say three
: > /etc/watch-observability/duty-person-to
bash install.sh >/dev/null; say emptied
'''

def install_check(v, base, results):
    change = VARIANTS[v][0]
    work = os.path.join(base, v)
    shutil.copytree(os.path.join(REPO, 'watch-observability'), work, ignore=shutil.ignore_patterns('opening-hours'))
    if change:
        with open(work + '/install.sh') as f:
            text = f.read()
        H.write(work + '/install.sh', H.cut(text, change[0], change[1]))
    readable(work)
    p = subprocess.run(H.DOCKER + ['run', '--rm', '--network', 'none', '--label', TAG, '-v', work + ':/w:ro', PY_IMAGE, 'bash', '-c', INSTALL_STEPS],
                       capture_output=True, text=True, timeout=600)
    got = dict(l.split()[1:3] for l in p.stdout.splitlines() if l.startswith('STATE '))
    bad = []
    if p.returncode or len(got) != 5:
        bad = ['install.sh did not finish: ' + (p.stdout + p.stderr)[-500:]]
    else:
        if got['empty'] != 'asks=0': bad.append('empty files: the unit already asks for them')
        if got['one'] != 'asks=0': bad.append('one file: the unit already asks for them')
        if got['both'] != 'asks=2': bad.append('both files: the unit does not ask for both')
        if got['three'] != 'asks=3': bad.append('next step written: the unit does not ask for it')
        if got['emptied'] != 'asks=0': bad.append('emptied: the unit still asks for them')
        if 'MODES 600 600' not in p.stdout: bad.append('the two files are not 0600')
        if 'HOURS said' not in p.stdout or 'HOURS placed' not in p.stdout: bad.append('the opening hours were not installed')
        if 'NUMBER refused' not in p.stdout: bad.append('a number in the next line was accepted')
    results[v] = (bad, [])

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--only'); ap.add_argument('--batch', type=int, default=5); ap.add_argument('--keep', action='store_true')
    ap.add_argument('--save')
    a = ap.parse_args()
    names = a.only.split(',') if a.only else list(VARIANTS)
    if any(n not in VARIANTS for n in names): raise SystemExit('unknown variant; known: ' + ', '.join(VARIANTS))
    mode = lambda v: VARIANTS[v][3]
    in_docker = [v for v in names if mode(v) != 'watcher']
    if in_docker:
        if subprocess.run(['docker', 'info'], capture_output=True).returncode: H.DOCKER[:0] = ['sudo', '-n']
        H.d('info', '--format', '{{.ServerVersion}}')
    base = tempfile.mkdtemp(prefix=TAG + '-'); os.chmod(base, 0o755)
    net, results = TAG + '-net', {}
    KEPT[0] = a.save or tempfile.mkdtemp(prefix=TAG + '-kept-')
    os.makedirs(KEPT[0], exist_ok=True)
    print('repo', REPO, '| work', base, '| Grafana logs and what arrived are kept in', KEPT[0])

    def folder(name):
        top = os.path.join(base, name)
        os.makedirs(top); os.chmod(top, 0o755)
        return top

    try:
        for v in [v for v in names if mode(v) == 'watcher']:
            watcher(v, base, results)
        for scenario in NORMAL:
            mine = [v for v in names if mode(v) == scenario]
            for n in range(0, len(mine), a.batch):
                run_batch(mine[n:n + a.batch], folder('%s-%d' % (scenario, n)), net, results)
        for scenario in ('opening', 'timing'):
            mine = [v for v in names if mode(v) == scenario]
            for n in range(0, len(mine), a.batch):
                timed(mine[n:n + a.batch], folder('%s-%d' % (scenario, n)), net, results)
        mine = [v for v in names if mode(v) == 'short-blind']
        for n in range(0, len(mine), a.batch):
            short_blind(mine[n:n + a.batch], folder('short-blind-%d' % n), net, results)
        for scenario in ('start-quiet', 'start-story'):
            mine = [v for v in names if mode(v) == scenario]
            for n in range(0, len(mine), a.batch):
                start_run(mine[n:n + a.batch], folder('%s-%d' % (scenario, n)), net, results)
        for v in [v for v in names if mode(v) in ('switch', 'back')]:
            phases(v, folder(v + '-run'), net, results)
        for v in [v for v in names if mode(v) == 'badname']:
            bad_name(v, base, results)
        for v in [v for v in names if mode(v) == 'install']:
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
        line, why = SHOWN.get(v, ('', []))
        if why:   # red whatever else it shows: a switch-off red for its own words too
            ok, word = False, 'RED: the routing from the files was not shown in use'
        elif must is None:
            ok, word = not bad, 'GREEN' if not bad else 'RED (wanted green)'
        else:
            ok = any(must in b for b in bad)
            word = 'RED, as it must be' if ok else 'NOT RED FOR "%s" (the switch-off proves nothing)' % must
        wrong += not ok
        print('\n%s  %s: %s' % ('ok  ' if ok else 'FAIL', v, word))
        if line: print('   ' + line)
        bad = why + bad
        if must is None or not ok: print('\n'.join(table))
        for b in bad[:12]: print('   -', b)
        if len(bad) > 12: print('   - and %d more' % (len(bad) - 12))
    print('\n%d of %d variants run, %d wrong' % (len(results), len(VARIANTS), wrong))
    sys.exit(1 if wrong or len(results) < len(VARIANTS) else 0)

if __name__ == '__main__':
    main()
