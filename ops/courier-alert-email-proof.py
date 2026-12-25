#!/usr/bin/env python3
"""Proof of the courier alerts (T-1224) without mailing or paging anyone. It needs what held-order-email-proof.py needs
(Docker with the compose plugin, openssl, this repo's git history) and uses its throwaway Grafana, Loki, mail catcher
and chat receiver, on a network with NO ROUTE OUT. About 40 minutes. It pushes made-up log lines and prints who got what.

  shipped, unconfigured, no-address, broken-query, new-order, change-way, way-back   must be GREEN
  off-*   one protection removed; must be RED, and red for the stated reason

new-order: a second order that starts waiting is mailed within the next 5 minute step, in one list with the first.
change-way: on the same data, the live contact point is changed to another type (a webhook, standing in for any other
way) and nothing else: the next order goes that way and is not mailed.
way-back: Grafana is started with these files, then again on the SAME data as README "Way back" says (the alerting files
from before this change, taken from git, plus ops/courier-alerts-way-back.yaml): the rule and contact points must be gone.

As in held-order-email-proof.py, whose helpers do it: nothing is pushed until Grafana's log says it applied the routing
from the files; each variant that pushes prints both times and is RED where that is not shown; mail to anyone but the
fleet's person or the tester after that time fails the variant; and each variant's log, mails and chat messages are
written to the --save folder. The switch-off that proves the check itself is off-routing-wait, in that script.

usage: courier-alert-email-proof.py [--only v1,v2] [--batch N] [--keep] [--save DIR]
Exit 0 only when every variant was run and behaved as wanted. A variant that was not run is listed as NOT RUN.
"""
import argparse, importlib.util, json, os, shutil, subprocess, sys, tempfile, time

spec = importlib.util.spec_from_file_location('held', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'held-order-email-proof.py'))
H = importlib.util.module_from_spec(spec)
spec.loader.exec_module(H)

COURIER = H.RULES + 'local-courier-alerts.yaml'
WAYBACK = 'ops/courier-alerts-way-back.yaml'
TITLE = 'Local order waiting for a courier'
SUBJECT = 'without a courier'
H.TAG = 't1224-proof'
H.PATCHED = H.PATCHED + (COURIER,)
H.WAYBACK = WAYBACK
H.SCOPE['7713'] = H.SCOPE['7708']

# ---------------------------------------------------------------- the made-up lines
T7713 = ('DSP_ORDER_NO_COURIER_TO_ASK (7713): Order {id}: no free courier in reach, so no offer can go out; the DSP looks again every '
         'minute. Phone a courier and send the offer by hand, or end the order (no offer since 2026-01-01T00:00:00.0000000Z, alert after 300 s).')

def line(code):
    text = H.T7708 if code == '7708' else T7713
    return (code, lambda i: text.format(id=i))

# name: (env, tenant, age in minutes, (code, text), who gets the fleet email, does our chat hear of it)
CASES = {
    'live-7708':       ('prod', 'localcoop', 0,  line('7708'), 'live', True),
    'live-changed':    ('prod', 'localcoop', 8,  line('7713'), 'live', True),   # the same order as live-7708, before it
    'live-7713':       ('prod', 'localcoop', 0,  line('7713'), 'live', True),
    'live-7708-8min':  ('prod', 'localcoop', 8,  line('7708'), 'live', True),
    'live-7713-8min':  ('prod', 'localcoop', 8,  line('7713'), 'live', True),
    'live-7713-20min': ('prod', 'localcoop', 20, line('7713'), None,   False),
    'demo-7708':       ('prod', 'demo',      0,  line('7708'), None,   True),
    'demo-7713':       ('prod', 'demo',      0,  line('7713'), None,   True),
    'other-fleet':     ('prod', 'chinatown', 0,  line('7713'), None,   True),
    'test-7708':       ('dev',  'dev1a',     0,  line('7708'), 'test', True),
    'test-7713':       ('dev',  'red-fleet', 0,  line('7713'), 'test', True),
}
LATER = {
    'first':  ('prod', 'localcoop', 0, line('7713'), 'live', True),
    'second': ('prod', 'localcoop', 0, line('7708'), 'live', True),
}
IDS = {name: '00000000-0000-4000-8000-%012d' % (122500 + n) for n, name in enumerate(CASES)}
IDS['live-changed'] = IDS['live-7708']   # one order that went from 7713 to 7708: it must be listed once
LATER_IDS = {name: '00000000-0000-4000-8000-%012d' % (122600 + n) for n, name in enumerate(LATER)}

