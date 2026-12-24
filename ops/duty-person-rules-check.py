#!/usr/bin/env python3
"""Can every rule that rings the duty person still run? (T-1224). READ ONLY: it asks Loki and Prometheus each rule's own
query from inside the Grafana container and reads Grafana's log. It calls no Grafana API, so it creates no user.

  sudo python3 ops/duty-person-rules-check.py            # each morning; exit 0 green, 1 red

Why not the rule's health in Grafana: a person rule keeps its last state when its query fails (so that an error never rings),
and Grafana then still shows it as healthy. So the queries are run here.

Red: a query that is refused or does not finish; a Prometheus rule that sees nothing at all; an evaluation error for a person
rule in Grafana's log; the rules file changed after Grafana started (not loaded); fewer than nine person rules.
"""
import argparse, datetime, json, os, re, subprocess, sys

G = os.environ.get('GRAFANA_CONTAINER', 'grafana')
RULES = os.environ.get('RULES_PATH', '/etc/grafana/provisioning/alerting/local-person-alerts.yaml')
URLS = {'prometheus': 'http://prometheus:9090/api/v1/query', 'P8E80F9AEF21F6940': 'http://loki:3100/loki/api/v1/query'}
EMPTY_IS_FINE = ('local-person-blind',)   # the one Prometheus query that answers nothing while all is well
NINE = 9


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
    try:
        answer = json.loads(got.stdout)
        if answer.get('status') == 'success':
            return None, len(answer['data']['result'])
    except (ValueError, KeyError, TypeError):
        pass
    return 'its query is refused or does not finish: ' + (got.stdout or got.stderr).strip()[:200], 0


def not_loaded():
    """A message when the file is newer than the running Grafana, or nothing can be told."""
    started = docker('inspect', G, '--format', '{{.State.StartedAt}}|{{.State.Running}}').stdout.strip()
    changed = docker('exec', G, 'stat', '-c', '%Y', RULES).stdout.strip()
    try:
        at, running = started.split('|')
        since = datetime.datetime.strptime(at[:19], '%Y-%m-%dT%H:%M:%S').replace(tzinfo=datetime.timezone.utc).timestamp()
        if running != 'true':
            return 'Grafana is not running'
        if int(changed) > since + 1:
            return 'the rules file changed after Grafana started, so it is not loaded'
    except ValueError:
        return 'cannot tell whether Grafana loaded the rules file'
    return None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--log-hours', type=int, default=24, help='how far back to read Grafana\'s log; 0 reads none')
    a = ap.parse_args()
    got = docker('exec', G, 'cat', RULES)
    found = rules(got.stdout if got.returncode == 0 else '')
    red = []
    if len(found) < NINE:
        red.append('%d person rules found, %d wanted (%s)' % (len(found), NINE, (got.stderr.strip() or RULES)[:200]))
    if found:
        stale = not_loaded()
        if stale:
            red.append(stale)
    errors = {}
    if a.log_hours:
        log = docker('logs', '--since', '%dh' % a.log_hours, G)
        if log.returncode:
            red.append('Grafana\'s log cannot be read')
        for line in (log.stdout + log.stderr).splitlines():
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
    print('%d person rules checked' % len(found))
    for line in red:
        print('RED: ' + line)
    if not red:
        print('PASS')
    sys.exit(1 if red else 0)


if __name__ == '__main__':
    main()
