#!/usr/bin/env python3
"""Proof of the "keeps answering 503" rule (after launch, T-1222) without paging anyone. Needs Docker with the compose
plugin. WRITTEN 27 Dec 2026, NEVER RUN.

Throwaway containers only, on a Docker network with NO ROUTE OUT; made-up lines only.

  query  the rule's own query, read from the YAML file, asked of a throwaway Loki: who rings, who is quiet (a 0), who
         is not there at all. Then one protection at a time is cut out of the query, and the named cases must come out
         WRONG (that is the red).
  loads  Grafana starts with the shipped folder and reads the rule back: paused, keepFiringFor 17m, Error, our team.
  fires  the rule unpaused: a steady fault reaches the stand-in for our alert chat with the service's name, a lone
         caller does not; then Loki is stopped and the chat hears DatasourceError.

Not covered: the "resolved" timing (keepFiringFor is only read back), and whether a real service writes the line.

On a host whose Docker is rootless (build1), start it inside Docker's network namespace (it reaches containers by their
addresses), as the other proofs here. Docker and Grafana helpers are those of held-order-email-proof.py.

usage: service-503-proof.py [--only query,loads,fires] [--keep] [--save DIR]
Exit 0 only when every part ran and behaved as wanted. A part that was not run is listed as NOT RUN.
Stopped by TERM (a plain `timeout`) or Ctrl-C it removes its containers and its network (unless --keep), lists what did
not run and exits 143 or 130. Nothing can do that after a KILL: then remove what has the label t1222-503.
"""
import argparse, importlib.util, json, os, re, shutil, signal, subprocess, sys, tempfile, time, urllib.error, urllib.parse


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, os.path.join(os.path.dirname(os.path.abspath(__file__)), file))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


H = load('held', 'held-order-email-proof.py')
TAG = H.TAG = 't1222-503'
RULE = 'grafana/provisioning/alerting/local-service-503-alerts.yaml'
UID = 'local-service-503'
TITLE = 'Local service keeps answering 503'

# ---------------------------------------------------------------- the made-up lines
REQUEST = '(12) HTTP GET /api/proof/{id} -> %d failed: (no exception)'
READY = '(7) HTTP GET /health/ready -> 503 failed: (no exception)'
REFUSED = '(12) Signing store fault during Read (Timeout); refusing the request with 503'
COOP_REFUSED = ('(12) DSPCOOP_SIGNING_STORE_UNAVAILABLE (7951): Signing store fault during Read (Timeout); '
                'refusing the request with 503')
# The merchant co-op. Its real lines from G1.Coop.Common carry no "(<thread>)" at the start; push() needs one, and the
# query does not look at it. OUTSIDE and MISCONFIG have no request line beside them; INSIDE has one.
OUTSIDE = ('(12) Membership store fault during PartyNetworkDiscoveryLookup (Timeout, TimeoutException); '
           'refusing the request with 503')
MISCONFIG = ('(12) Server misconfiguration: Party("[redacted]") cannot verify the caller because the co-op has no valid '
             'signed NOC key record (SIGNED_RECORD_SUPERSEDED: [redacted]); answering 503')
INSIDE = '(12) Membership store fault during SubscribedMerchantInit (Timeout, TimeoutException); refusing the request with 503'


def every(per_stretch, stretches, from_seconds=0):
    """Ages in seconds: per_stretch lines in each of `stretches` 2-minute stretches, well inside each."""
    return [from_seconds + 120 * k + 20 + int(80 * i / max(1, per_stretch - 1))
            for k in range(stretches) for i in range(per_stretch)]


def edges(stretches):
    """Ages in seconds: 3 lines in each of `stretches` stretches, as close together as they can be: the newest stretch has
    them at its start, the oldest at its end. 6 stretches = 8 min 28 s from first to last line, 7 = 10 min 28 s."""
    last = 120 * (stretches - 1)
    return [106, 110, 114] + [120 + age for age in every(3, stretches - 2)] + [last + 6, last + 10, last + 14]


# One call of our own .NET client: 4 lines within 3 seconds, once in each stretch.
RETRIES = [120 * k + 60 + i for k in range(7) for i in range(4)]


