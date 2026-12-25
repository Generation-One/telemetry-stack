#!/usr/bin/env python3
"""Proof of the fleet's duty person on their phone, beside the mail (T-1224), without ringing or mailing anyone. Needs what
duty-person-proof.py needs (Docker with the compose plugin, openssl, this repo's git history) and uses its stand-ins: a
throwaway Grafana from docker-compose.yml, a stand-in for Pushover at its real name, a receiver in place of our alert chat,
a mail catcher that requires STARTTLS and the login, Loki and Prometheus, on a network with NO ROUTE OUT.

"Today's behaviour" is what every variant must keep: the same four mails (live and test, courier and held) to the same
people, and the same alerts in our chat.

  before         the files before this change
  fleet-on       set up: the live fleet's person rung for orders without a courier, an ordinary message for a held order,
                 nothing for test servers, the demo fleet or another fleet; no phone message holds an order number or link
  same-key       our person and the fleet's person are the same human with the same key: both work (ours is rung for the
                 delivery company saying it cannot work)
  not-set-up     no line in .env: nothing for Pushover
  key-missing    the line in .env but no key: Grafana starts, mail and chat as before, Pushover accepts nothing
  wrong-key      a key Pushover refuses: mail and chat as before
  old-container  the new files in a container made from the earlier docker-compose.yml: Grafana starts
  switch         on one database: off, on, off: the phone entries come and go, the mail entries stay
  key-lost       the key works, then stops: the next held order after a quiet spell is still mailed at once
  off-*          one protection removed; must be RED, and red for the stated reason (off-delete and off-own-uid run on one
                 database, as "switch" does)

As in held-order-email-proof.py, whose helpers do it: no line is pushed until Grafana's log says it applied the routing
from the files. Every variant that pushes prints that time and the push time, and is RED where it is not shown; mail to
anyone but the fleet's person or the tester after that time fails it (the switch variants push nothing). Each variant's
Grafana log, mails and what the stand-ins received are written to the --save folder. The switch-off that proves the check
itself is off-routing-wait, in that script.

On a host whose Docker is rootless (build1), start it inside Docker's network namespace.
usage: fleet-person-proof.py [--only v1,v2] [--batch N] [--keep] [--save DIR]
Exit 0 only when every variant was run and behaved as wanted. A variant that was not run is listed as NOT RUN.
"""
import argparse, importlib.util, json, os, shutil, sys, tempfile, time

spec = importlib.util.spec_from_file_location('duty', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'duty-person-proof.py'))
D = importlib.util.module_from_spec(spec)
spec.loader.exec_module(D)
H = D.H

REPO = D.REPO
TAG = D.TAG = H.TAG = os.environ.get('PROOF_TAG') or 't1224-fleet'
LIVE = D.LIVE
H.SCOPE['7713'] = H.SCOPE['7708']
FLEET_VALUE, WRONG_VALUE = 'FAKE-FLEET-VALUE', 'FAKE-WRONG-VALUE'
_OLD = "fields.get('user') == 'FAKE-USER-VALUE'"
assert D.FAKE.count(_OLD) == 1, 'NOT RUN: the stand-in in duty-person-proof.py changed'
D.FAKE = D.FAKE.replace(_OLD, "fields.get('user') in ('FAKE-USER-VALUE', 'FAKE-FLEET-VALUE')")
_KEPT = "        fields['accepted'] = ok\n"
assert D.FAKE.count(_KEPT) == 1, 'NOT RUN: the stand-in in duty-person-proof.py changed'
D.FAKE = D.FAKE.replace(_KEPT, "        ok = ok and not os.path.exists('/out/refuse')\n" + _KEPT)   # a key that stops working

PUSH = 'grafana/fleet-person/pushover.yaml'
FLEET = 'grafana/provisioning/alerting/local-fleet-person.yaml'
COMPOSE = 'docker-compose.yml'
PATCHED = (PUSH, FLEET, COMPOSE)
CONTACTS_LINE = 'FLEET_PERSON_CONTACTS=./grafana/fleet-person/pushover.yaml\n'
COURIER, HELD = 'courier', 'held'

