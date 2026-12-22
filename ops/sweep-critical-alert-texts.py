#!/usr/bin/env python3
"""Sweep: every Critical log call in Local's money services, and whether its TEXT carries "NAME (code)".

Why (T-1220, 20 Dec 2026): a service may not send the EventId to Loki (seen: DSP lines on Core dev.7 to dev.10; the dev1
Merchant Co-op on Core dev.14 still does), so a Critical line can reach Grafana with no code unless the code is in the message text. The Loki rules in
grafana/provisioning/alerting/local-critical-log-alerts.yaml read the code from the text in the form

    SETTLEMENT_CARD_FEE_MODE_HOLD_FAILED (7308): Settlement {SettlementId}: ...

(the closed event NAME in capitals, a space, the number in brackets, anywhere in the line). A Critical call whose text does
not carry that shape still reaches a person (its class is named in the rule for its block, and the alert says "CODE
MISSING"), but without its code. This script lists those calls, with file and line, so each service can fix its own.

usage: python3 ops/sweep-critical-alert-texts.py [--markdown] [--repos-dir ~/repos] <repo directory>=<git ref> ...
       e.g. G1.Hub.Libraries=origin/main G1.Merchant.Coop=origin/main G1.Merchant.Hub=origin/main G1.Noc.Global=origin/main G1.Dsp=origin/main

It reads source only (git show / git grep) and changes nothing. It is a text scan, not a compiler: a call whose event is a
variable it cannot resolve is shown as "(variable)" and must be read by hand; a string built at run time cannot be seen.
"""
import argparse
import os
import re
import subprocess
import sys

CALL = re.compile(r'(\.Critical\(|\bLogCritical\(|\.Log\(\s*LogLevel\.Critical\s*,)')
EVENT_DECL = re.compile(r'EventId\s+(\w+)\s*=\s*new\s*(?:EventId)?\s*\(\s*(\d+)\s*,\s*"([^"]+)"')
NAME_CODE = re.compile(r'\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+ \(7[3-7]\d\d\)')
# Hub.Libraries (PR #95 head 77fb93ad) writes "{EventName} ({EventCode}): ..." with an ENUM name and an int code. Core's LogSafetyFilterSink
# keeps enums and ints (IsSafePrimitive), so these render as "PAYOUT_HELD (7306): ..." and count as shaped. A string name would be redacted.
NAME_CODE_TEMPLATE = re.compile(r'^\s*\{EventName\} \(\{EventCode\}\)')
NAME_ONLY = re.compile(r'\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+){2,}\b')


def git(repo_dir, *args):
    return subprocess.run(['git', '-C', repo_dir, *args], capture_output=True, text=True).stdout


def strip_comments(src):
    """Blank out // and /* */ comments (newlines kept, so line numbers stay right); string literals are left alone."""
    out, i, n = [], 0, len(src)
    while i < n:
        c = src[i]
        if src.startswith('"""', i):  # raw string literal
            j = src.find('"""', i + 3)
            j = n if j < 0 else j + 3
            out.append(src[i:j]); i = j
        elif c == '"' or (c in '$@' and i + 1 < n and src[i + 1] in '"$@'):
            j, verbatim = i, False
            while j < n and src[j] in '$@':
                verbatim |= src[j] == '@'
                j += 1
            j += 1  # opening quote
            while j < n:
                if verbatim and src.startswith('""', j):
                    j += 2
                elif not verbatim and src[j] == '\\':
                    j += 2
                elif src[j] == '"':
                    j += 1
                    break
                else:
                    j += 1
            out.append(src[i:j]); i = j
        elif c == "'":  # char literal
            j = i + 1
            while j < n and src[j] != "'":
                j += 2 if src[j] == '\\' else 1
            out.append(src[i:j + 1]); i = j + 1
        elif src.startswith('//', i):
            j = src.find('\n', i)
            j = n if j < 0 else j
            out.append(' ' * (j - i)); i = j
        elif src.startswith('/*', i):
            j = src.find('*/', i + 2)
            j = n if j < 0 else j + 2
            out.append(re.sub(r'[^\n]', ' ', src[i:j])); i = j
        else:
            out.append(c); i += 1
    return ''.join(out)