# name (used as the made-up tenant): (service, environment, [(line, ages)], what the query must give)
CASES = {
    'steady':          ('merchant', 'prod', [(REQUEST % 503, every(3, 7))], 'rings'),
    'one-retrying':    ('merchant', 'prod', [(REQUEST % 503, RETRIES)], 'rings'),
    'over-ten':        ('merchant', 'prod', [(REQUEST % 503, edges(7))], 'rings'),
    'not-ready':       ('search', 'prod', [(READY, every(4, 8))], 'rings'),
    'no-environment':  ('dsp', None, [(REQUEST % 503, every(3, 7))], 'rings'),
    'coop-error-line': ('dsp-coop', 'prod', [(COOP_REFUSED, every(3, 7))], 'rings'),
    'mcoop-store':     ('merchant-coop', 'prod', [(OUTSIDE, every(3, 7))], 'rings'),
    'mcoop-misconfig': ('merchant-coop', 'prod', [(MISCONFIG, every(3, 7))], 'rings'),
    'mcoop-2log':      ('merchant-coop', 'prod', [(REQUEST % 503, every(2, 8)), (INSIDE, every(2, 8))], 'zero'),
    'one-caller':      ('merchant', 'prod', [(REQUEST % 503, every(2, 8))], 'zero'),
    'one-caller-2log': ('merchant', 'prod', [(REQUEST % 503, every(2, 8)), (REFUSED, every(2, 8))], 'zero'),
    'restart':         ('global-noc', 'prod', [(REQUEST % 503, [5 + 5 * i for i in range(30)])], 'zero'),
    'one-quiet-gap':   ('merchant', 'prod', [(REQUEST % 503, every(3, 2) + every(3, 4, 360))], 'zero'),
    'eight-minutes':   ('merchant', 'prod', [(REQUEST % 503, every(3, 4))], 'zero'),
    'eight-at-edges':  ('merchant', 'prod', [(REQUEST % 503, edges(6))], 'zero'),
    'stopped':         ('merchant', 'prod', [(REQUEST % 503, every(3, 7, 960))], 'zero'),
    'long-gone':       ('merchant', 'prod', [(REQUEST % 503, every(3, 7, 2100))], 'absent'),
    'dev-box':         ('merchant', 'dev', [(REQUEST % 503, every(5, 7))], 'absent'),
    'error-line-only': ('merchant', 'prod', [(REFUSED, every(5, 7))], 'absent'),
    'a-500':           ('merchant', 'prod', [(REQUEST % 500, every(5, 7))], 'absent'),
}


# ---------------------------------------------------------------- the query and its switch-offs
def rule_query(text):
    lines = text.split('expr: |-\n', 1)[1].split('\n')
    indent = len(lines[0]) - len(lines[0].lstrip())
    out = []
    for line in lines:
        if line.strip() and len(line) - len(line.lstrip()) < indent:
            break
        out.append(line)
    return '\n'.join(out).strip()


def cut(text, old, new=''):
    if old not in text:
        raise SystemExit('NOT RUN: switch-off no longer matches: ' + old)
    return text.replace(old, new)


def drop_lines(query, start, count):
    lines = query.split('\n')
    kept = [l for l in lines if not l.strip().startswith(start)]
    if len(lines) - len(kept) != count:
        raise SystemExit('NOT RUN: switch-off no longer matches: %d lines starting %r' % (count, start))
    return '\n'.join(kept)