T7713 = ('DSP_ORDER_NO_COURIER_TO_ASK (7713): Order {id}: no free courier in reach, so no offer can go out; the DSP looks again every '
         'minute. Phone a courier and send the offer by hand, or end the order (no offer since 2026-01-01T00:00:00.0000000Z, alert after 300 s).')

def c7713(i): return T7713.format(id=i)
def c7708(i): return H.T7708.format(id=i)
def held(i): return H.T7709.format(id=i, a=0, c='DELIVERY_NOT_READY', f='[redacted]')

# name: (env, tenant, age, (code, text), mail: (who, which) or None, our chat hears of it)
CASES = {
    'live-7713':  ('prod', 'localcoop', 0, ('7713', c7713), ('live', COURIER), True),
    'live-7708':  ('prod', 'localcoop', 0, ('7708', c7708), ('live', COURIER), True),
    'live-held':  ('prod', 'localcoop', 0, ('7709', held),  ('live', HELD),    True),
    'test-7713':  ('dev',  'dev1a',     0, ('7713', c7713), ('test', COURIER), True),
    'test-held':  ('dev',  'dev1a',     0, ('7709', held),  ('test', HELD),    True),
    'demo-7713':  ('prod', 'demo',      0, ('7713', c7713), None,              True),
    'other-7708': ('prod', 'chinatown', 0, ('7708', c7708), None,              True),
    'test-7708':  ('dev',  'dev1a',     0, ('7708', c7708), ('test', COURIER), True),
    'test-7713b': ('dev',  'dev1a',     0, ('7713', c7713), ('test', COURIER), True),
}
IDS = {name: '00000000-0000-4000-8000-%012d' % (122800 + n) for n, name in enumerate(CASES)}
# what the fleet's person gets on the phone: which message -> (priority, how many orders it counts)
PHONE = {COURIER: (2, 2), HELD: (0, 1)}
SCREEN = 'fleet.the-local.one/ops'
# the fleet messages carry no order, so they are told apart from our own person's by their titles
TITLES = {COURIER: 'orders without a courier', HELD: 'money is waiting'}
OURS = 'orders cannot be taken or delivered'   # the duty person's ring for the delivery company saying it cannot work

def which_message(m):
    return next((which for which, words in TITLES.items() if words in m.get('title', '')), None)

def counted(m):
    tail = m.get('title', '').rsplit('(', 1)[-1].rstrip(')')
    return int(tail) if tail.isdigit() else -1

# ---------------------------------------------------------------- the switch-offs
def off_mount(f):
    f[COMPOSE] = H.cut_block(f[COMPOSE], '      - type: bind\n        source: ${FLEET_PERSON_CONTACTS', '      - ./grafana/provisioning:/etc/grafana/provisioning\n')
def off_not_set(f):
    f[COMPOSE] = H.cut(f[COMPOSE], 'export FLEET_PERSON_TO="$${FLEET_PERSON_TO:-not-set}"', 'export FLEET_PERSON_TO')
def off_own_uid(f): f[PUSH] = H.cut(f[PUSH], '      - uid: fleet-courier-live-push\n', '      - uid: fleet-courier-live\n')
def off_test(f): f[PUSH] = H.cut(f[PUSH], '    name: fleet-courier-live\n', '    name: fleet-courier-test\n')
def off_ring(f): f[PUSH] = H.cut(f[PUSH], "          priority: '2'", "          priority: '0'")
def off_resolve(f): f[PUSH] = H.cut(f[PUSH], 'disableResolveMessage: true', 'disableResolveMessage: false')
def off_order_link(f):
    at = '            Open your fleet screen now: fleet.the-local.one/ops\n'
    f[PUSH] = H.cut(f[PUSH], at, at + '            {{ range .Alerts.Firing }}{{ .Annotations.order_link }}\n            {{ end }}\n')
def off_order_number(f):
    at = '            Open your fleet screen today: fleet.the-local.one/ops\n'
    f[PUSH] = H.cut(f[PUSH], at, at + '            {{ range .Alerts.Firing }}{{ .Labels.order_id }}\n            {{ end }}\n')
def off_delete(f): f[FLEET] = H.cut(f[FLEET], 'deleteContactPoints:', 'ignored:').split('ignored:')[0]

