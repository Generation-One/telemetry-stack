#!/usr/bin/env python3
"""Offline Python proof for the Stripe ExecuteIntent unhandled-exception rules (Penny, 25 Dec 2026).

Parses local-person-money-stripe-refused and local-chat-stripe-refused directly from
grafana/provisioning/alerting/local-person-alerts.yaml and evaluates their actual LogQL
filters, window, thresholds, and routing settings against made-up Loki OTLP log records.

NOTE: This is an offline Python-only proof on made-up lines modeled from reading
G1.Noc.Global v3.0.0-dev.14 + G1.Platform.Core v3.0.0-dev.5 + Serilog.Sinks.OpenTelemetry 4.3.1
+ Loki OTLP structured metadata. Per Penny's ruling, one real Production line from dev.14
must still be seen in Loki (on build1 with a made-up key) before merging this rule.

  python3 ops/stripe-refused-rule-proof.py
  python3 ops/stripe-refused-rule-proof.py --switch-offs
"""
import argparse
import os
import re
import subprocess
import sys
import tempfile
import unittest

RULES_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), '..', 'grafana', 'provisioning', 'alerting', 'local-person-alerts.yaml'
)

PHONE_UID = 'local-person-money-stripe-refused'
CHAT_UID = 'local-chat-stripe-refused'

KESTREL_PROD_LINE = (
    'Connection id "0HN1234567890", Request id "0HN1234567890:00000001": '
    'An unhandled exception was thrown by the application.'
)

STRIPE_REFUSED_STACK = (
    'Stripe.StripeException: Your account cannot currently make live charges.\n'
    '   at Stripe.StripeClient.ProcessResponse[T](StripeResponse response)\n'
    '   at Stripe.PaymentIntentService.CreateAsync(PaymentIntentCreateOptions options, RequestOptions requestOptions, CancellationToken cancellationToken)\n'
    '   at G1.Payments.Services.Stripe.Payments.StripePaymentProvider.ExecuteIntent(ExecuteIntentCtx ctx, CancellationToken ct) in /src/StripePaymentProvider.cs:line 111\n'
    '   at G1.Payments.Services.Payments.PaymentIntentService.ExecuteIntent(ExecutePaymentIntentRequest executePaymentIntent, CancellationToken ct) in /src/PaymentIntentService.cs:line 92\n'
    '   at G1.Payments.Api.Controllers.Api.Customer.ExecutePaymentIntentEndpoint.IntentHandler(ExecutePaymentIntentDto createPaymentIntent, HttpContext ctx, ILogger`1 logger, IPaymentIntentService paymentService, CancellationToken cancellationToken)'
)

OTHER_EXCEPTION_STACK = (
    'System.InvalidOperationException: Database cursor closed\n'
    '   at G1.Noc.Global.Services.Merchant.AgentConfigurationService.GetAsync(String agentId, CancellationToken ct)'
)

TASK_CANCELED_STACK = (
    'System.Threading.Tasks.TaskCanceledException: A task was canceled.\n'
    '   at System.Net.Http.HttpClient.SendAsync(HttpRequestMessage request, CancellationToken cancellationToken)\n'
    '   at G1.Payments.Services.Stripe.Payments.StripePaymentProvider.ExecuteIntent(ExecuteIntentCtx ctx, CancellationToken ct)'
)

OP_CANCELED_STACK = (
    'System.OperationCanceledException: The operation was canceled.\n'
    '   at G1.Payments.Services.Stripe.Payments.StripePaymentProvider.ExecuteIntent(ExecuteIntentCtx ctx, CancellationToken ct)'
)

WRAPPED_CANCELED_STACK = (
    'System.AggregateException: One or more errors occurred. (A task was canceled.)\n'
    ' ---> System.Threading.Tasks.TaskCanceledException: A task was canceled.\n'
    '   at G1.Payments.Services.Stripe.Payments.StripePaymentProvider.ExecuteIntent(ExecuteIntentCtx ctx, CancellationToken ct)'
)

