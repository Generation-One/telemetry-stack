#!/usr/bin/env python3
"""Unit tests and switch-off proofs for ops/duty-person-rules-check.py (T-1224).

Python stdlib only; no container, no network, no server.
  python3 ops/test-duty-person-rules-check.py
  python3 ops/test-duty-person-rules-check.py --switch-offs
"""
import argparse
import contextlib
import datetime
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest

SCRIPT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'duty-person-rules-check.py')
RULES_YAML_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), '..', 'grafana', 'provisioning', 'alerting', 'local-person-alerts.yaml'
)

# Low-entropy, obviously fake fixture values (never real or random-looking keys).
FAKE_WEBHOOK_URL = 'https://hooks.example.invalid/FAKE_WEBHOOK_SECRET_PATH'
FAKE_PUSHOVER_TOKEN = 'FAKE_SENDER_TOKEN_FIXTURE'
FAKE_PUSHOVER_USER = 'FAKE_USER_KEY_FIXTURE'
FAKE_EMAIL = 'duty-fixture@example.invalid'
FAKE_PHONE = '+356 0000 1234'
FAKE_SIGNER_KEY = 'ed25519:TEST_FIXTURE_SIGNER_KEY'
FAKE_SIG_BYTES = 'TEST_FIXTURE_SIGNATURE_BYTES'