# name: (change, settings, files, words a switch-off must be red with)
VARIANTS = {
    'before':        (None,        'off',   'before', None),
    'fleet-on':      (None,        'on',    'new',    None),
    'same-key':      (None,        'same',  'new',    None),
    'not-set-up':    (None,        'off',   'new',    None),
    'key-missing':   (None,        'nokey', 'new',    None),
    'wrong-key':     (None,        'wrong', 'new',    None),
    'old-container': (None,        'off',   'old',    None),
    # The key works, then stops working. After a quiet spell the next held order must still be mailed at once.
    'key-lost':      (None,        'on',    'new',    None),
    'off-resolve':   (off_resolve, 'on',    'new',    'the second order waited for the next step'),
    'off-mount':     (off_mount,   'on',    'new',    'set up, but the phone entries are'),
    'off-not-set':   (off_not_set, 'nokey', 'new',    'did not start: user key not found'),
    'off-test':      (off_test,    'on',    'new',    'the courier message is [(2, 3)]'),
    'off-ring':      (off_ring,    'on',    'new',    'the courier message is [(0, 2)]'),
    'off-order-link':   (off_order_link,   'on', 'new', 'a phone message holds an order link'),
    'off-order-number': (off_order_number, 'on', 'new', 'a phone message holds an order number'),
    'switch':        (None,        None,    'new',    None),
    'off-delete':    (off_delete,  None,    'new',    'taken out, but the phone entries are still there'),
    # On a database that already holds the mail entries, as the server's does: the phone entry would take the mail's place.
    'off-own-uid':   (off_own_uid, None,    'new',    'set up: the entries are not as wanted'),
}
SWITCHED = ('switch', 'off-delete', 'off-own-uid')
LOST = ('key-lost', 'off-resolve')
# Two held orders, one after the other, for LOST.
LATER = {name: ('prod', 'localcoop', 0, ('7709', held), ('live', HELD), True) for name in ('first', 'second')}
LATER_IDS = {name: '00000000-0000-4000-8000-%012d' % (122900 + n) for n, name in enumerate(LATER)}

# ---------------------------------------------------------------- files and containers
def before_rev():
    return H.run(['git', '-C', REPO, 'log', '--diff-filter=A', '--format=%H', '--', PUSH]).split()[-1] + '^'

def prepare(v, work, settings, files_of):
    files = {p: D.read(p) for p in PATCHED}
    if VARIANTS[v][0]: VARIANTS[v][0](files)
    shutil.rmtree(work + '/grafana', ignore_errors=True)
    shutil.copytree(os.path.join(REPO, 'grafana'), work + '/grafana', ignore=shutil.ignore_patterns('secrets'))
    alerting = work + '/grafana/provisioning/alerting/'
    for name in ('local-live-alerts.yaml', 'local-person-alerts.yaml'):   # how long a thing must be down is proved elsewhere
        with open(alerting + name) as f:
            shorter = f.read()
        for old in ('for: 3m', 'for: 5m', 'for: 15m'):
            shorter = shorter.replace(old, 'for: 0s')
        H.write(alerting + name, shorter)
    live = alerting + 'local-live-alerts.yaml'
    with open(live) as f:
        text = f.read()
    if v in LOST:   # a 2 minute window and a 10 minute step for held orders, so that a quiet spell takes minutes, not hours
        rule = work + '/grafana/provisioning/alerting/local-held-order-alerts.yaml'
        with open(rule) as f:
            held_text = f.read()
        H.write(rule, H.cut(H.cut(held_text, '{ from: 5400, to: 0 }', '{ from: 120, to: 0 }'), '[90m]', '[2m]'))
        text = H.cut(text, H.LIVE_SLOT, H.LIVE_SLOT.replace('1h', '10m'))
    H.write(live, text)
    H.write(os.path.join(work, PUSH), files[PUSH])
    H.write(os.path.join(work, FLEET), files[FLEET])
    if files_of == 'before':
        os.remove(os.path.join(work, FLEET))
    secrets = work + '/grafana/provisioning/secrets'
    H.write(secrets + '/local-live-alerts-webhook-url', 'http://chat:8080/cgi-bin/alert')
    H.write(secrets + '/smtp-key', H.KEY + '\n')
    fleet = {'on': FLEET_VALUE, 'same': D.USER_VALUE, 'wrong': WRONG_VALUE}.get(settings)
    values = {'duty-person-sender': D.SENDER_VALUE, 'fleet-person-to': fleet, 'duty-person-to': D.USER_VALUE if settings == 'same' else None}
    for name, value in values.items():
        if value:
            H.write(secrets + '/' + name, value + '\n')
        elif os.path.exists(secrets + '/' + name):
            os.remove(secrets + '/' + name)
    env = {'GRAFANA_SMTP_ENABLED': 'true', 'GRAFANA_SMTP_HOST': H.HOST, 'GRAFANA_SMTP_USER': H.LOGIN,
           'HELD_ORDER_EMAIL_LIVE': H.LIVE_TO, 'HELD_ORDER_EMAIL_TEST': H.TEST_TO}
    text = ''.join('%s=%s\n' % kv for kv in env.items())
    if settings == 'same':   # our own person set up too, next step written
        H.write(secrets + '/duty-person-next', D.NEXT_VALUE + '\n')
    if settings in ('on', 'same', 'nokey', 'wrong'): text += CONTACTS_LINE
    if settings == 'same': text += D.CONTACTS_LINE
    H.write(work + '/proof.env', text)
    H.write(work + '/alert-sink/cgi-bin/duty-person', D.read(D.SINK))
    D.readable(work + '/grafana')
    D.readable(work + '/alert-sink')
    return D.git_show(before_rev(), COMPOSE) if files_of in ('before', 'old') else files[COMPOSE]