TIMEOUT_CANCELED_STACK = (
    'System.Threading.Tasks.TaskCanceledException: The request was canceled due to the configured HttpClient.Timeout of 80 seconds elapsing.\n'
    ' ---> System.TimeoutException: The operation was canceled.\n'
    ' ---> System.Threading.Tasks.TaskCanceledException: The operation was canceled.\n'
    '   at System.Net.Http.HttpClient.HandleFailure(Exception e, Boolean telemetryStarted, HttpResponseMessage response, CancellationTokenSource cts, CancellationToken cancellationToken, CancellationTokenSource pendingRequestsCts)\n'
    '   at Stripe.SystemNetHttpClient.SendHttpRequest(StripeRequest request, CancellationToken cancellationToken)\n'
    '   at Stripe.PaymentIntentService.SearchAsync(PaymentIntentSearchOptions options, RequestOptions requestOptions, CancellationToken cancellationToken)\n'
    '   at G1.Payments.Services.Stripe.Payments.StripePaymentProvider.ExecuteIntent(ExecuteIntentCtx ctx, CancellationToken ct) in /src/StripePaymentProvider.cs:line 61'
)

OP_CANCELED_TIMEOUT_STACK = (
    'System.OperationCanceledException: The operation was canceled.\n'
    ' ---> System.TimeoutException: Request timed out.\n'
    '   at G1.Payments.Services.Stripe.Payments.StripePaymentProvider.ExecuteIntent(ExecuteIntentCtx ctx, CancellationToken ct)'
)

WRAPPED_TIMEOUT_STACK = (
    'System.AggregateException: One or more errors occurred. (The request was canceled due to the configured HttpClient.Timeout of 80 seconds elapsing.)\n'
    ' ---> System.Threading.Tasks.TaskCanceledException: The request was canceled due to the configured HttpClient.Timeout of 80 seconds elapsing.\n'
    ' ---> System.TimeoutException: The operation was canceled.\n'
    '   at G1.Payments.Services.Stripe.Payments.StripePaymentProvider.ExecuteIntent(ExecuteIntentCtx ctx, CancellationToken ct)'
)

OTHER_TIMEOUT_STACK = (
    'System.Threading.Tasks.TaskCanceledException: The request was canceled due to the configured HttpClient.Timeout of 80 seconds elapsing.\n'
    ' ---> System.TimeoutException: The operation was canceled.\n'
    '   at G1.Noc.Global.Services.Merchant.AgentConfigurationService.GetAsync(String agentId, CancellationToken ct)'
)


def parse_rule(yaml_text, uid):
    """Extract key fields of one rule block from local-person-alerts.yaml."""
    marker = '      - uid: %s\n' % uid
    if marker not in yaml_text:
        raise AssertionError('rule %s not found in rules file' % uid)
    after = yaml_text.split(marker, 1)[1]
    end = len(after)
    for stop in ('\n      - uid: ', '\n  - orgId: ', '\ncontactPoints:'):
        idx = after.find(stop)
        if idx != -1 and idx < end:
            end = idx
    block = after[:end]

    expr = ''
    if 'expr: |-\n' in block:
        lines = []
        for line in block.split('expr: |-\n', 1)[1].split('\n'):
            if not line.startswith(' ' * 16):
                break
            lines.append(line[16:])
        expr = '\n'.join(lines).strip()

    thresh_m = re.search(r'evaluator:\s*\{\s*type:\s*(\w+),\s*params:\s*\[(\d+)\]\s*\}', block)
    err_m = re.search(r'(?m)^        execErrState:\s*(\S+)', block)
    say_m = re.search(r"(?m)^          say:\s*'((?:[^']|'')*)'", block)
    recv_m = re.search(r'(?m)^          receiver:\s*(\S+)', block)
    mute_m = re.search(r'(?m)^          mute_time_intervals:\s*\[([^\]]*)\]', block)
    rep_m = re.search(r'(?m)^          repeat_interval:\s*(\S+)', block)
    team_m = re.search(r'(?m)^        labels:\s*\{[^}]*team:\s*([^,}\s]+)', block)

    return {
        'uid': uid,
        'expr': expr,
        'eval_type': thresh_m.group(1) if thresh_m else None,
        'threshold': int(thresh_m.group(2)) if thresh_m else None,
        'exec_err_state': err_m.group(1) if err_m else None,
        'say': say_m.group(1).replace("''", "'") if say_m else None,
        'receiver': recv_m.group(1) if recv_m else None,
        'mute_time_intervals': [x.strip() for x in mute_m.group(1).split(',') if x.strip()] if mute_m else [],
        'repeat_interval': rep_m.group(1) if rep_m else None,
        'team': team_m.group(1) if team_m else None,
    }