# ---------------------------------------------------------------- the variants
TENANT_FILTER = '| deployment_environment_name="dev" or service_tenant_name="localcoop" '
TENANT_MATCHER = "          - ['service_tenant_name', '=', 'localcoop']\n"

def off_query_fleet(f): f[COURIER] = H.cut(f[COURIER], TENANT_FILTER)
def off_matcher(f): f[H.POLICY] = H.cut(f[H.POLICY], TENANT_MATCHER)
def off_both_fleet(f):
    off_query_fleet(f); off_matcher(f)
def broken(f): f[COURIER] = H.cut(f[COURIER], 'count_over_time(', 'count_over_time_broken(')
def off_route_fleet(f):
    broken(f); off_matcher(f)
def off_window(f):
    f[COURIER] = H.cut(f[COURIER], '[12m]', '[5m]'); f[H.CRIT] = H.cut(f[H.CRIT], '[12m]', '[5m]')
def off_semicolon(f):
    f[COURIER] = H.cut(H.cut(f[COURIER], "{HELD_ORDER_EMAIL_LIVE};'", "{HELD_ORDER_EMAIL_LIVE}'"), "{HELD_ORDER_EMAIL_TEST};'", "{HELD_ORDER_EMAIL_TEST}'")
def off_one_per_order(f): f[COURIER] = H.cut(f[COURIER], 'order_id) (count_over_time(', 'order_id, alert_code) (count_over_time(')
def off_way_back(f): f[WAYBACK] = H.cut(f[WAYBACK], 'deleteRules:', 'ignored:').split('ignored:')[0]

# name: (change, settings, mode, words a switch-off must be red with)
VARIANTS = {
    'shipped':               (None,            'full',       'normal', None),
    'unconfigured':          (None,            'none',       'nomail', None),
    'no-address':            (None,            'no-address', 'nomail', None),
    'broken-query':          (broken,          'full',       'broken', None),
    'new-order':             (None,            'full',       'second', None),
    'change-way':            (None,            'full',       'swap',   None),
    'way-back':              (None,            'full',       'back',   None),
    'off-query-fleet':       (off_query_fleet, 'full',       'normal', 'a fleet-courier alert reached our chat'),
    'off-both-fleet':        (off_both_fleet,  'full',       'normal', 'demo-7713: fleet email'),
    'off-route-fleet':       (off_route_fleet, 'full',       'broken', 'unexpected email'),
    'off-window':            (off_window,      'full',       'normal', 'live-7713-8min: fleet email count 0'),
    'off-one-per-order':     (off_one_per_order, 'full',     'normal', 'listed 2 times'),
    'off-address-semicolon': (off_semicolon,   'no-address', 'nomail', 'did not start'),
    'off-way-back-file':     (off_way_back,    'full',       'back',   'still there'),
}
H.VARIANTS = VARIANTS
# With the query filter gone, the live route must still keep the demo fleet from the duty person.
MUST_NOT = {'off-query-fleet': 'demo-7713: fleet email'}

# ---------------------------------------------------------------- judging
def grafana(v): return '%s-%s-grafana' % (H.TAG, v)

def logs(v):
    p = subprocess.run(H.DOCKER + ['logs', '--tail', '15', grafana(v)], capture_output=True, text=True)
    return (p.stdout + p.stderr)[-900:]