# name: (one change to the query, the cases that must then come out wrong, and how)
SWITCH_OFFS = {
    'off-not-dev':           (lambda q: cut(q, '| deployment_environment_name!="dev" '), {'dev-box': 'rings'}),
    'off-threshold':         (lambda q: cut(q, '>= 3', '>= 1'), {'one-caller': 'rings'}),
    'off-low-threshold':     (lambda q: cut(q, '>= 3', '>= 5'), {'one-retrying': 'zero'}),
    'off-all-stretches':     (lambda q: drop_lines(q, 'and (', 6),
                              {'restart': 'rings', 'eight-minutes': 'rings', 'one-quiet-gap': 'rings'}),
    'off-seventh-stretch':   (lambda q: '\n'.join(l for l in cut(q, ' offset 12m', ' CUT').split('\n') if ' CUT' not in l),
                              {'eight-at-edges': 'rings'}),
    'off-request-line-only': (lambda q: cut(q, '| answer!="" or service_name="dsp-coop" or (service_name="merchant-coop" '
                                               'and outside!="") '),
                              {'one-caller-2log': 'rings', 'error-line-only': 'rings'}),
    'off-mcoop-errors':      (lambda q: cut(q, ' or (service_name="merchant-coop" and outside!="")'),
                              {'mcoop-store': 'absent', 'mcoop-misconfig': 'absent'}),
    'off-mcoop-stage':       (lambda q: cut(q, 'during PartyNetworkDiscoveryLookup ', 'during '), {'mcoop-2log': 'rings'}),
    'off-coop-exception':    (lambda q: cut(q, ' or service_name="dsp-coop"'), {'coop-error-line': 'absent'}),
    'off-zero-tail':         (lambda q: drop_lines(q, 'or (', 1), {'stopped': 'absent', 'one-caller': 'absent'}),
}


# ---------------------------------------------------------------- Loki
def push(loki, rows, now):
    """rows: (service, environment or None, tenant, line, seconds before `now`; negative = later than now).

    The tenant is not a stream label, so two cases can share a stream, a time stamp and a text, and Loki keeps only one
    of two identical lines. Each tenant therefore writes its own thread number at the start of its lines."""
    attr = lambda k, val: {'key': k, 'value': {'stringValue': val}}
    threads = {tenant: 100 + n for n, tenant in enumerate(sorted({row[2] for row in rows}))}
    grouped = {}
    for service, env, tenant, line, age in rows:
        line = '(%d)%s' % (threads[tenant], line[line.index(')') + 1:])
        grouped.setdefault((service, env, tenant), []).append((age, line))
    resources = []
    for (service, env, tenant), lines in grouped.items():
        res = [attr('service.name', service), attr('service.namespace', 'external'), attr('service.tenant.name', tenant)]
        if env:
            res.append(attr('deployment.environment.name', env))
        records = [{'timeUnixNano': str(now - age * 10**9), 'observedTimeUnixNano': str(now - age * 10**9),
                    'severityNumber': 13, 'severityText': 'Warning', 'body': {'stringValue': line}}
                   for age, line in sorted(lines, reverse=True)]
        resources.append({'resource': {'attributes': res}, 'scopeLogs': [{'scope': {'name': 'proof'}, 'logRecords': records}]})
    H.http('http://%s:3100/otlp/v1/logs' % loki, json.dumps({'resourceLogs': resources}).encode(),
           {'Content-Type': 'application/json'})


def ask(loki, query, at):
    url = 'http://%s:3100/loki/api/v1/query?%s' % (loki, urllib.parse.urlencode({'query': query, 'time': str(at)}))
    try:
        body = H.http(url, timeout=60)[1]
    except urllib.error.HTTPError as e:
        raise SystemExit('RED: Loki refuses the query: %s %s' % (e.code, e.read().decode(errors='replace')[:600]))
    return {s['metric'].get('service_tenant_name', ''): float(s['value'][1]) for s in json.loads(body)['data']['result']}


def outcome(got, name):
    if name not in got:
        return 'absent'
    return 'rings' if got[name] > 0 else 'zero'


def part_query(base, net, save):
    query = rule_query(open(os.path.join(H.REPO, RULE)).read())
    loki = H.start_loki(base, net)
    now = time.time_ns()
    push(loki, [(service, env, name, line, age) for name, (service, env, lines, _) in CASES.items()
                for line, ages in lines for age in ages], now)
    time.sleep(5)
    got = ask(loki, query, now)
    bad = ['unexpected series: %r' % k for k in got if k not in CASES]
    for name, (_, _, _, want) in CASES.items():
        is_ = outcome(got, name)
        print('  %-16s want %-6s got %-6s %s' % (name, want, is_, '' if is_ == want else 'WRONG'))
        if is_ != want:
            bad.append('%s: want %s, got %s' % (name, want, is_))
    for off, (change, wrong) in SWITCH_OFFS.items():
        got = ask(loki, change(query), now)
        for name, as_ in wrong.items():
            is_ = outcome(got, name)
            red = is_ == as_ and as_ != CASES[name][3]
            print('  %-22s %-16s gives %-6s %s' % (off, name, is_, 'red, as wanted' if red else 'NOT RED'))
            if not red:
                bad.append('%s: %s should have come out %s, got %s' % (off, name, as_, is_))
    return bad