def _split_pipeline(inner):
    """Split a LogQL pipeline on '|' outside quotes/backticks."""
    parts, cur = [], []
    quote = None
    i = 0
    while i < len(inner):
        ch = inner[i]
        if quote:
            cur.append(ch)
            if ch == '\\' and quote == '"' and i + 1 < len(inner):
                i += 1
                cur.append(inner[i])
            elif ch == quote:
                quote = None
        else:
            if ch in ('"', '`'):
                quote = ch
                cur.append(ch)
            elif ch == '|' and (i + 1 >= len(inner) or inner[i + 1] not in ('=', '~')):
                parts.append(''.join(cur).strip())
                cur = []
            else:
                cur.append(ch)
        i += 1
    if cur:
        parts.append(''.join(cur).strip())
    return parts


def _split_or(stage):
    """Split a LogQL label-filter stage on ' or ' outside quotes/backticks."""
    parts, cur = [], []
    quote = None
    i = 0
    n = len(stage)
    while i < n:
        ch = stage[i]
        if quote:
            cur.append(ch)
            if ch == '\\' and quote == '"' and i + 1 < n:
                i += 1
                cur.append(stage[i])
            elif ch == quote:
                quote = None
            i += 1
        else:
            if ch in ('"', '`'):
                quote = ch
                cur.append(ch)
                i += 1
            elif (
                i > 0
                and stage[i - 1].isspace()
                and stage[i:i + 2] == 'or'
                and i + 2 < n
                and stage[i + 2].isspace()
            ):
                parts.append(''.join(cur).strip())
                cur = []
                i += 2
            else:
                cur.append(ch)
                i += 1
    if cur:
        parts.append(''.join(cur).strip())
    return parts


def _unquote(token):
    token = token.strip()
    if len(token) >= 2 and token[0] == '`' and token[-1] == '`':
        return token[1:-1]
    if len(token) >= 2 and token[0] == '"' and token[-1] == '"':
        return token[1:-1].replace('\\"', '"').replace('\\\\', '\\')
    raise AssertionError('unexpected quoted token in LogQL: %r' % token)


def evaluate_logql(expr, records):
    """Evaluate sum(count_over_time(<selector> <pipeline> [<window>])) on made-up Loki records.

    Each record is a dict: {'age_minutes': float, 'line': str, 'labels': dict}.
    Regex matchers (=~, !~) use full-string anchoring as in LogQL/RE2, respecting (?s).
    """
    m = re.match(r'^sum\(count_over_time\((.*)\s+\[(\d+)m\]\)\)$', expr.strip(), re.DOTALL)
    if not m:
        raise AssertionError('LogQL does not match expected sum(count_over_time(... [Nm])) form: %r' % expr)
    body, window_min = m.group(1).strip(), int(m.group(2))

    # Split stream selector {...} from pipeline stages.
    sel_m = re.match(r'^\{([^}]*)\}\s*(.*)$', body, re.DOTALL)
    if not sel_m:
        raise AssertionError('LogQL missing stream selector: %r' % body)
    selector_raw, rest = sel_m.group(1), sel_m.group(2).strip()

    stream_checks = []
    for item in [x.strip() for x in selector_raw.split(',') if x.strip()]:
        sm = re.match(r'^([A-Za-z_][A-Za-z0-9_]*)\s*(=|!=|=~|!~)\s*(".*"|`.*`)$', item)
        if not sm:
            raise AssertionError('unparseable stream matcher: %r' % item)
        stream_checks.append((sm.group(1), sm.group(2), _unquote(sm.group(3))))

    # Extract leading line filters (|=, !=, |~, !~) before label filters.
    line_checks = []
    while rest:
        lm = re.match(r'^(\|=|!=|\|~|!~)\s*(`[^`]*`|"(?:[^"\\]|\\.)*")\s*(.*)$', rest, re.DOTALL)
        if not lm:
            break
        line_checks.append((lm.group(1), _unquote(lm.group(2))))
        rest = lm.group(3).strip()

    label_checks = []
    if rest:
        if not rest.startswith('|'):
            raise AssertionError('expected pipeline "|" before label filters, got: %r' % rest)
        for stage in _split_pipeline(rest[1:]):
            if not stage:
                continue
            alts = []
            for term in _split_or(stage):
                fm = re.match(r'^([A-Za-z_][A-Za-z0-9_]*)\s*(=|!=|=~|!~)\s*(`[^`]*`|"(?:[^"\\]|\\.)*")$', term, re.DOTALL)
                if not fm:
                    raise AssertionError('unparseable label filter stage: %r' % stage)
                alts.append((fm.group(1), fm.group(2), _unquote(fm.group(3))))
            label_checks.append(alts)

    def match_op(val, op, pat):
        if op == '=':
            return val == pat
        if op == '!=':
            return val != pat
        if op == '=~':
            return re.fullmatch(pat, val) is not None
        if op == '!~':
            return re.fullmatch(pat, val) is None
        raise AssertionError('unknown op: %r' % op)

    count = 0
    for rec in records:
        if rec.get('age_minutes', 0) > window_min:
            continue
        labels = rec.get('labels', {})
        line = rec.get('line', '')
        ok = True
        for k, op, pat in stream_checks:
            if not match_op(str(labels.get(k, '')), op, pat):
                ok = False
                break
        if not ok:
            continue
        for op, pat in line_checks:
            if op == '|=' and pat not in line:
                ok = False
                break
            if op == '!=' and pat in line:
                ok = False
                break
            if op == '|~' and re.search(pat, line) is None:
                ok = False
                break
            if op == '!~' and re.search(pat, line) is not None:
                ok = False
                break
        if not ok:
            continue
        for alts in label_checks:
            if not any(match_op(str(labels.get(k, '')), op, pat) for k, op, pat in alts):
                ok = False
                break
        if ok:
            count += 1
    return count