def loaded(v, net):
    """(rule name -> health, courier contact point names, top route)"""
    g = 'http://%s:3000' % H.ip(grafana(v), net)
    groups = json.loads(H.http(g + '/api/prometheus/grafana/api/v1/rules', headers=H.API)[1])['data']['groups']
    rules = {r['name']: r.get('health') for grp in groups for r in grp['rules']}
    points = json.loads(H.http(g + '/api/v1/provisioning/contact-points', headers=H.API)[1])
    top = json.loads(H.http(g + '/api/v1/provisioning/policies', headers=H.API)[1]).get('receiver')
    return rules, sorted(set(c['name'] for c in points if c['name'].startswith('fleet-courier'))), top

def wait_routed(v, net):
    """When this variant's Grafana applied the routing from the files, or None. Nothing is pushed before this returns."""
    since = H.wait_routing(grafana(v))
    if since:   # only a failing rule can have sent mail by now, through Grafana's built-in routing
        early = [m for m in H.strangers(H.mails(v, net)) if (H.when(m['at']) or since) < since]
        if early: print(v, 'before our routing was in use, mailed by the built-in one (not judged):', [(m['to'], m['subject']) for m in early])
    return since

def judge(v, base, net, up, since=None):
    """Returns (list of failures, lines 'who got what')."""
    _, _, mode, _ = VARIANTS[v]
    if not up:
        return ['grafana did not start: ' + logs(v)], []
    bad, table = [], []
    rules, _, top = loaded(v, net)
    crit = [n for n in rules if n.startswith('Local Critical')]
    if len(crit) != 6: bad.append('our alerts: %d of 6 Critical rules loaded' % len(crit))
    bad += ['our alerts: rule "%s" is in error' % n for n in crit if rules[n] == 'error']
    if H.HELD_TITLE not in rules: bad.append('held rule not loaded')
    if TITLE not in rules: bad.append('courier rule not loaded')
    elif mode == 'broken' and rules[TITLE] != 'error': bad.append('the broken courier rule does not show an error')
    elif mode != 'broken' and rules[TITLE] == 'error': bad.append('courier rule is in error')
    if top != 'local-platform-lead': bad.append('top route is %s, not our chat' % top)
    chat, every = H.chat_alerts(base, v), H.mails(v, net)
    bad += H.stranger_faults(every, since)
    got = [m for m in every if not H.strangers([m])]   # from here on only mail to the fleet's person or the tester counts
    fleet_in_chat = [a for a in chat if a['labels'].get('team') == 'fleet-courier']
    if mode == 'broken' and not fleet_in_chat: bad.append('our chat did not hear that the courier rule fails')
    if mode != 'broken' and fleet_in_chat: bad.append('a fleet-courier alert reached our chat')
    for case, (env, tenant, age, _line, want, want_chat) in CASES.items():
        i = IDS[case]
        if mode != 'normal': want = None
        mine = [m for m in got if i in m['text'] or i in m['html']]
        heard = [a for a in chat if a['labels'].get('alertname', '').startswith('Local Critical') and i in a['labels'].get('event', '')]
        who = ', '.join(sorted({'duty person' if H.LIVE_TO in m['to'] else 'tester' if H.TEST_TO in m['to'] else 'SOMEONE ELSE'
                                for m in every if i in m['text'] or i in m['html']})) or '-'
        table.append('  %-17s fleet email: %-14s our chat: %s' % (case, who, 'yes' if heard else '-'))
        if bool(heard) != want_chat: bad.append('%s: our chat %s' % (case, 'did not hear of it' if want_chat else 'heard of it (too old for the window)'))
        if len(mine) != (1 if want else 0):
            bad.append('%s: fleet email count %d, wanted %d' % (case, len(mine), 1 if want else 0))
        elif want:
            m = mine[0]
            if m['to'] != [H.LIVE_TO if want == 'live' else H.TEST_TO]: bad.append('%s: fleet email went to %s' % (case, m['to']))
            if m['subject'].startswith('TEST') != (want == 'test'): bad.append('%s: wrong subject %r' % (case, m['subject']))
            link = '%s/#/orders/%s' % (H.LINK[tenant], i)
            if link not in m['text'] and link not in m['html']: bad.append('%s: the link %s is not in the email' % (case, link))
            times = (m['html'] or m['text']).count('/orders/' + i)   # as Grafana sent it, not a converted copy
            if times != 1: bad.append('%s: the order is listed %d times' % (case, times))
            if 'DSP_ORDER' in m['text'] + m['html']: bad.append('%s: the log line is in the email' % case)
    other = [m['subject'] for m in got if SUBJECT not in m['subject']]
    if other: bad.append('unexpected email of another kind: %s' % other[:3])
    if mode == 'normal' and len(got) != 2: bad.append('wanted one live list and one test list, got %d emails' % len(got))
    if mode != 'normal' and got: bad.append('unexpected email: %d sent, wanted none' % len(got))
    if v == 'shipped' and got:
        first = next((m for m in got if IDS['live-7713'] in m['text']), got[0])
        table.append('  --- the live email ---\n  Subject: %s\n  %s' % (first['subject'], first['text'].replace('\n', '\n  ')))
    return bad, table