def start_mail(v, work, net):
    certs = work + '/mailcerts'
    os.makedirs(certs, exist_ok=True)
    H.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '2', '-subj', '/CN=mail-' + v,
           '-keyout', certs + '/key.pem', '-out', certs + '/cert.pem'])
    D.readable(certs)
    H.d('run', '-d', '--name', D.name_of(v, 'mail'), '--network', net, '--network-alias', 'mail-' + v, '--label', TAG, '--memory', '256m',
        '-v', certs + ':/certs:ro', '-e', 'MP_SMTP_TLS_CERT=/certs/cert.pem', '-e', 'MP_SMTP_TLS_' + 'KEY=/certs/key.pem',
        '-e', 'MP_SMTP_REQUIRE_STARTTLS=true', '-e', 'MP_SMTP_AUTH=%s:%s' % (H.LOGIN, H.KEY), H.MAIL_IMAGE)

def start_grafana(v, work, net, text, hosts, volume=None):
    service = D.compose_service(work, text)
    env = dict(service['environment'])
    env.update({'GF_SMTP_HOST': 'mail-%s:1025' % v, 'GF_SMTP_SKIP_VERIFY': 'true', 'SSL_CERT_FILE': '/certs/cert.pem',
                'GF_PLUGINS_PREINSTALL_DISABLED': 'true', 'GF_ANALYTICS_CHECK_FOR_UPDATES': 'false', 'GF_ANALYTICS_REPORTING_ENABLED': 'false'})
    args = ['run', '-d', '--name', D.name_of(v, 'grafana'), '--network', net, '--label', TAG, '--memory', '768m', '-v', work + '/certs:/certs:ro']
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

def entries(v, net):
    """{contact point: sorted types} for the fleet's four."""
    out = {}
    for c in D.api(v, net, '/api/v1/provisioning/contact-points'):
        if c['name'].startswith(('fleet-courier-', 'fleet-held-orders-')):
            out.setdefault(c['name'], []).append(c['type'])
    return {name: sorted(types) for name, types in out.items()}

WITH_PHONE = {'fleet-courier-live': ['email', 'pushover'], 'fleet-courier-test': ['email'],
              'fleet-held-orders-live': ['email', 'pushover'], 'fleet-held-orders-test': ['email']}
MAIL_ONLY = {name: ['email'] for name in WITH_PHONE}