def blank_strings(src):
    """Same length as src, string and char literal CONTENTS replaced by spaces (newlines kept): safe for brace and keyword scans."""
    out, i, n = [], 0, len(src)
    while i < n:
        c = src[i]
        if src.startswith('"""', i):
            j = src.find('"""', i + 3); j = n if j < 0 else j + 3
            out.append(re.sub(r'[^\n]', ' ', src[i:j])); i = j
        elif c == '"' or (c in '$@' and i + 1 < n and src[i + 1] in '"$@'):
            j, verbatim = i, False
            while j < n and src[j] in '$@':
                verbatim |= src[j] == '@'; j += 1
            j += 1
            while j < n:
                if verbatim and src.startswith('""', j): j += 2
                elif not verbatim and src[j] == '\\': j += 2
                elif src[j] == '"': j += 1; break
                else: j += 1
            out.append(re.sub(r'[^\n]', ' ', src[i:j])); i = j
        elif c == "'":
            j = i + 1
            while j < n and src[j] != "'": j += 2 if src[j] == '\\' else 1
            out.append(re.sub(r'[^\n]', ' ', src[i:j + 1])); i = j + 1
        else:
            out.append(c); i += 1
    return ''.join(out)


TYPE_DECL = re.compile(r'^[ \t]*(?:(?:public|internal|private|protected|sealed|static|abstract|partial|readonly|file|unsafe|new)\s+)*'
                       r'(?:class|record\s+struct|record\s+class|record|struct|interface)\s+(\w+)', re.M)


def type_spans(code):
    """(start, end, name) for every type declaration with a body, using brace matching on the string-blanked source."""
    spans = []
    for m in TYPE_DECL.finditer(code):
        i, paren = m.end(), 0
        while i < len(code):
            ch = code[i]
            paren += (ch == '(') - (ch == ')')
            if paren == 0 and ch in '{;':
                break
            i += 1
        if i >= len(code) or code[i] == ';':
            continue
        depth, j = 0, i
        while j < len(code):
            depth += (code[j] == '{') - (code[j] == '}')
            j += 1
            if depth == 0:
                break
        spans.append((m.start(), j, m.group(1)))
    return spans


def literals(call_args):
    return ' '.join(re.findall(r'(?:\$@|@\$|\$|@)?"((?:[^"\\]|\\.|"")*)"', call_args))