def fleet_posts(base, v):
    """Order numbers the chat receiver was posted on behalf of the live contact point (change-way only)."""
    out, posts = set(), os.path.join(base, v, 'www', 'posts')
    for f in os.listdir(posts):
        try:
            post = json.loads(open(os.path.join(posts, f), errors='replace').read(), strict=False)
        except ValueError:
            continue
        if post.get('receiver') == 'fleet-courier-live':
            out |= {a['labels'].get('order_id') for a in post.get('alerts', []) if a.get('status') == 'firing'}
    return out

def has(m, name): return LATER_IDS[name] in m['text'] + m['html']

def later(net, loki, base, batch, started, up, since):
    """new-order and change-way: one order waits, then a second one starts. started[v] = (work, files, volume); since[v]:
    when that Grafana applied the routing from the files. Returns (results, {variant: [(applied, pushed), ...]})."""
    res = {v: ([] if up[v] else ['grafana did not start: ' + logs(v)], []) for v in batch}
    live = lambda v: [m for m in H.mails(v, net) if H.LIVE_TO in m['to']]
    sent = H.push(loki, ['first'], cases=LATER, ids=LATER_IDS)
    pushes = {v: [(since[v], sent)] for v in since}
    applied = []   # by the restarted Grafana: one entry, None where its log does not show it
    print('batch', batch, ': one order pushed, waiting 180 s')
    time.sleep(180)
    for v in batch:
        if not res[v][0] and [has(m, 'first') for m in live(v)] != [True]:
            res[v][0].append('the first order did not make exactly one email')
    if 'change-way' in batch and not res['change-way'][0]:
        v = 'change-way'
        work, files, volume = started[v]
        H.write(os.path.join(H.KEPT[0], v + '-before-restart.log'), H.logs(grafana(v)))
        H.d('rm', '-f', grafana(v))
        hook = ("      - uid: fleet-courier-live\n        type: webhook\n        disableResolveMessage: true\n"
                "        settings:\n          url: http://chat-%s:8080/cgi-bin/alert\n          httpMethod: POST\n\n" % v)
        head = files[COURIER][:files[COURIER].index('      - uid: fleet-courier-live\n')]
        tail = files[COURIER][files[COURIER].index('  - orgId: 1\n    name: fleet-courier-test\n'):]
        H.write(os.path.join(work, 'provisioning', 'alerting', os.path.basename(COURIER)), head + hook + tail)
        H.start_grafana(v, work, net, 'full', files['docker-compose.yml'], volume)
        if not H.wait_up(v, net): res[v][0].append('grafana did not start with the changed contact point: ' + logs(v))
        # On the same data Grafana starts with the stored routing; the changed contact point is in use after the next sync.
        else: applied.append(H.wait_routing(grafana(v)))
    # The first order's line again, as G1.Dsp repeats it, so a slow restart cannot let it leave the 12 minute window.
    sent = H.push(loki, ['first', 'second'], cases=LATER, ids=LATER_IDS)
    for at in applied: pushes.setdefault('change-way', []).append((at, sent))
    print('batch', batch, ': a second order pushed, waiting 420 s')
    time.sleep(420)
    for v in batch:
        if res[v][0]: continue
        with_second = [m for m in live(v) if has(m, 'second')]
        if v == 'new-order':
            if not with_second: res[v][0].append('the second order was not mailed within the next step')
            elif not all(has(m, 'first') for m in with_second): res[v][0].append('the second email does not also list the first order')
        else:
            if LATER_IDS['second'] not in fleet_posts(base, v): res[v][0].append('the second order did not arrive the new way')
            if with_second: res[v][0].append('the second order was still emailed')
    for v in since:
        res[v][0].extend(H.stranger_faults(H.mails(v, net), since[v]))
    return res, pushes