# ---------------------------------------------------------------- judging
def mail_faults(v, net, since=None):
    every = H.mails(v, net)
    got = []
    for m in [m for m in every if not H.strangers([m])]:
        which = COURIER if 'without a courier' in m['subject'] else HELD if 'waiting for' in m['subject'] else m['subject']
        who = 'live' if m['to'] == [H.LIVE_TO] else 'test' if m['to'] == [H.TEST_TO] else str(m['to'])
        inside = tuple(sorted(n for n, i in IDS.items() if i in m['text'] + m['html']))
        got.append((who, which, inside))
    bad = H.stranger_faults(every, since)   # to anyone else: judged apart, from when our routing was in use
    for who in ('live', 'test'):
        for which in (COURIER, HELD):
            want = tuple(sorted(n for n, c in CASES.items() if c[4] == (who, which)))
            mine = [g for g in got if g[0] == who and g[1] == which]
            if not mine: bad.append('mail: %s %s list missing' % (who, which))
            elif len(mine) != 1 or mine[0][2] != want: bad.append('mail: %s %s list is %s, wanted one with %s' % (who, which, [g[2] for g in mine], want))
    if len(got) > 4: bad.append('mail: %d mails, wanted 4' % len(got))
    return bad

def judge(v, work, net, up, since=None):
    _, settings, files_of, _ = VARIANTS[v]
    if not up:
        D.starved(v)   # killed while the batch waited
        log = D.said(D.name_of(v, 'grafana'))
        why = 'user key not found' if 'user key not found' in log else 'another reason'
        return ['grafana did not start: %s: %s' % (why, log[-900:])], []
    bad, table = mail_faults(v, net, since), []
    alerts = D.chat(work)
    for case, c in CASES.items():
        if not D.heard(alerts, 'Local Critical alert 77xx', IDS[case]): bad.append('%s: our chat did not hear of it' % case)
    if [a for a in alerts if a['labels'].get('team') in ('fleet', 'fleet-courier')]: bad.append('a fleet alert reached our chat')
    log = D.said(D.name_of(v, 'grafana'))
    if files_of == 'new':
        word = {'on': 'fleet person: ON', 'same': 'fleet person: ON', 'wrong': 'fleet person: ON', 'off': 'fleet person: OFF',
                'nokey': 'fleet person: NOT REACHED'}[settings]
        if word not in log: bad.append('the log does not say "%s"' % word)
    phone = settings in ('on', 'same', 'nokey', 'wrong') and files_of == 'new'
    want_entries = WITH_PHONE if phone else MAIL_ONLY
    have = entries(v, net)
    if have != want_entries: bad.append('%s, but the phone entries are not as wanted: %s' % ('set up' if phone else 'not set up', have))
    messages = D.received(work, 'person')
    sent = [json.dumps(m) for m in messages]   # no order may leave by phone, in any field of any message
    if any(i in s for s in sent for i in IDS.values()): bad.append('a phone message holds an order number')
    if any('/orders/' in s for s in sent): bad.append('a phone message holds an order link')
    theirs = [m for m in messages if which_message(m)]
    ours = [m for m in messages if not which_message(m)]
    if any(SCREEN not in m.get('message', '') for m in theirs): bad.append('a phone message has no fleet screen address')
    if settings in ('on', 'same'):
        key = FLEET_VALUE if settings == 'on' else D.USER_VALUE
        if [m for m in theirs if m.get('user') != key]: bad.append('a fleet message went to another key')
        for which, wanted in PHONE.items():
            got = sorted({(int(m.get('priority', 0)), counted(m)) for m in theirs if m.get('accepted') and which_message(m) == which})
            table.append('  %-8s phone: %s' % (which, ', '.join('%s for %d order(s)' % ({2: 'RINGS', 0: 'message'}.get(p, p), n) for p, n in got) or '-'))
            if got != [wanted]:
                bad.append('phone: the %s message is %s, wanted %s' % (which, got or 'missing', [wanted]))
        for m in theirs:
            if str(m.get('priority')) == '2' and (m.get('retry'), m.get('expire')) != ('60', '1800'): bad.append('wrong retry or expire')
            if 'DSP_' in m.get('message', ''): bad.append('a log line is in the phone message')
        if settings == 'same' and not any(m.get('accepted') and m.get('user') == D.USER_VALUE and OURS in m.get('title', '') for m in ours):
            bad.append('same key: our own person was not rung')
        if settings == 'on' and ours: bad.append('our own person is not set up, but got %d messages' % len(ours))
    elif settings in ('nokey', 'wrong'):
        if not theirs: bad.append('nothing was even tried on the phone')
        if any(m.get('accepted') for m in theirs): bad.append('Pushover accepted a message with a missing or wrong key')
    elif messages:
        bad.append('%d messages reached Pushover while nothing is set up' % len(messages))
    return bad, table