# ---------------------------------------------------------------- Grafana
def grafana(v, base, net, save, unpause):
    work = os.path.join(base, v)
    prov = work + '/provisioning'
    shutil.copytree(os.path.join(H.REPO, 'grafana/provisioning'), prov, ignore=shutil.ignore_patterns('secrets'))
    if unpause:
        path = os.path.join(prov, os.path.relpath(RULE, 'grafana/provisioning'))
        H.write(path, cut(open(path).read(), 'isPaused: true', 'isPaused: false'))
    H.write(prov + '/secrets/local-live-alerts-webhook-url', 'http://chat-%s:8080/cgi-bin/alert' % v)
    www = work + '/www'
    H.write(www + '/chat.py', H.CHAT_FAKE)
    for root, _, names in os.walk(work):   # Grafana runs as user 472: readable whatever the runner's umask
        os.chmod(root, 0o755)
        for f in names:
            os.chmod(os.path.join(root, f), 0o644)
    os.makedirs(www + '/posts')
    os.chmod(www + '/posts', 0o777)
    H.d('run', '-d', '--name', '%s-%s-chat' % (TAG, v), '--network', net, '--label', TAG, '--network-alias', 'chat-' + v,
        '--memory', '128m', '-v', www + ':/www', H.PY_IMAGE, 'python', '-u', '/www/chat.py')
    H.start_grafana(v, work, net, 'none', open(os.path.join(H.REPO, 'docker-compose.yml')).read(), None)
    name = '%s-%s-grafana' % (TAG, v)
    if not H.wait_up(v, net):
        H.write(os.path.join(save, v + '-grafana.log'), H.logs(name))
        raise SystemExit('RED: Grafana did not come up with the shipped folder; log in ' + save)
    return name


def seconds(value):
    """A duration as Grafana returns it: "15m", "15m0s", or a number of nanoseconds. None for anything else."""
    if isinstance(value, (int, float)):
        return value / 1e9
    parts = re.findall(r'(\d+)(ms|[smhd])', value or '')
    if not parts or ''.join(n + u for n, u in parts) != value:
        return None
    return sum(int(n) * {'ms': 0.001, 's': 1, 'm': 60, 'h': 3600, 'd': 86400}[u] for n, u in parts)


def part_loads(base, net, save):
    name = grafana('loads', base, net, save, unpause=False)
    url = 'http://%s:3000/api/v1/provisioning/alert-rules/%s' % (H.ip(name, net), UID)
    rule = json.loads(H.http(url, headers=H.API, timeout=20)[1])
    H.write(os.path.join(save, 'loads-rule.json'), json.dumps(rule, indent=2))
    H.write(os.path.join(save, 'loads-grafana.log'), H.logs(name))
    want = {'title': TITLE, 'isPaused': True, 'noDataState': 'OK', 'execErrState': 'Error'}
    bad = ['%s: want %r, got %r' % (k, v, rule.get(k)) for k, v in want.items() if rule.get(k) != v]
    for key, secs in (('for', 0), ('keep_firing_for', 1020)):
        if seconds(rule.get(key)) != secs:
            bad.append('%s: want %d seconds, got %r' % (key, secs, rule.get(key)))
    if rule.get('labels', {}).get('team') != 'local-platform':
        bad.append('team label: %r' % rule.get('labels'))
    return bad


def wait_alert(base, v, match, seconds):
    end = time.time() + seconds
    while time.time() < end:
        found = [a for a in H.chat_alerts(base, v) if match(a.get('labels', {}))]
        if found:
            return found
        time.sleep(10)
    return []


