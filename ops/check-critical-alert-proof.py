#!/usr/bin/env python3
"""Reads a throwaway receiver's posts directory (one file per webhook POST of a throwaway Grafana) and checks each synthetic row of
ops/synthetic-critical-lines.py: the block rule it landed in, its code (or CODE MISSING), the env route, firing and resolved.
usage: check-critical-alert-proof.py <posts dir> [--show] [--resolved]
  --show      print what each row did, without pass/fail (used for the OLD rules, to show the gap)
  --resolved  also require a 'resolved' post for every alert that fired (row B77, code 7708, clears only after 12
              minutes: wait at least 14 after the push)
"""
import json, re, subprocess, sys, os
log, show, need_resolved = sys.argv[1], '--show' in sys.argv, '--resolved' in sys.argv
prod_rows = {'P1'}   # rows pushed with deployment_environment_name=prod: they take the live route (no env label)
here = os.path.dirname(os.path.abspath(__file__))
expect = json.loads(subprocess.check_output([sys.executable, os.path.join(here, 'synthetic-critical-lines.py'), '--expect']))
alerts = {}
# The receiver writes every POST body to its own file. A body can hold raw newlines, so parse with strict=False.
text = '\n'.join(open(os.path.join(log, f), errors='replace').read() for f in sorted(os.listdir(log)))
starts = [m.start() for m in re.finditer(r'\{"receiver"', text)] + [len(text)]
for i in range(len(starts) - 1):
    try: post = json.JSONDecoder(strict=False).raw_decode(text, starts[i])[0]
    except ValueError: continue
    for a in post.get('alerts', []):
        if not a['labels'].get('alertname', '').startswith('Local Critical'): continue   # the copied live-probe rules also post here
        fp = a.get('fingerprint') or json.dumps(a['labels'], sort_keys=True)
        e = alerts.setdefault(fp, dict(labels=a['labels'], summary=a.get('annotations', {}).get('summary', ''), statuses=[]))
        e['statuses'].append(a['status'])
bad = 0
for row, exp in expect.items():
    mine = [a for a in alerts.values() if f't1220 {row}:' in a['labels'].get('event', '')]
    if show:
        got = [(a['labels'].get('block'), a['labels'].get('alert_code') or a['labels'].get('EventId_Id') or 'no code') for a in mine]
        print(f"{row:4} expect {exp!s:20} got {got if got else 'no alert'}   {(mine[0]['summary'][:95] if mine else '')}")
        continue
    if exp is None:
        ok, why = not mine, 'no alert' if not mine else f'unexpected alert in {mine[0]["labels"].get("block")}'
    elif len(mine) != 1:
        ok, why = False, f'{len(mine)} alerts (expected 1)'
    else:
        a, l = mine[0], mine[0]['labels']
        block, code = exp
        problems = []
        if l.get('block') != block: problems.append(f'block {l.get("block")} not {block}')
        if (l.get('alert_code') or None) != code: problems.append(f'code {l.get("alert_code")} not {code}')
        if (code is None) != ('CODE MISSING' in a['summary']): problems.append('CODE MISSING flag wrong')
        if code and code not in a['summary']: problems.append('code not in summary')
        if code and l.get('alert_name') and l['alert_name'] not in a['summary']: problems.append('alert_name not in summary')
        if code and not l.get('alert_name'): problems.append('no alert_name label')
        want_env = None if row in prod_rows else 'test'
        if l.get('env') != want_env: problems.append(f'env {l.get("env")} not {want_env}')
        if need_resolved and 'resolved' not in a['statuses']: problems.append('never resolved')
        ok, why = not problems, '; '.join(problems) or f'{block} {code or "CODE MISSING"}' + (' firing+resolved' if need_resolved else ' firing')
    bad += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {row:4} {why}   | {(mine[0]['summary'][:90] if mine else '')}")
if not show: print(f"\n{len(expect) - bad}/{len(expect)} rows pass" + ('' if not bad else f', {bad} FAIL')); sys.exit(1 if bad else 0)