def run_batch(batch, base, net, results):
    H.clean(net)
    H.d('network', 'create', '--internal', net)
    loki = D.start_shared(base, net, set())
    works, kept = {}, set()
    try:
        for v in batch:
            _, settings, files_of, _ = VARIANTS[v]
            works[v] = os.path.join(base, v)
            os.makedirs(works[v], exist_ok=True)
            os.chmod(works[v], 0o755)
            text = prepare(v, works[v], settings, files_of)
            hosts = D.start_stand_ins(v, works[v], net)
            start_mail(v, works[v], net)
            start_grafana(v, works[v], net, text, hosts)
        up = {v: D.wait_up(v, net) for v in batch}
        since = D.routed_all(batch, up)
        D.set_probes(base, {'fleet-says'})
        sent = H.push(loki, list(CASES), cases=CASES, ids=IDS)
        print('batch', batch, ': up %s, lines pushed, waiting 200 s' % [v for v in batch if up[v]])
        time.sleep(200)
        for v in batch:
            try:
                results[v] = judge(v, works[v], net, up[v] and H.running(D.name_of(v, 'grafana')), since.get(v))
                if v in since: D.show(v, since[v], sent)
            finally:
                D.keep_run(v, works[v], lambda: H.mails(v, net))
                kept.add(v)
    finally:
        for v, work in works.items():
            if v not in kept:
                D.keep_run(v, work, lambda: H.mails(v, net))

def lost_key(batch, base, net, results):
    """First order: mail and phone. The key stops working. The order leaves. A second order: its mail must not wait."""
    H.clean(net)
    H.d('network', 'create', '--internal', net)
    loki = D.start_shared(base, net, set())
    works, kept = {}, set()
    try:
        for v in batch:
            works[v] = os.path.join(base, v)
            os.makedirs(works[v], exist_ok=True)
            os.chmod(works[v], 0o755)
            text = prepare(v, works[v], 'on', 'new')
            hosts = D.start_stand_ins(v, works[v], net)
            start_mail(v, works[v], net)
            start_grafana(v, works[v], net, text, hosts)
        up = {v: D.wait_up(v, net) for v in batch}
        since = D.routed_all(batch, up)
        start = time.time()
        sent = H.push(loki, ['first'], cases=LATER, ids=LATER_IDS)
        print('batch', batch, ': first held order pushed, waiting 150 s')
        time.sleep(150)

        def mailed(v, name):
            return any(LATER_IDS[name] in m['text'] + m['html'] for m in H.mails(v, net))

        bad = {v: [] if up[v] else ['grafana did not start'] for v in batch}
        for v in batch:
            if bad[v]: continue
            if not mailed(v, 'first'): bad[v].append('the first order was never mailed, so nothing is proved')
            if not any(m.get('accepted') and which_message(m) == HELD for m in D.received(works[v], 'person')):
                bad[v].append('the first order never reached the phone, so nothing is proved')
            H.write(works[v] + '/out/refuse', 'the key stops working\n')
        # Not sooner: Grafana re-sends a finished alert for 15 minutes, and a second order that lands on such a re-send can wait for
        # the next step whatever the phone does. 1500 s is past that and well before the 10 minute step after it.
        print('batch', batch, ': the key stops working; waiting until 1500 s after the first order')
        time.sleep(max(0, start + 1500 - time.time()))
        H.push(loki, ['second'], cases=LATER, ids=LATER_IDS)
        print('batch', batch, ': second held order pushed, waiting 150 s')
        time.sleep(150)
        for v in batch:
            try:
                if not bad[v] and not mailed(v, 'second'): bad[v].append('the second order waited for the next step')
                if v in since:
                    bad[v] += H.stranger_faults(H.mails(v, net), since[v])
                    D.show(v, since[v], sent)
                results[v] = (bad[v], [])
            finally:
                D.keep_run(v, works[v], lambda: H.mails(v, net))
                kept.add(v)
    finally:
        for v, work in works.items():
            if v not in kept:
                D.keep_run(v, work, lambda: H.mails(v, net))