def go_back(v, base, net):
    """README "Way back" on the same data. Returns (failures, [])."""
    volume = '%s-data-%s' % (H.TAG, v)
    H.d('volume', 'create', '--label', H.TAG, volume)
    work, files = H.start_variant(v, base, net, None, volume)
    if not H.wait_up(v, net): return ['grafana did not start with the new files: ' + logs(v)], []
    time.sleep(20)
    rules, points, _ = loaded(v, net)
    if TITLE not in rules or len(points) != 2: return ['nothing to take back: the new files were not loaded'], []
    H.keep(net)
    H.d('rm', '-f', grafana(v))
    added = H.run(['git', '-C', H.REPO, 'log', '--diff-filter=A', '--format=%H', '--', COURIER]).split()[-1]
    alerting = work + '/provisioning/alerting'
    shutil.rmtree(alerting); os.makedirs(alerting); os.chmod(alerting, 0o755)
    for path in H.run(['git', '-C', H.REPO, 'ls-tree', '--name-only', added + '^', H.RULES]).split():
        H.write(os.path.join(alerting, os.path.basename(path)), H.run(['git', '-C', H.REPO, 'show', added + '^:' + path]) + '\n')
    H.write(os.path.join(alerting, os.path.basename(WAYBACK)), files[WAYBACK])
    H.start_grafana(v, work, net, 'full', files['docker-compose.yml'], volume)
    if not H.wait_up(v, net): return ['grafana did not start on the way back: ' + logs(v)], []
    time.sleep(20)
    if not H.running(grafana(v)): return ['grafana did not start on the way back (it stopped again)'], []
    rules, points, _ = loaded(v, net)
    bad = []
    if TITLE in rules: bad.append('the courier rule is still there')
    if points: bad.append('courier contact points still there: %s' % points)
    if H.HELD_TITLE not in rules: bad.append('the held-order rule went with it')
    if len([r for r in rules if r.startswith('Local Critical')]) != 6: bad.append('our alerts: not 6 Critical rules after the way back')
    return bad, []

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--only'); ap.add_argument('--batch', type=int, default=5); ap.add_argument('--keep', action='store_true')
    ap.add_argument('--save')
    a = ap.parse_args()
    names = a.only.split(',') if a.only else list(VARIANTS)
    if any(n not in VARIANTS for n in names): raise SystemExit('unknown variant; known: ' + ', '.join(VARIANTS))
    if subprocess.run(['docker', 'info'], capture_output=True).returncode: H.DOCKER[:0] = ['sudo', '-n']
    H.d('info', '--format', '{{.ServerVersion}}')
    base = tempfile.mkdtemp(prefix=H.TAG + '-'); os.chmod(base, 0o755)
    H.KEPT[0] = a.save or tempfile.mkdtemp(prefix=H.TAG + '-kept-')
    os.makedirs(H.KEPT[0], exist_ok=True)
    net, results = H.TAG + '-net', {}
    shown, unshown = {}, set()   # per variant that pushed: what shows the routing was in use; those where nothing does
    print('repo', H.REPO, '| work', base, '| logs, mails and chat messages are kept in', H.KEPT[0])
    try:
        for v in [v for v in names if VARIANTS[v][2] == 'back']:
            H.clean(net)
            H.d('network', 'create', '--internal', net)
            results[v] = go_back(v, os.path.join(base, v + '-back'), net)
        normal = [v for v in names if VARIANTS[v][2] in ('normal', 'nomail', 'broken')]
        pair = [v for v in names if VARIANTS[v][2] in ('second', 'swap')]
        batches = [normal[i:i + a.batch] for i in range(0, len(normal), a.batch)] + ([pair] if pair else [])
        for n, batch in enumerate(batches):
            H.clean(net)
            H.d('network', 'create', '--internal', net)
            loki = H.start_loki(base, net)
            work, started = os.path.join(base, str(n)), {}
            for v in batch:
                volume = None
                if batch is batches[-1] and pair:
                    volume = '%s-data-%s' % (H.TAG, v)
                    H.d('volume', 'create', '--label', H.TAG, volume)
                started[v] = H.start_variant(v, work, net, None, volume) + (volume,)
            up = {v: H.wait_up(v, net) for v in batch}
            for v in batch:
                if up[v]:
                    said = subprocess.run(H.DOCKER + ['exec', grafana(v), 'grafana', 'server', '-v'], capture_output=True, text=True)
                    print(v, 'grafana', said.stdout.strip() or said.stderr.strip()[-200:])
            since = {v: wait_routed(v, net) for v in batch if up[v] and H.running(grafana(v))}
            since = {v: at for v, at in since.items() if H.running(grafana(v))}   # one that has stopped did not start
            if VARIANTS[batch[0]][2] in ('second', 'swap'):
                res, pushes = later(net, loki, work, batch, started, up, since)
                results.update(res)
            else:
                sent = H.push(loki, list(CASES), cases=CASES, ids=IDS)
                print('batch', batch, ': lines pushed, waiting 200 s')
                time.sleep(200)
                for v in batch:
                    results[v] = judge(v, work, net, up[v] and H.running(grafana(v)), since.get(v))
                pushes = {v: [(since[v], sent)] for v in since}
            for v in pushes:
                for applied, sent in pushes[v]:
                    line, why = H.routing_shown(applied, sent)
                    print(v + ':', line)
                    shown.setdefault(v, []).append(line)
                    if why:
                        unshown.add(v)
                        results[v][0][:0] = why
    finally:
        H.clean(net)
        if not a.keep: shutil.rmtree(base, ignore_errors=True)
    wrong = 0
    for v in VARIANTS:
        if v not in results:
            print('\nNOT RUN  ' + v); continue
        bad, table = results[v]
        must = VARIANTS[v][3]
        if v in unshown:   # red whatever else it shows: a switch-off red for its own words too
            ok, word = False, 'RED: the routing from the files was not shown in use at the push'
        elif must is None:
            ok, word = not bad, 'GREEN' if not bad else 'RED (wanted green)'
        else:
            ok = any(must in b for b in bad) and not any(MUST_NOT.get(v, '\0') in b for b in bad)
            word = 'RED, as it must be' if ok else 'NOT RED AS WANTED for "%s" (the switch-off proves nothing)' % must
        wrong += not ok
        print('\n%s  %s: %s' % ('ok  ' if ok else 'FAIL', v, word))
        for line in shown.get(v, []): print('   ' + line)
        if v == 'shipped': print('\n'.join(table))
        for b in bad[:12]: print('   -', b)
    print('\nlogs, mails and chat messages of every variant:', H.KEPT[0])
    ran = len(results)
    print('\n%d of %d variants run, %d wrong' % (ran, len(VARIANTS), wrong))
    sys.exit(1 if wrong or ran < len(VARIANTS) else 0)

if __name__ == '__main__':
    main()