def load_module(path=SCRIPT_PATH, name='duty_person_rules_check'):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def make_discovery_json(signed_record='valid', expires_delta_hours=48, seven_digit_frac=False):
    now = datetime.datetime.now(datetime.timezone.utc)
    exp = now + datetime.timedelta(hours=expires_delta_hours)
    exp_str = exp.strftime('%Y-%m-%dT%H:%M:%S') + ('.1234567Z' if seven_digit_frac else 'Z')
    doc = {
        'coopId': 'merchant-mt-fixture',
        'name': 'Local Merchant Coop',
        'publicKey': FAKE_SIGNER_KEY,
    }
    if signed_record == 'valid':
        doc['signedRecord'] = {
            'version': 1,
            'coopId': 'merchant-mt-fixture',
            'keys': [FAKE_SIGNER_KEY],
            'addresses': {'baseUrl': 'https://merchant-mt.generation.one'},
            'network': {
                'networkId': 'local-fixture',
                'baseUrl': 'https://noc.generation.one',
                'keys': [FAKE_SIGNER_KEY],
            },
            'issuedAt': (now - datetime.timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M:%SZ'),
            'expiresAt': exp_str,
            'signerKey': FAKE_SIGNER_KEY,
            'signature': {
                'entries': [
                    {
                        'algorithm': 'ed25519',
                        'keyFingerprint': 'TEST_FIXTURE_FP',
                        'bytes': FAKE_SIG_BYTES,
                    }
                ]
            },
        }
    elif signed_record == 'null':
        doc['signedRecord'] = None
    elif signed_record == 'missing':
        pass
    elif signed_record == 'no_entries':
        doc['signedRecord'] = {
            'version': 1,
            'expiresAt': exp_str,
            'signerKey': FAKE_SIGNER_KEY,
            'signature': {'entries': []},
        }
    elif signed_record == 'no_signer':
        doc['signedRecord'] = {
            'version': 1,
            'expiresAt': exp_str,
            'signerKey': '',
            'signature': {'entries': [{'algorithm': 'ed25519', 'bytes': FAKE_SIG_BYTES}]},
        }
    return json.dumps(doc)


def make_fake_docker(
    rules_text,
    grafana_logs='',
    logs_rc=0,
    service_counts=None,
    service_raw_values=None,
    service_loki_rc=None,
    discovery_stdout=None,
    discovery_rc=0,
    rule_query_err=None,
    prom_value='1',
    started_at='2026-12-25T06:00:00Z',
):
    """Build a fake docker(*args) callable returning canned CompletedProcess responses."""
    svc_counts = {
        'global-noc': 1,
        'merchant-coop': 2,
        'merchant/eatme': 3,
        'dsp/localcoop': 4,
    }
    if service_counts is not None:
        svc_counts.update(service_counts)
    svc_raw = service_raw_values or {}
    svc_rc = service_loki_rc or {}
    disc_out = make_discovery_json() if discovery_stdout is None else discovery_stdout

    def fake_docker(*args):
        if args[:2] == ('exec', 'grafana') and args[2] == 'cat':
            return subprocess.CompletedProcess(args, 0, rules_text, '')
        if args[:2] == ('inspect', 'grafana'):
            return subprocess.CompletedProcess(args, 0, '%s|true\n' % started_at, '')
        if args[:2] == ('exec', 'grafana') and args[2] == 'stat':
            return subprocess.CompletedProcess(args, 0, '1798170000\n', '')
        if args[0] == 'logs':
            return subprocess.CompletedProcess(args, logs_rc, grafana_logs, '' if logs_rc == 0 else 'cannot read logs')
        if args[:2] == ('exec', 'grafana') and args[2] == 'curl':
            url = args[-1] if args[-1].startswith('http') else args[-3]
            if '/api/discovery' in url:
                return subprocess.CompletedProcess(args, discovery_rc, disc_out if discovery_rc == 0 else '', '' if discovery_rc == 0 else 'curl: (6) Could not resolve host')
            query = args[-1][len('query='):] if args[-1].startswith('query=') else ''
            if 'prometheus:9090' in url:
                if rule_query_err and rule_query_err in query:
                    return subprocess.CompletedProcess(args, 0, '{"status":"error","error":"bad prom"}', '')
                res = [] if 'absent(' in query else [{'metric': {'instance': 'x'}, 'value': [1, prom_value]}]
                return subprocess.CompletedProcess(args, 0, json.dumps({'status': 'success', 'data': {'result': res}}), '')
            if 'loki:3100' in url:
                if rule_query_err and rule_query_err in query:
                    return subprocess.CompletedProcess(args, 0, '{"status":"error","error":"bad loki"}', '')
                # Service liveness queries have deployment_environment_name="prod"
                if 'deployment_environment_name="prod"' in query:
                    for key, pat in (
                        ('global-noc', '{service_name="global-noc"}'),
                        ('merchant-coop', '{service_name="merchant-coop"}'),
                        ('merchant/eatme', '{service_name="merchant"} | deployment_environment_name="prod" | service_tenant_name="eatme"'),
                        ('dsp/localcoop', '{service_name="dsp"} | deployment_environment_name="prod" | service_tenant_name="localcoop"'),
                    ):
                        if pat in query:
                            rc = svc_rc.get(key, 0)
                            if rc != 0:
                                return subprocess.CompletedProcess(args, rc, '', 'curl failed')
                            if key in svc_raw:
                                res = [{'metric': {}, 'value': [1, svc_raw[key]]}]
                                return subprocess.CompletedProcess(args, 0, json.dumps({'status': 'success', 'data': {'result': res}}), '')
                            cnt = svc_counts.get(key, 0)
                            res = [{'metric': {}, 'value': [1, str(cnt)]}] if cnt > 0 else []
                            return subprocess.CompletedProcess(args, 0, json.dumps({'status': 'success', 'data': {'result': res}}), '')
                    # Any other merchant tenant (e.g. apt3/apt4) has logs, proving eatme must be filtered specifically.
                    return subprocess.CompletedProcess(args, 0, json.dumps({'status': 'success', 'data': {'result': [{'metric': {}, 'value': [1, '99']}]}}), '')
                # Person rule Loki queries: 0 series is normal when no fault is firing.
                return subprocess.CompletedProcess(args, 0, json.dumps({'status': 'success', 'data': {'result': []}}), '')
        raise AssertionError('unexpected docker call: %r' % (args,))

    return fake_docker


def run_main(mod, fake_docker, argv=None):
    orig = mod.docker
    mod.docker = fake_docker
    buf = io.StringIO()
    code = None
    try:
        with contextlib.redirect_stdout(buf):
            try:
                mod.main(argv or [])
            except SystemExit as exc:
                code = exc.code
    finally:
        mod.docker = orig
    return code, buf.getvalue()


class MorningCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load_module(os.environ.get('CHECK_UNDER_TEST', SCRIPT_PATH))
        with open(RULES_YAML_PATH, 'r', encoding='utf-8') as fh:
            cls.rules_text = fh.read()

    def test_all_green_passes_and_notes_watcher_not_checked_here(self):
        code, out = run_main(self.mod, make_fake_docker(self.rules_text))
        self.assertEqual(code, 0, out)
        self.assertIn('PASS', out)
        self.assertIn('10 person rules checked', out)
        self.assertIn('delivery phone', out)
        self.assertIn('delivery chat', out)
        self.assertIn('coop signedRecord', out)
        self.assertIn('not checked here', out)
        self.assertIn('journalctl -t watch-observability', out)
        self.assertNotIn('watcher (osrm-mt-1)              ok', out)

    def test_nine_person_rules_fails_needs_ten(self):
        marker = '      - uid: local-person-money-stripe-refused\n'
        self.assertIn(marker, self.rules_text)
        before, after = self.rules_text.split(marker, 1)
        next_rule = after.index('\n      - uid: ')
        nine_rules_text = before + after[next_rule + 1:]
        self.assertEqual(len(self.mod.rules(nine_rules_text)), 9)
        code, out = run_main(self.mod, make_fake_docker(nine_rules_text))
        self.assertEqual(code, 1, out)
        self.assertIn('9 person rules found, 10 wanted', out)
        self.assertNotIn('\nPASS\n', '\n' + out)

    # --- Check 1: failed delivery to phone or chat ---
    def test_check1_failed_phone_delivery_fails_and_names_phone_only(self):
        log = (
            't=2026-12-25T10:00:00Z level=error logger=alertmanager component=dispatcher '
            'msg="Notify for alerts failed" num_alerts=1 '
            'err="local-duty-person-ring/pushover[0]: notify retry canceled due to unrecoverable error: '
            'webhook response status 400 Bad Request token=%s user=%s"\n'
            % (FAKE_PUSHOVER_TOKEN, FAKE_PUSHOVER_USER)
        )
        code, out = run_main(self.mod, make_fake_docker(self.rules_text, grafana_logs=log))
        self.assertEqual(code, 1, out)
        self.assertIn('RED: delivery phone:', out)
        self.assertNotIn('RED: delivery chat:', out)
        self.assertNotIn(FAKE_PUSHOVER_TOKEN, out)
        self.assertNotIn(FAKE_PUSHOVER_USER, out)

    def test_check1_failed_pushover_notifier_error_fails_phone_only(self):
        log = (
            't=2026-12-25T10:01:00Z level=error logger=ngalert.notifier.pushover '
            'msg="failed to send pushover notification" error="webhook response status 400 Bad Request"\n'
        )
        code, out = run_main(self.mod, make_fake_docker(self.rules_text, grafana_logs=log))
        self.assertEqual(code, 1, out)
        self.assertIn('RED: delivery phone:', out)
        self.assertNotIn('RED: delivery chat:', out)

    def test_check1_entrypoint_duty_person_not_reached_fails_phone(self):
        log = 'duty person: NOT REACHED, duty-person-to or duty-person-sender is missing, unreadable or blank\n'
        code, out = run_main(self.mod, make_fake_docker(self.rules_text, grafana_logs=log))
        self.assertEqual(code, 1, out)
        self.assertIn('RED: delivery phone:', out)

    def test_check1_failed_chat_webhook_fails_and_hides_secret_url(self):
        log = (
            't=2026-12-25T10:02:00Z level=error logger=alertmanager component=dispatcher '
            'msg="Notify for alerts failed" num_alerts=1 '
            'err="local-platform-lead/webhook[0]: notify retry canceled due to unrecoverable error: '
            'Post \\"%s\\": dial tcp: lookup hooks.example.invalid: no such host"\n'
            % FAKE_WEBHOOK_URL
        )
        code, out = run_main(self.mod, make_fake_docker(self.rules_text, grafana_logs=log))
        self.assertEqual(code, 1, out)
        self.assertIn('RED: delivery chat:', out)
        self.assertNotIn('RED: delivery phone:', out)
        self.assertNotIn(FAKE_WEBHOOK_URL, out)
        self.assertNotIn('FAKE_WEBHOOK_SECRET_PATH', out)

    def test_check1_both_phone_and_chat_failed_reports_both(self):
        log = (
            'level=error logger=ngalert.notifier.pushover msg="failed to send pushover notification"\n'
            'level=error logger=alerting.notifier.webhook msg="Failed to send webhook" error="Post \\"%s\\""\n'
            % FAKE_WEBHOOK_URL
        )
        code, out = run_main(self.mod, make_fake_docker(self.rules_text, grafana_logs=log))
        self.assertEqual(code, 1, out)
        self.assertIn('RED: delivery phone:', out)
        self.assertIn('RED: delivery chat:', out)
        self.assertNotIn(FAKE_WEBHOOK_URL, out)

    def test_check1_unclassified_notify_error_fails_closed(self):
        log = 'level=error logger=alertmanager component=dispatcher msg="Notify for alerts failed" err="mystery failure"\n'
        code, out = run_main(self.mod, make_fake_docker(self.rules_text, grafana_logs=log))
        self.assertEqual(code, 1, out)
        self.assertIn('RED: delivery other:', out)

    def test_check1_email_only_failure_does_not_mislabel_phone_or_chat(self):
        log = (
            'level=error logger=alertmanager component=dispatcher msg="Notify for alerts failed" '
            'err="fleet-held-orders-live/email[0]: smtp dial timeout %s"\n' % FAKE_EMAIL
        )
        code, out = run_main(self.mod, make_fake_docker(self.rules_text, grafana_logs=log))
        self.assertEqual(code, 0, out)
        self.assertNotIn(FAKE_EMAIL, out)

    def test_check1_unreadable_grafana_log_fails_and_never_prints_ok(self):
        code, out = run_main(self.mod, make_fake_docker(self.rules_text, logs_rc=1))
        self.assertEqual(code, 1, out)
        self.assertIn("Grafana's log cannot be read", out)
        self.assertNotIn('delivery phone                   ok', out)
        self.assertNotIn('delivery chat                    ok', out)

    # --- Check 2: service log liveness (Eat Me by its own tenant) ---
    def test_check2_each_service_silent_fails(self):
        for key, expected_label in (
            ('global-noc', 'logs global-noc (26h)'),
            ('merchant-coop', 'logs merchant-coop (2h)'),
            ('merchant/eatme', 'logs merchant/eatme (2h)'),
            ('dsp/localcoop', 'logs dsp/localcoop (2h)'),
        ):
            with self.subTest(service=key):
                code, out = run_main(self.mod, make_fake_docker(self.rules_text, service_counts={key: 0}))
                self.assertEqual(code, 1, out)
                self.assertIn('RED: ' + expected_label + ':', out)

    def test_check2_eatme_tenant_is_queried_not_all_merchants(self):
        queries_seen = []
        base = make_fake_docker(self.rules_text, service_counts={'merchant/eatme': 0})

        def spy_docker(*args):
            if args[:3] == ('exec', 'grafana', 'curl') and args[-1].startswith('query='):
                queries_seen.append(args[-1][len('query='):])
            return base(*args)

        code, out = run_main(self.mod, spy_docker)
        self.assertEqual(code, 1, out)
        self.assertIn('RED: logs merchant/eatme (2h):', out)
        self.assertTrue(
            any('service_name="merchant"' in q and 'service_tenant_name="eatme"' in q for q in queries_seen),
            'expected Loki query scoped to eatme tenant; got: %r' % queries_seen,
        )

    def test_check2_loki_query_error_fails_never_ok(self):
        code, out = run_main(self.mod, make_fake_docker(self.rules_text, service_loki_rc={'global-noc': 7}))
        self.assertEqual(code, 1, out)
        self.assertIn('RED: logs global-noc (26h):', out)
        self.assertNotIn('logs global-noc (26h)            ok', out)

    # --- Check 3: live co-op public discovery signedRecord ---
    def test_check3_signed_record_missing_fails(self):
        for mode in ('missing', 'null', 'no_entries', 'no_signer'):
            with self.subTest(mode=mode):
                body = make_discovery_json(signed_record=mode)
                code, out = run_main(self.mod, make_fake_docker(self.rules_text, discovery_stdout=body))
                self.assertEqual(code, 1, out)
                self.assertIn('RED: coop signedRecord:', out)
                self.assertNotIn(FAKE_SIGNER_KEY, out)
                self.assertNotIn(FAKE_SIG_BYTES, out)

    def test_check3_signed_record_expired_fails(self):
        body = make_discovery_json(signed_record='valid', expires_delta_hours=-1)
        code, out = run_main(self.mod, make_fake_docker(self.rules_text, discovery_stdout=body))
        self.assertEqual(code, 1, out)
        self.assertIn('RED: coop signedRecord: signedRecord is expired', out)

    def test_check3_signed_record_seven_digit_csharp_timestamp_passes(self):
        body = make_discovery_json(signed_record='valid', expires_delta_hours=48, seven_digit_frac=True)
        code, out = run_main(self.mod, make_fake_docker(self.rules_text, discovery_stdout=body))
        self.assertEqual(code, 0, out)
        self.assertIn('coop signedRecord                ok', out)
        self.assertNotIn(FAKE_SIGNER_KEY, out)
        self.assertNotIn(FAKE_SIG_BYTES, out)

    def test_check3_unreachable_discovery_fails_never_ok(self):
        code, out = run_main(self.mod, make_fake_docker(self.rules_text, discovery_rc=6))
        self.assertEqual(code, 1, out)
        self.assertIn('RED: coop signedRecord: could not reach live co-op /api/discovery', out)
        self.assertNotIn('coop signedRecord                ok', out)

    # --- Check 4: watcher on osrm-mt-1 ---
    def test_check4_default_prints_not_checked_here_and_command(self):
        code, out = run_main(self.mod, make_fake_docker(self.rules_text))
        self.assertEqual(code, 0, out)
        self.assertIn('watcher (osrm-mt-1)', out)
        self.assertIn('not checked here', out)
        self.assertIn('sudo journalctl -t watch-observability', out)

    def test_check4_watcher_log_phone_and_chat_failures_fail(self):
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', delete=False) as fh:
            fh.write("Dec 25 04:00:00 osrm-mt-1 watch-observability[1]: the duty person's way answered 400\n")
            fh.write('Dec 25 04:00:00 osrm-mt-1 watch-observability[1]: webhook answered 503 %s %s\n' % (FAKE_WEBHOOK_URL, FAKE_PHONE))
            path = fh.name
        try:
            code, out = run_main(self.mod, make_fake_docker(self.rules_text), argv=['--watcher-log', path])
            self.assertEqual(code, 1, out)
            self.assertIn('RED: watcher (osrm-mt-1):', out)
            self.assertIn('phone', out)
            self.assertIn('chat', out)
            self.assertNotIn(FAKE_WEBHOOK_URL, out)
            self.assertNotIn(FAKE_PHONE, out)
        finally:
            os.unlink(path)

    def test_check4_watcher_log_clean_passes(self):
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', delete=False) as fh:
            fh.write('Dec 25 04:00:00 osrm-mt-1 watch-observability[1]: 2026-12-25T04:00:00Z OK status=200 fails=0 alerted=0 person=0\n')
            path = fh.name
        try:
            code, out = run_main(self.mod, make_fake_docker(self.rules_text), argv=['--watcher-log', path])
            self.assertEqual(code, 0, out)
            self.assertIn('watcher (osrm-mt-1)              ok', out)
        finally:
            os.unlink(path)

    def test_check4_watcher_log_unreadable_fails_never_ok(self):
        code, out = run_main(self.mod, make_fake_docker(self.rules_text), argv=['--watcher-log', '/nonexistent/watcher.log'])
        self.assertEqual(code, 1, out)
        self.assertIn('RED: watcher (osrm-mt-1): watcher log could not be read', out)
        self.assertNotIn('watcher (osrm-mt-1)              ok', out)

    # --- Check 5: redaction helper never leaks secrets or addresses ---
    def test_check5_redact_text_strips_urls_emails_tokens_and_numbers(self):
        raw = 'Post %s failed for %s token=%s call %s' % (FAKE_WEBHOOK_URL, FAKE_EMAIL, FAKE_PUSHOVER_TOKEN, FAKE_PHONE)
        cleaned = self.mod.redact_text(raw)
        for secret in (FAKE_WEBHOOK_URL, FAKE_EMAIL, FAKE_PUSHOVER_TOKEN, FAKE_PHONE):
            self.assertNotIn(secret, cleaned)

    # --- Mend 1 (Finding 1): non-finite / invalid numbers fail closed everywhere ---
    def test_mend1_loki_nan_and_inf_fail_never_ok(self):
        for bad_val in ('NaN', 'Inf', '-Inf', '-5'):
            with self.subTest(value=bad_val):
                code, out = run_main(
                    self.mod,
                    make_fake_docker(self.rules_text, service_raw_values={'global-noc': bad_val}),
                )
                self.assertEqual(code, 1, out)
                self.assertIn('RED: logs global-noc (26h):', out)
                self.assertNotIn('logs global-noc (26h)            ok', out)

    def test_mend1_prom_rule_nan_fails_never_ok(self):
        code, out = run_main(self.mod, make_fake_docker(self.rules_text, prom_value='NaN'))
        self.assertEqual(code, 1, out)
        self.assertIn('non-finite', out)
        self.assertNotIn('local-person-ordering-down       ok', out)

    # --- Mend 2 (Finding 2): ISO-8601 fractional seconds normalized for Python <3.11 everywhere ---
    def test_mend2_iso_fractional_seconds_all_lengths_normalize_for_py310(self):
        # Python 3.10 fromisoformat only accepts 0, 3, or 6 fractional digits and explicit [+-]HH:MM offset.
        py310_re = re.compile(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{6})?[+-]\d{2}:\d{2}$')
        cases = (
            ('2026-12-27T12:00:00.5Z', 500000),
            ('2026-12-27T12:00:00.12Z', 120000),
            ('2026-12-27T12:00:00.123Z', 123000),
            ('2026-12-27T12:00:00.1234Z', 123400),
            ('2026-12-27T12:00:00.12345Z', 123450),
            ('2026-12-27T12:00:00.123456Z', 123456),
            ('2026-12-27T12:00:00.1234567Z', 123456),
            ('2026-12-27T12:00:00.123456789Z', 123456),
            ('2026-12-27T14:00:00.5+02:00', 500000),
        )
        for ts, want_us in cases:
            with self.subTest(ts=ts):
                norm = self.mod.normalize_iso_utc(ts)
                self.assertIsNotNone(norm)
                self.assertRegex(norm, py310_re, 'not Python 3.10 fromisoformat-safe: %r' % (norm,))
                dt = self.mod.parse_iso_utc(ts)
                self.assertIsNotNone(dt)
                self.assertEqual(dt.hour, 12)
                self.assertEqual(dt.microsecond, want_us)
        # Docker StartedAt with 1-digit and 9-digit fractional seconds passes; zero StartedAt fails closed.
        code, out = run_main(self.mod, make_fake_docker(self.rules_text, started_at='2026-12-25T06:00:00.5Z'))
        self.assertEqual(code, 0, out)
        code, out = run_main(self.mod, make_fake_docker(self.rules_text, started_at='0001-01-01T00:00:00Z'))
        self.assertEqual(code, 1, out)
        self.assertIn('cannot tell whether Grafana loaded the rules file', out)

    # --- Mend 3 (Finding 3): redact JSON secrets, Bearer/Basic tokens, key strings, and invalid tenant ---
    def test_mend3_redact_json_secrets_and_bearer_tokens(self):
        samples = (
            ('{"token": "FAKE_SENDER_TOK", "user": "FAKE_USER_KEY"}', ('FAKE_SENDER_TOK', 'FAKE_USER_KEY')),
            ('{"apiToken":"FAKE_API_TOK"}', ('FAKE_API_TOK',)),
            ('Authorization: Bearer FAKE_BEARER_SECRET_XYZ', ('FAKE_BEARER_SECRET_XYZ',)),
            ('{"Authorization": "Bearer FAKE_JSON_BEARER_TOK"}', ('FAKE_JSON_BEARER_TOK',)),
            ('Authorization: Basic FAKE_BASIC_CRED_VAL', ('FAKE_BASIC_CRED_VAL',)),
            ('Bearer FAKE_BARE_BEARER_TOK', ('FAKE_BARE_BEARER_TOK',)),
            ('key error ' + FAKE_SIGNER_KEY, (FAKE_SIGNER_KEY,)),
        )
        for raw, secrets in samples:
            with self.subTest(raw=raw):
                cleaned = self.mod.redact_text(raw)
                for secret in secrets:
                    self.assertNotIn(secret, cleaned, 'leaked %r in %r' % (secret, cleaned))
        # An invalid tenant override containing a secret must never be echoed into stdout.
        code, out = run_main(
            self.mod,
            make_fake_docker(self.rules_text),
            argv=['--eatme-tenant', 'bad token=FAKE_TENANT_SECRET'],
        )
        self.assertEqual(code, 1, out)
        self.assertNotIn('FAKE_TENANT_SECRET', out)

    # --- Mend 4 (Finding 4): Grafana's other failed-notification log wordings ---
    def test_mend4_grafana_other_failed_notification_wordings(self):
        phone_log = (
            't=2026-12-25T10:05:00Z level=error logger=alertmanager '
            'msg="Failed to send alert notifications" err="local-duty-person-ring/pushover[0]: 400 Bad Request"\n'
        )
        code, out = run_main(self.mod, make_fake_docker(self.rules_text, grafana_logs=phone_log))
        self.assertEqual(code, 1, out)
        self.assertIn('RED: delivery phone:', out)
        self.assertNotIn('RED: delivery chat:', out)

        chat_log = (
            't=2026-12-25T10:06:00Z level=error logger=ngalert.notifier.alertmanager '
            'msg="Failed to send notification" err="local-platform-lead/webhook[0]: context deadline exceeded"\n'
        )
        code, out = run_main(self.mod, make_fake_docker(self.rules_text, grafana_logs=chat_log))
        self.assertEqual(code, 1, out)
        self.assertIn('RED: delivery chat:', out)
        self.assertNotIn('RED: delivery phone:', out)

        unclassified_log = (
            't=2026-12-25T10:07:00Z level=error logger=alertmanager '
            'msg="Failed to send alert notifications" err="transport error"\n'
        )
        code, out = run_main(self.mod, make_fake_docker(self.rules_text, grafana_logs=unclassified_log))
        self.assertEqual(code, 1, out)
        self.assertIn('RED: delivery other:', out)


# Switch-off proofs: remove one check at a time and prove its named test fails with AssertionError.
SWITCH_OFFS = [
    (
        'off-ten-rules-count',
        "TEN = 10\n",
        "TEN = 9\n",
        'test_nine_person_rules_fails_needs_ten',
    ),
    (
        'off-check1-delivery',
        "        dcounts = delivery_errors(log_text or '')\n",
        "        dcounts = {'phone': 0, 'chat': 0, 'unknown': 0}\n",
        'test_check1_failed_phone_delivery_fails_and_names_phone_only',
    ),
    (
        'off-check1-chat',
        "        if is_chat:\n            counts['chat'] += 1\n",
        "        if False and is_chat:\n            counts['chat'] += 1\n",
        'test_check1_failed_chat_webhook_fails_and_hides_secret_url',
    ),
    (
        'off-check2-service-logs',
        "        elif not (total > 0):\n            out.append((display_label, 'no prod log lines in the last %s' % window))\n",
        "        elif False and not (total > 0):\n            out.append((display_label, 'no prod log lines in the last %s' % window))\n",
        'test_check2_each_service_silent_fails',
    ),
    (
        'off-check2-eatme-tenant',
        "    ('logs merchant/eatme (2h)', 'merchant', 'eatme', '2h'),\n",
        "    ('logs merchant/eatme (2h)', 'merchant', None, '2h'),\n",
        'test_check2_eatme_tenant_is_queried_not_all_merchants',
    ),
    (
        'off-check3-coop-signed-record',
        "    coop_problem = check_coop_signed_record(url=a.discovery_url)\n",
        "    coop_problem = None\n",
        'test_check3_signed_record_missing_fails',
    ),
    (
        'off-check4-watcher-default',
        "    if not path:\n        return 'not checked here; run on osrm-mt-1: ' + WATCHER_CMD, []\n",
        "    if not path:\n        return 'ok', []\n",
        'test_check4_default_prints_not_checked_here_and_command',
    ),
    (
        'off-check4-watcher-log',
        "    counts = watcher_delivery_errors(text)\n",
        "    counts = {'phone': 0, 'chat': 0}\n",
        'test_check4_watcher_log_phone_and_chat_failures_fail',
    ),
    (
        'off-mend1-finite-number',
        "    return num if math.isfinite(num) else None\n",
        "    return num\n",
        'test_mend1_loki_nan_and_inf_fail_never_ok',
    ),
    (
        'off-mend1-prom-nan',
        "                        if not isinstance(val, list) or len(val) < 2 or parse_finite_number(val[1]) is None:\n",
        "                        if False:\n",
        'test_mend1_prom_rule_nan_fails_never_ok',
    ),
    (
        'off-mend2-iso-fractional',
        "    text = re.sub(r'\\.(\\d+)', lambda m: '.' + (m.group(1) + '000000')[:6], text, count=1)\n",
        "    text = re.sub(r'(\\.\\d{6})\\d+', r'\\1', text)\n",
        'test_mend2_iso_fractional_seconds_all_lengths_normalize_for_py310',
    ),
    (
        'off-mend3-json-and-bearer-redact',
        "    s = _KV_SECRET_RE.sub(lambda m: m.group(2) + '=[redacted]', s)\n    s = _AUTH_SCHEME_RE.sub(lambda m: m.group(1) + ' [redacted]', s)\n",
        "    s = re.sub(r'(?i)\\b(token|user|apikey|apitoken|secret|password|authorization)\\s*[:=]\\s*[^\\s,;\"]+', lambda m: m.group(1) + '=[redacted]', s)\n",
        'test_mend3_redact_json_secrets_and_bearer_tokens',
    ),
    (
        'off-mend4-grafana-other-wordings',
        "            or 'failed to send alert notifications' in low\n            or 'failed to send alert notification' in low\n            or 'failed to send notifications' in low\n            or 'failed to send notification' in low\n            or 'failed to send alert' in low\n",
        "",
        'test_mend4_grafana_other_failed_notification_wordings',
    ),
]


def run_switch_offs():
    with open(SCRIPT_PATH, 'r', encoding='utf-8') as fh:
        original = fh.read()
    failed = []
    with tempfile.TemporaryDirectory() as tmp:
        for name, old, new, test_name in SWITCH_OFFS:
            if original.count(old) != 1:
                print('NOT RUN %s: target snippet count=%d' % (name, original.count(old)))
                failed.append(name)
                continue
            mutant_path = os.path.join(tmp, name + '.py')
            with open(mutant_path, 'w', encoding='utf-8') as fh:
                fh.write(original.replace(old, new, 1))
            env = dict(os.environ, CHECK_UNDER_TEST=mutant_path)
            proc = subprocess.run(
                [sys.executable, __file__, 'MorningCheckTests.' + test_name],
                capture_output=True,
                text=True,
                env=env,
                timeout=30,
            )
            combined = proc.stdout + proc.stderr
            has_fail = '\nFAIL: ' in ('\n' + combined)
            has_error = '\nERROR: ' in ('\n' + combined)
            has_failed_only = bool(re.search(r'(?m)^FAILED \(failures=\d+\)$', combined))
            err_lines = [ln for ln in combined.splitlines() if ln.startswith('AssertionError:')]
            if proc.returncode == 1 and has_fail and not has_error and has_failed_only and err_lines:
                print('RED (proven) %-30s -> %s (%s)' % (name, test_name, err_lines[0][:120]))
            else:
                print('NOT PROVEN   %-30s -> rc=%d %s' % (name, proc.returncode, combined[-300:]))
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