def rule_fires(rule, records):
    cnt = evaluate_logql(rule['expr'], records)
    if rule['eval_type'] == 'gt':
        return cnt > rule['threshold']
    raise AssertionError('unsupported evaluator: %r' % rule['eval_type'])


def make_record(
    service='global-noc',
    env='prod',
    severity='Error',
    line=KESTREL_PROD_LINE,
    ex_type='Stripe.StripeException',
    ex_stack=STRIPE_REFUSED_STACK,
    age_minutes=1,
):
    return {
        'age_minutes': age_minutes,
        'line': line,
        'labels': {
            'service_name': service,
            'deployment_environment_name': env,
            'severity_text': severity,
            'exception_type': ex_type,
            'exception_stacktrace': ex_stack,
        },
    }


class StripeRefusedRuleProofTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = os.environ.get('RULES_UNDER_TEST', RULES_PATH)
        with open(path, 'r', encoding='utf-8') as fh:
            cls.yaml_text = fh.read()
        cls.phone = parse_rule(cls.yaml_text, PHONE_UID)
        cls.chat = parse_rule(cls.yaml_text, CHAT_UID)

    def test_rule_metadata_matches_penny_ruling(self):
        self.assertEqual(self.phone['expr'], self.chat['expr'])
        self.assertEqual(self.phone['receiver'], 'local-duty-person-ring')
        self.assertEqual(self.phone['mute_time_intervals'], ['eat-me-closed'])
        self.assertEqual(self.phone['repeat_interval'], '2h')
        self.assertEqual(self.phone['exec_err_state'], 'KeepLast')
        self.assertEqual(self.phone['say'], "Card payments at Local may be blocked. Don't refund anything in Stripe.")
        self.assertEqual(self.chat['exec_err_state'], 'Error')
        self.assertEqual(self.chat['mute_time_intervals'], [])
        self.assertEqual(self.chat['team'], 'local-platform')

    def test_one_prod_line_rings_chat_only_not_phone(self):
        recs = [make_record(age_minutes=2)]
        self.assertTrue(rule_fires(self.chat, recs), 'chat must alert from the first line')
        self.assertFalse(rule_fires(self.phone, recs), 'phone must wait for 2 in 30 minutes')

    def test_two_prod_lines_in_30m_ring_both(self):
        recs = [make_record(age_minutes=2), make_record(age_minutes=10)]
        self.assertTrue(rule_fires(self.chat, recs), 'chat must alert')
        self.assertTrue(rule_fires(self.phone, recs), 'phone must ring on 2 in 30 minutes')

    def test_two_lines_outside_30m_window_do_not_ring_phone(self):
        recs = [make_record(age_minutes=2), make_record(age_minutes=35)]
        self.assertTrue(rule_fires(self.chat, recs))
        self.assertFalse(rule_fires(self.phone, recs), 'line older than 30m must not count toward phone threshold')

    def test_dev_lines_ring_neither(self):
        recs = [make_record(env='dev', age_minutes=i) for i in (1, 2, 3)]
        self.assertFalse(rule_fires(self.chat, recs), 'dev line must not alert chat')
        self.assertFalse(rule_fires(self.phone, recs), 'dev line must not ring phone')

    def test_other_exception_rings_neither(self):
        recs = [
            make_record(ex_type='System.InvalidOperationException', ex_stack=OTHER_EXCEPTION_STACK, age_minutes=i)
            for i in (1, 2, 3)
        ]
        self.assertFalse(rule_fires(self.chat, recs), 'unrelated exception must not alert chat')
        self.assertFalse(rule_fires(self.phone, recs), 'unrelated exception must not ring phone')

    def test_cancelled_requests_ring_neither(self):
        recs = [
            make_record(ex_type='System.Threading.Tasks.TaskCanceledException', ex_stack=TASK_CANCELED_STACK, age_minutes=1),
            make_record(ex_type='System.OperationCanceledException', ex_stack=OP_CANCELED_STACK, age_minutes=2),
            make_record(ex_type='System.AggregateException', ex_stack=WRAPPED_CANCELED_STACK, age_minutes=3),
        ]
        self.assertFalse(rule_fires(self.chat, recs), 'cancelled request without TimeoutException must not alert chat')
        self.assertFalse(rule_fires(self.phone, recs), 'cancelled request without TimeoutException must not ring phone')

    def test_real_timeout_one_line_rings_chat_only_not_phone(self):
        recs = [
            make_record(ex_type='System.Threading.Tasks.TaskCanceledException', ex_stack=TIMEOUT_CANCELED_STACK, age_minutes=2),
        ]
        self.assertTrue(rule_fires(self.chat, recs), 'real timeout must alert chat from the first line')
        self.assertFalse(rule_fires(self.phone, recs), 'phone must wait for 2 real timeouts in 30 minutes')

    def test_real_timeout_two_lines_in_30m_ring_both(self):
        for name, recs in (
            (
                'task-canceled-with-timeout',
                [
                    make_record(ex_type='System.Threading.Tasks.TaskCanceledException', ex_stack=TIMEOUT_CANCELED_STACK, age_minutes=2),
                    make_record(ex_type='System.Threading.Tasks.TaskCanceledException', ex_stack=TIMEOUT_CANCELED_STACK, age_minutes=10),
                ],
            ),
            (
                'op-canceled-and-wrapped-with-timeout',
                [
                    make_record(ex_type='System.OperationCanceledException', ex_stack=OP_CANCELED_TIMEOUT_STACK, age_minutes=2),
                    make_record(ex_type='System.AggregateException', ex_stack=WRAPPED_TIMEOUT_STACK, age_minutes=8),
                ],
            ),
        ):
            with self.subTest(case=name):
                self.assertTrue(rule_fires(self.chat, recs), 'real timeout must alert chat')
                self.assertTrue(rule_fires(self.phone, recs), '2 real timeouts in 30m must ring phone')

    def test_real_timeout_dev_or_other_endpoint_rings_neither(self):
        dev_recs = [
            make_record(env='dev', ex_type='System.Threading.Tasks.TaskCanceledException', ex_stack=TIMEOUT_CANCELED_STACK, age_minutes=i)
            for i in (1, 2)
        ]
        other_recs = [
            make_record(ex_type='System.Threading.Tasks.TaskCanceledException', ex_stack=OTHER_TIMEOUT_STACK, age_minutes=i)
            for i in (1, 2)
        ]
        self.assertFalse(rule_fires(self.chat, dev_recs), 'dev timeout must not alert chat')
        self.assertFalse(rule_fires(self.phone, dev_recs), 'dev timeout must not ring phone')
        self.assertFalse(rule_fires(self.chat, other_recs), 'unrelated timeout must not alert chat')
        self.assertFalse(rule_fires(self.phone, other_recs), 'unrelated timeout must not ring phone')

    def test_other_service_rings_neither(self):
        recs = [make_record(service='merchant', age_minutes=1), make_record(service='merchant', age_minutes=2)]
        self.assertFalse(rule_fires(self.chat, recs))
        self.assertFalse(rule_fires(self.phone, recs))


