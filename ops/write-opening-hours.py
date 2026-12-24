#!/usr/bin/env python3
"""Writes the opening-hours files for the duty person's alerts (T-1224): the times Eat Me is CLOSED, as a Grafana
mute timing in Europe/Malta, so summer time is handled. Give the OPEN hours; a close at or before the open runs past midnight.

  python3 ops/write-opening-hours.py --open 'mon-sun 11:00-23:00'
  python3 ops/write-opening-hours.py --open 'mon-thu 11:00-22:00' --open 'fri,sat 11:00-02:00' --open 'sun 12:00-22:00'

A day named in no --open is closed all day. It prints the week as it will be applied: READ IT BACK. Then
DUTY_PERSON_HOURS in .env (once) and recreate Grafana. The file is written in place (the container holds it)."""
import argparse, os, re, sys

DAYS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun']
NAMES = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday']
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT = os.path.join(ROOT, 'grafana', 'duty-person', 'opening-hours.server.yaml')
WATCHER = os.path.join(ROOT, 'watch-observability', 'opening-hours')   # for the watcher's server (install.sh takes it)


def minutes(text):
    m = re.fullmatch(r'([01]\d|2[0-3]):([0-5]\d)|24:00', text)
    if not m:
        sys.exit('STOP: not a time (HH:MM): ' + text)
    h, mi = text.split(':')
    return int(h) * 60 + int(mi)


def days(text):
    out = []
    for part in text.split(','):
        ends = part.split('-')
        if len(ends) > 2 or any(e not in DAYS for e in ends):
            sys.exit('STOP: not a day or a range of days (mon .. sun): ' + part)
        a, b = DAYS.index(ends[0]), DAYS.index(ends[-1])
        out += [(a + n) % 7 for n in range((b - a) % 7 + 1)]
    return out


def week(rules):
    """{day: set of open minutes}"""
    opened = {d: set() for d in range(7)}
    for rule in rules:
        parts = rule.split()
        if len(parts) != 2 or '-' not in parts[1]:
            sys.exit('STOP: an --open is "DAYS HH:MM-HH:MM", got: ' + rule)
        start, end = (minutes(x) for x in parts[1].split('-', 1))
        if start == end or start == 1440:
            sys.exit('STOP: opens and closes at the same time: ' + rule)
        for d in days(parts[0]):
            if end > start:
                opened[d].update(range(start, end))
            else:
                opened[d].update(range(start, 1440))
                opened[(d + 1) % 7].update(range(0, end))
    return opened


def ranges(mins):
    out = []
    for m in sorted(mins):
        if out and m == out[-1][1]:
            out[-1][1] = m + 1
        else:
            out.append([m, m + 1])
    return out


def clock(m):
    return '%02d:%02d' % divmod(m, 60)


def build(rules):
    opened = week(rules)
    if not any(opened.values()):
        sys.exit('STOP: never open')
    summary = '; '.join(rules) + ' (Europe/Malta)'
    lines = ['# hours: ' + summary, '# Written by ops/write-opening-hours.py. When Eat Me is CLOSED:', 'apiVersion: 1', 'muteTimes:',
             '  - orgId: 1', '    name: eat-me-closed', '    time_intervals:']
    closed_any = False
    for d in range(7):
        closed = ranges(set(range(1440)) - opened[d])
        if not closed:
            continue
        closed_any = True
        lines += ["      - weekdays: ['%s']" % NAMES[d], '        location: Europe/Malta', '        times:']
        for a, b in closed:
            lines += ["          - start_time: '%s'" % clock(a), "            end_time: '%s'" % clock(b)]
    if not closed_any:
        lines += ["      - years: ['1970']"]
    table = ['%-9s open %s' % (NAMES[d], ', '.join('%s-%s' % (clock(a), clock(b)) for a, b in ranges(opened[d])) or 'NOT AT ALL')
             for d in range(7)]
    watcher = ['# hours: ' + summary] + ['%s %d %d' % (DAYS[d], a, b) for d in range(7) for a, b in ranges(opened[d])]
    return '\n'.join(lines) + '\n', '\n'.join(watcher) + '\n', table


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--open', action='append', required=True, help='"DAYS HH:MM-HH:MM", may be given more than once')
    ap.add_argument('--out', default=DEFAULT)
    ap.add_argument('--watcher-out', default=WATCHER)
    a = ap.parse_args()
    text, watcher, table = build(a.open)
    for path, body in ((a.out, text), (a.watcher_out, watcher)):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, 'w') as f:   # in place: a rename would leave a container on the old file
            f.write(body)
        os.chmod(path, 0o644)
    print('\n'.join(table))
    print('written: %s (the alert server) and %s (copy it to the watcher\'s server, then install.sh)' % (a.out, a.watcher_out))


if __name__ == '__main__':
    main()