def part_fires(base, net, save):
    loki = H.start_loki(base, net)
    name = grafana('fires', base, net, save, unpause=True)
    bad = []
    if not H.wait_routing(name):
        H.write(os.path.join(save, 'fires-grafana.log'), H.logs(name))
        return ["Grafana's log does not show the routing from the files in use: nothing was pushed"]
    # From 15 minutes ago to 8 minutes ahead (Loki takes lines up to 10 minutes ahead), so the fault stays steady
    # while Grafana evaluates: one line every 30 s (4 a stretch), and a lone caller every 60 s (2 a stretch).
    rows = [('merchant', 'prod', 'proofrest', REQUEST % 503, age) for age in range(-480, 900, 30)]
    rows += [('merchant', 'prod', 'lonecaller', REQUEST % 503, age) for age in range(-480, 900, 60)]
    push(loki, rows, time.time_ns())
    mine = lambda l: l.get('alertname') == TITLE
    found = wait_alert(base, 'fires', mine, 360)
    if not found:
        bad.append('the steady fault never reached the alert chat')
    tenants = {a['labels'].get('service_tenant_name') for a in found}
    if found and tenants != {'proofrest'}:
        bad.append('rang for %s, want proofrest only' % sorted(str(t) for t in tenants))
    for a in found:
        summary = a.get('annotations', {}).get('summary', '')
        print('  summary:', summary)
        if not summary.startswith('merchant / proofrest (prod) has kept answering 503'):
            bad.append('summary reads: %r' % summary)
    H.d('stop', TAG + '-loki')
    # Other rules fail at the same moment and share the chat's DatasourceError group, which adds late ones only after
    # its 5 minute step.
    if not wait_alert(base, 'fires', lambda l: l.get('alertname') == 'DatasourceError' and l.get('rulename') == TITLE, 600):
        bad.append('Loki stopped and the chat never heard DatasourceError for this rule')
    H.write(os.path.join(save, 'fires-grafana.log'), H.logs(name))
    H.write(os.path.join(save, 'fires-alerts.json'), json.dumps(H.chat_alerts(base, 'fires'), indent=2))
    return bad


PARTS = {'query': part_query, 'loads': part_loads, 'fires': part_fires}
STOPS = (signal.SIGTERM, signal.SIGINT)


class Stopped(BaseException):
    """TERM or Ctrl-C. Not an Exception: the helpers' "except Exception: try again" must not swallow it."""


def ignore_stops():
    """From here on nothing cuts the clean-up short: `timeout` signals twice, and the docker commands inherit this."""
    for s in STOPS:
        signal.signal(s, signal.SIG_IGN)


def stop(sig, frame):
    ignore_stops()
    raise Stopped(sig)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--only')
    ap.add_argument('--keep', action='store_true')
    ap.add_argument('--save')
    a = ap.parse_args()
    parts = a.only.split(',') if a.only else list(PARTS)
    if any(p not in PARTS for p in parts):
        raise SystemExit('unknown part; known: ' + ', '.join(PARTS))
    if subprocess.run(['docker', 'info'], capture_output=True).returncode:
        H.DOCKER[:0] = ['sudo', '-n']
    base = tempfile.mkdtemp(prefix=TAG + '-')
    os.chmod(base, 0o755)
    save = a.save or tempfile.mkdtemp(prefix=TAG + '-kept-')
    os.makedirs(save, exist_ok=True)
    net, results, stopped = TAG + '-net', {}, 0
    print('repo', H.REPO, '| work', base, '| kept in', save)
    for s in STOPS:
        signal.signal(s, stop)
    try:
        for part in parts:
            H.clean(net)
            H.d('network', 'create', '--internal', net)
            print(part)
            results[part] = PARTS[part](base, net, save)
    except Stopped as e:
        stopped = int(e.args[0])
        print('STOPPED by', signal.Signals(stopped).name, '(containers kept: --keep)' if a.keep else '(cleaning up)', flush=True)
    finally:
        ignore_stops()
        if not a.keep:
            H.clean(net)
            shutil.rmtree(base, ignore_errors=True)
    wrong = 0
    for part in PARTS:
        if part not in results:
            print('NOT RUN', part)
        elif results[part]:
            wrong += 1
            print('WRONG  ', part)
            for b in results[part]:
                print('   -', b)
        else:
            print('OK     ', part)
    if stopped:
        sys.exit(128 + stopped)
    sys.exit(1 if wrong or len(results) < len(PARTS) else 0)


if __name__ == '__main__':
    main()
