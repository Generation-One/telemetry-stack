#!/usr/bin/env python3
"""T-1220 back-test. Runs every rule's query of two rules files (before, after) against the REAL Loki, READ-ONLY, over 30 days
instead of 5 minutes, and prints per distinct real Fatal line which block rule takes it under each file. Pass condition: every
line in the same block under both, none in no rule, none in two rules. Run ON the observability box (it reaches Loki through
`sudo docker exec grafana curl http://loki:3100`; needs PyYAML).
usage: backtest-critical-alert-rules.py <old-rules.yaml> <new-rules.yaml>
"""
import json, re, subprocess, sys, urllib.parse, yaml
def run(yaml_path):
    rules = yaml.safe_load(open(yaml_path))['groups'][0]['rules']; res = {}
    for r in rules:
        expr = re.sub(r'\[\d+m\]', '[30d]', r['data'][0]['model']['expr'])   # every window, not only 5m
        out = subprocess.run(['sudo','-n','docker','exec','grafana','curl','-s','-G','http://loki:3100/loki/api/v1/query','--data-urlencode','query='+expr], capture_output=True, text=True).stdout
        d = json.loads(out)
        if d.get('status') != 'success': print('ERR', r['uid'], str(d)[:300]); sys.exit(1)
        for s in d['data']['result']:
            m = s['metric']; key = (m.get('service_name'), m.get('scope_name','').split('.')[-1], m.get('deployment_environment_name'), (m.get('event') or '')[:60])
            res.setdefault(key, []).append((r['labels']['block'], m.get('alert_code') or m.get('EventId_Id') or '-', int(float(s['value'][1]))))
    return res
old, new = run(sys.argv[1]), run(sys.argv[2])
keys = sorted(set(old) | set(new), key=str); same = diff = 0
for k in keys:
    o, n = old.get(k), new.get(k)
    ob = sorted({x[0] for x in o}) if o else None; nb = sorted({x[0] for x in n}) if n else None
    flag = 'same' if ob == nb else 'CHANGED'
    same += flag == 'same'; diff += flag != 'same'
    print(f"{flag:8} old={ob!s:12} new={nb!s:12} code(new)={sorted({x[1] for x in n}) if n else None!s:10} n={sum(x[2] for x in (n or o))} {k[0]}/{k[1]} [{k[2]}] {k[3]}")
print(f"\n{len(keys)} distinct real Fatal lines (30d): {same} in the same block under old and new rules, {diff} different")
print('lines in no rule at all (old/new):', sum(1 for k in keys if not old.get(k)), '/', sum(1 for k in keys if not new.get(k)))
print('lines in MORE than one rule (old/new):', sum(1 for k in keys if len(old.get(k) or []) > 1), '/', sum(1 for k in keys if len(new.get(k) or []) > 1))