def scan(repos_dir, specs):
    sites, decls, helpers = [], [], {}
    for spec in specs:
        repo, ref = spec.split('=', 1)
        rd = os.path.join(repos_dir, repo)
        listed = git(rd, 'grep', '-l', '-E', r'\.Critical\(|LogCritical\(|LogLevel\.Critical|EventId\s+\w+\s*=\s*new', ref, '--', '*.cs')
        for f in [x.split(':', 1)[1] for x in listed.split('\n') if ':' in x]:
            if re.search(r'(^|/)(obj|bin|tests?)(/|$)|\.Tests?/', f, re.I):
                continue
            src = strip_comments(git(rd, 'show', f'{ref}:{f}'))
            spans = type_spans(blank_strings(src))
            ns = (re.search(r'^\s*namespace\s+([\w.]+)', src, re.M) or [0, ''])[1]
            cls_at = lambda pos: next((n for a, b, n in sorted((x for x in spans if x[0] <= pos < x[1]), key=lambda x: -x[0])), '?')
            for hm in re.finditer(r'EventId\s+(\w+)\s*\([^)]*\)\s*=>\s*([^;]+);', src):
                helpers[(repo, hm.group(1))] = re.findall(r'\w+', hm.group(2))
            for m in EVENT_DECL.finditer(src):
                decls.append(dict(repo=repo, file=f, cls=cls_at(m.start()), member=m.group(1), code=int(m.group(2)), name=m.group(3)))
            for m in CALL.finditer(src):
                depth, j = 1, m.end()
                while j < len(src) and depth:
                    depth += (src[j] == '(') - (src[j] == ')')
                    j += 1
                args = src[m.end():j - 1]
                first = args.strip().split(',')[0].strip()
                ev = first if re.fullmatch(r'[\w.]+', first) and not first[0].isdigit() else None
                sites.append(dict(repo=repo, file=f, line=src[:m.start()].count('\n') + 1, cls=cls_at(m.start()),
                                  scope=f'{ns}.{cls_at(m.start())}', ev=ev, text=literals(args), src=src))
    for s in sites:
        s['code'] = s['name'] = None
        s['codes'] = []
        if s['ev'] and '.' not in s['ev'] and s['ev'][0].islower():  # a local variable: read what it is set from
            rhs = re.search(r'(?:var|EventId)\s+' + re.escape(s['ev']) + r'\s*=\s*([^;]+);', s['src'])
            words = re.findall(r'\w+', rhs.group(1)) if rhs else []
            for w in list(words):  # a helper method (declared anywhere in the repo): add the members named in its body
                words += helpers.get((s['repo'], w), [])
            members = {d['member']: d for d in decls if d['repo'] == s['repo']}
            s['codes'] = sorted({members[w]['code'] for w in words if w in members})
            if s['codes']:
                s['code'] = s['codes'][0]
                s['name'] = ' or '.join(f"{members[w]['code']} {members[w]['name']}" for w in dict.fromkeys(words) if w in members)
            s['ev'] = None
        if s['ev']:
            owner, _, member = s['ev'].rpartition('.')
            cand = [d for d in decls if d['member'] == member and (not owner or d['cls'] == owner.split('.')[-1])]
            cand = ([d for d in cand if d['file'] == s['file']] or [d for d in cand if d['repo'] == s['repo']] or cand)
            if cand:
                s['code'], s['name'] = cand[0]['code'], cand[0]['name']
        s['shaped'] = bool(NAME_CODE.search(s['text']) or NAME_CODE_TEMPLATE.search(s['text']))
        found = None if s['shaped'] else NAME_ONLY.search(s['text'])
        s['bare_name'] = found.group(0) if found else None
    return sites


def block_of(s):
    return f"{s['code'] // 100}xx" if s['code'] else 'variable'


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--repos-dir', default=os.path.expanduser('~/repos'))
    ap.add_argument('--markdown', action='store_true')
    ap.add_argument('specs', nargs='+')
    a = ap.parse_args()
    sites = [s for s in scan(a.repos_dir, a.specs) if s['code'] is None or 7300 <= s['code'] < 7800]
    sites.sort(key=lambda s: (block_of(s), s['repo'], s['file'], s['line']))
    missing = [s for s in sites if not s['shaped']]
    print(f"{len(sites)} Critical call(s) in the 73xx-77xx services; {len(sites) - len(missing)} carry \"NAME (code)\" in their text; {len(missing)} do not.")
    if a.markdown:
        sites = missing
        print('\n| Block | Code | Repo | File:line | Class (Loki scope) | `NAME (code)` in the text? | The text shows |')
        print('|---|---|---|---|---|---|---|')
    for s in sites:
        code = (s['name'] if len(s['codes']) > 1 else f"{s['code']} {s['name']}") if s['code'] else '(variable)'
        shown = 'NAME (code)' if s['shaped'] else (f"the name only: `{s['bare_name']}`" if s['bare_name'] else 'no code, no name')
        if a.markdown:
            print(f"| {block_of(s)} | {code} | {s['repo']} | `{s['file'].split('/', 1)[-1]}:{s['line']}` | `{s['cls']}` | {'yes' if s['shaped'] else '**no**'} | {shown} |")
        else:
            print(f"{block_of(s):8} {code:48} {s['repo']:18} {s['file'].split('/')[-1]}:{s['line']:<5} {s['cls']:34} {'ok     ' if s['shaped'] else 'MISSING'} {shown}")


if __name__ == '__main__':
    sys.exit(main())