SWITCH_OFFS = [
    (
        'off-dev-filter',
        '| deployment_environment_name!="dev" | exception_stacktrace =~ `(?s).*StripePaymentProvider\\.ExecuteIntent.*`',
        '| exception_stacktrace =~ `(?s).*StripePaymentProvider\\.ExecuteIntent.*`',
        'test_dev_lines_ring_neither',
    ),
    (
        'off-execute-intent-filter',
        '| exception_stacktrace =~ `(?s).*StripePaymentProvider\\.ExecuteIntent.*` ',
        '',
        'test_other_exception_rings_neither',
    ),
    (
        'off-cancel-filter',
        '| exception_type !~ `(?s).*(TaskCanceledException|OperationCanceledException).*` or exception_stacktrace =~ `(?s).*TimeoutException.*` | exception_stacktrace !~ `(?s).*(TaskCanceledException|OperationCanceledException).*` or exception_stacktrace =~ `(?s).*TimeoutException.*` ',
        '',
        'test_cancelled_requests_ring_neither',
    ),
    (
        'off-timeout-exception',
        ' or exception_stacktrace =~ `(?s).*TimeoutException.*`',
        '',
        'test_real_timeout_two_lines_in_30m_ring_both',
    ),
    (
        'off-phone-threshold',
        '          - refId: C\n            datasourceUid: __expr__\n            model: { refId: C, type: threshold, expression: B, conditions: [ { evaluator: { type: gt, params: [1] } } ] }\n',
        '          - refId: C\n            datasourceUid: __expr__\n            model: { refId: C, type: threshold, expression: B, conditions: [ { evaluator: { type: gt, params: [0] } } ] }\n',
        'test_one_prod_line_rings_chat_only_not_phone',
    ),
    (
        'off-phone-mute',
        '          repeat_interval: 2h\n          mute_time_intervals: [eat-me-closed]\n        isPaused: false\n\n      # The co-op',
        '          repeat_interval: 2h\n        isPaused: false\n\n      # The co-op',
        'test_rule_metadata_matches_penny_ruling',
    ),
]