def switched(v, base, net, results):
    """One database: off, on, off, as the README does it."""
    H.clean(net)
    H.d('network', 'create', '--internal', net)
    D.start_shared(base, net, set())
    work = os.path.join(base, v)
    os.makedirs(work, exist_ok=True)
    os.chmod(work, 0o755)
    volume = '%s-data-%s' % (TAG, v)
    H.d('volume', 'create', '--label', TAG, volume)
    prepare(v, work, 'off', 'new')   # the sink's files must be there before the sink starts
    hosts = D.start_stand_ins(v, work, net)
    start_mail(v, work, net)
    container = D.name_of(v, 'grafana')
    bad = []
    try:
        for step, settings, want in (('at first', 'off', MAIL_ONLY), ('set up', 'on', WITH_PHONE), ('taken out', 'off', MAIL_ONLY)):
            if step != 'at first':
                H.d('stop', '-t', '60', container)
                if D.KEPT[0]: H.write(os.path.join(D.KEPT[0], v, 'grafana-before-%s.log' % settings), H.logs(container))
                H.d('rm', container)
            start_grafana(v, work, net, prepare(v, work, settings, 'new'), hosts, volume)
            if not D.wait_up(v, net):
                bad.append('%s: grafana did not start: %s' % (step, D.said(container)[-600:]))
                break
            time.sleep(10)
            have = entries(v, net)
            if have != want:
                word = 'taken out, but the phone entries are still there' if step == 'taken out' else '%s: the entries are not as wanted' % step
                bad.append('%s: %s' % (word, have))
    finally:
        D.keep_run(v, work, lambda: H.mails(v, net))
    results[v] = (bad, [])

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--only'); ap.add_argument('--batch', type=int, default=4); ap.add_argument('--keep', action='store_true')
    ap.add_argument('--save')
    a = ap.parse_args()
    names = a.only.split(',') if a.only else list(VARIANTS)
    if any(n not in VARIANTS for n in names): raise SystemExit('unknown variant; known: ' + ', '.join(VARIANTS))
    if D.subprocess.run(['docker', 'info'], capture_output=True).returncode: H.DOCKER[:0] = ['sudo', '-n']
    H.d('info', '--format', '{{.ServerVersion}}')
    base = tempfile.mkdtemp(prefix=TAG + '-'); os.chmod(base, 0o755)
    net, results = TAG + '-net', {}
    D.KEPT[0] = a.save or tempfile.mkdtemp(prefix=TAG + '-kept-')
    os.makedirs(D.KEPT[0], exist_ok=True)
    print('repo', REPO, '| work', base, '| Grafana logs, mails and what arrived are kept in', D.KEPT[0])
    try:
        normal = [v for v in names if v not in SWITCHED + LOST]
        for n in range(0, len(normal), a.batch):
            top = os.path.join(base, str(n))
            os.makedirs(top); os.chmod(top, 0o755)
            run_batch(normal[n:n + a.batch], top, net, results)
        lost = [v for v in names if v in LOST]
        if lost:
            top = os.path.join(base, 'lost-run')
            os.makedirs(top); os.chmod(top, 0o755)
            lost_key(lost, top, net, results)
        for v in [v for v in names if v in SWITCHED]:
            top = os.path.join(base, v + '-run')
            os.makedirs(top); os.chmod(top, 0o755)
            switched(v, top, net, results)
    finally:
        H.clean(net)
        if not a.keep: shutil.rmtree(base, ignore_errors=True)
    for v in D.NOT_RUN:   # a slow or starved box says nothing either way (duty-person-proof.py, wait_up)
        results.pop(v, None)
    wrong = 0
    for v in VARIANTS:
        if v not in results:
            print('\nNOT RUN  ' + v + (' (%s)' % D.NOT_RUN[v] if v in D.NOT_RUN else '')); continue
        bad, table = results[v]
        must = VARIANTS[v][3]
        line, why = D.SHOWN.get(v, ('', []))
        if why:   # red whatever else it shows: a switch-off red for its own words too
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
        if v in ('fleet-on', 'same-key'): print('\n'.join(table))
        for b in bad[:12]: print('   -', b)
        if len(bad) > 12: print('   - and %d more' % (len(bad) - 12))
    print('\n%d of %d variants run, %d wrong' % (len(results), len(VARIANTS), wrong))
    sys.exit(1 if wrong or len(results) < len(VARIANTS) else 0)

if __name__ == '__main__':
    main()