def run_switch_offs():
    with open(RULES_PATH, 'r', encoding='utf-8') as fh:
        original = fh.read()
    failed = []
    with tempfile.TemporaryDirectory() as tmp:
        for name, old, new, test_name in SWITCH_OFFS:
            if old not in original:
                print('NOT RUN %s: snippet not found' % name)
                failed.append(name)
                continue
            mutant_path = os.path.join(tmp, name + '.yaml')
            with open(mutant_path, 'w', encoding='utf-8') as fh:
                fh.write(original.replace(old, new))
            env = dict(os.environ, RULES_UNDER_TEST=mutant_path)
            proc = subprocess.run(
                [sys.executable, __file__, 'StripeRefusedRuleProofTests.' + test_name],
                capture_output=True,
                text=True,
                env=env,
                timeout=30,
            )
            combined = proc.stdout + proc.stderr
            first_err = next((ln for ln in combined.splitlines() if ln.startswith('AssertionError:')), '')
            if proc.returncode == 1 and first_err.startswith('AssertionError:'):
                print('RED (proven) %-28s -> %s (%s)' % (name, test_name, first_err[:120]))
            else:
                print('NOT PROVEN   %-28s -> rc=%d %s' % (name, proc.returncode, combined[-300:]))
                failed.append(name)
    if failed:
        print('SWITCH-OFF FAIL:', failed)
        sys.exit(1)
    print('ALL %d SWITCH-OFFS PROVEN RED AT ASSERTION' % len(SWITCH_OFFS))


def main():
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument('--switch-offs', action='store_true')
    known, rest = ap.parse_known_args()
    if known.switch_offs:
        run_switch_offs()
        return
    unittest.main(argv=[sys.argv[0]] + rest, verbosity=2)


if __name__ == '__main__':
    main()
