#!/usr/bin/env python3
"""Push SYNTHETIC Critical (Fatal) log lines into a Loki's OTLP endpoint, shaped like the lines of a service on
G1.Platform.Core 3.0.0-dev.7 or later: NO EventId_Id / EventId_Name, the code only in the message text as "NAME (code)".
One row per case in CASES; every text says "SYNTHETIC TEST t1220 <row>". Use it only against a THROWAWAY Loki
(ops/critical-alert-proof.sh): the live Grafana reads the real Loki, so a Fatal line pushed there pages a person.

usage: synthetic-critical-lines.py <loki base url> <env: dev|prod> [row ...]     (no rows = all)
       synthetic-critical-lines.py --expect                                      (the expected block and code per row, JSON)
"""
import json, sys, time, urllib.request

LO, HL, COOP, HUB, DSP, DSPCOOP = 'merchant-coop', 'merchant-coop', 'merchant-coop', 'merchant', 'dsp', 'dsp-coop'
# row: (service, version, scope_name, severity, text, old-Core EventId (id, name) or None, expect)
# expect: (block, code) | (block, None) = lands in the block of its class and says CODE MISSING | None = no alert at all
CASES = {
 'R1': (COOP, '3.0.0-dev.23', 'G1.Hub.Payments.Lines.MonthlyMinimumService', 'Fatal', 'SETTLEMENT_CARD_FEE_MODE_MISSING (7307): SYNTHETIC TEST t1220 R1: Settlement 00000000-0000-0000-0000-000000007307 has malformed card-fee mode metadata (TEST); holding it.', None, ('73xx', '7307')),
 'R2': (COOP, '3.0.0-dev.23', 'G1.Hub.Payments.Lines.MonthlyMinimumService', 'Fatal', 'SETTLEMENT_CARD_FEE_MODE_HOLD_FAILED (7308): SYNTHETIC TEST t1220 R2: Settlement 00000000-0000-0000-0000-000000007308: storing the card-fee mode hold failed; a person must act.', None, ('73xx', '7308')),
 'R3': (COOP, '3.0.0-dev.23', 'G1.Hub.Payments.Tasks.PayoutExecutionService', 'Fatal', 'PAYOUT_HELD (7306): SYNTHETIC TEST t1220 R3: Payout 00000000-0000-0000-0000-000000007306 was held after a final gateway refusal (TEST), but the alert sink failed.', None, ('73xx', '7306')),
 'R4': (COOP, '3.0.0-dev.23', 'G1.Hub.Payments.Tasks.PayoutExecutionService', 'Fatal', 'PAYOUT_REVERSED (7305): SYNTHETIC TEST t1220 R4: Payout 00000000-0000-0000-0000-000000007305 was reversed (TEST), but the claiming of the alert failed.', None, ('73xx', '7305')),
 'R5': (COOP, '3.0.0-dev.24', 'G1.Merchant.Coop.Services.Erasure.CoopCustomerErasureService', 'Fatal', 'COOP_ERASURE_ORDER_WRITE_FAILED (7530): SYNTHETIC TEST t1220 R5: Customer erase stopped: order 00000000-0000-0000-0000-000000007530 erase failed with a non-transient store error; a person must look.', None, ('75xx', '7530')),
 'R6': (COOP, '3.0.0-dev.24', 'G1.Merchant.Coop.Services.Erasure.CoopCustomerErasureService', 'Fatal', 'SYNTHETIC TEST t1220 R6: Customer erase stopped: order 00000000-0000-0000-0000-000000007530 erase failed with a non-transient store error; a person must look (COOP_ERASURE_ORDER_WRITE_FAILED)', None, ('75xx', None)),
 'B74': ('global-noc', '3.0.0-dev.14', 'G1.Payments.Records.LoggingNocMoneyAlerts', 'Fatal', 'NOC_BOOKS_GAP (7403): SYNTHETIC TEST t1220 B74: Books check stripe:TEST (TEST): 0 gap(s) between Stripe and the NOC\'s book', None, ('74xx', '7403')),
 'B75': (COOP, '3.0.0-dev.23', 'G1.Merchant.Coop.Services.Payments.LoggingCoopMoneyAlerts', 'Fatal', 'COOP_DISCOVERY_SIGNING_FAILED (7510): SYNTHETIC TEST t1220 B75: Discovery signing failed (TEST).', None, ('75xx', '7510')),
 'B76': (HUB, '3.0.0-dev.16', 'G1.Merchant.Hub.Domains.Payments.Services.PendingPaymentCheckGuard', 'Fatal', 'HUB_PENDING_PAYMENT_UNRESOLVED (7603): SYNTHETIC TEST t1220 B76: Order 00000000-0000-0000-0000-000000007603: payment status still unresolved (TEST)', None, ('76xx', '7603')),
 'B77': (DSP, '3.0.0-dev.17', 'G1.Dsp.Domains.Offers.Contracts.LoggingDispatchAlerts', 'Fatal', 'DSP_ORDER_REOFFER_CAP_REACHED (7708): SYNTHETIC TEST t1220 B77: DSP automatic re-offer stopped: order 00000000-0000-0000-0000-000000007708 (TEST)', None, ('77xx', '7708')),
 'B710': (DSP, '3.0.0-dev.25', 'G1.Dsp.Domains.Orders.Contracts.LoggingDspOrderWebhookAlerts', 'Fatal', 'DSP_ORDER_WEBHOOK_OVERDUE (7710): SYNTHETIC TEST t1220 B710: order 00000000-0000-0000-0000-000000007710 order-state webhook not acknowledged by the Hub for 16 min (TEST)', None, ('77xx', '7710')),
 'C1': (COOP, '3.0.0-dev.23', 'G1.Merchant.Coop.Services.Documents.MerchantCoopDocumentService', 'Fatal', 'SETTLEMENT_CARD_FEE_MODE_MISSING (7307): SYNTHETIC TEST t1220 C1: this class logs 7307 (73xx) ...', None, ('73xx', '7307')),
 'C2': (COOP, '3.0.0-dev.23', 'G1.Merchant.Coop.Services.Documents.MerchantCoopDocumentService', 'Fatal', 'COOP_PAYOUT_STATEMENT_FAILED (7515): SYNTHETIC TEST t1220 C2: ... and 7515 (75xx), so its code decides the block.', None, ('75xx', '7515')),
 'U1': (HUB, '3.0.0-dev.16', 'G1.Some.New.Alerts.NotInAnyList', 'Fatal', 'NOC_ERASURE_STRIPE_CUSTOMER_SCRUB_FAILED (7412): SYNTHETIC TEST t1220 U1: a class no rule knows, but its text carries a code', None, ('74xx', '7412')),
 'M1': (COOP, '3.0.0-dev.23', 'G1.Hub.Payments.Lines.MonthlyMinimumService', 'Fatal', 'SYNTHETIC TEST t1220 M1: Settlement 00000000-0000-0000-0000-000000007307 has malformed card-fee mode metadata (TEST). Holding settlement; a person must fix it.', None, ('73xx', None)),
 'M2': (COOP, '3.0.0-dev.23', 'G1.Hub.Payments.Tasks.PayoutExecutionService', 'Fatal', 'SYNTHETIC TEST t1220 M2: Payout 00000000-0000-0000-0000-000000007306 of TEST is held after a final gateway refusal (TEST), but claiming the hold alert failed; the sweep will retry.', None, ('73xx', None)),
 'M3': (DSP, '3.0.0-dev.17', 'G1.Dsp.Domains.Documents.LoggingDspReceiptAlerts', 'Fatal', 'SYNTHETIC TEST t1220 M3: DSP delivery receipt issuance failed after 3 attempts for order 00000000-0000-0000-0000-000000007709 (TEST). Manual review required.', None, ('77xx', None)),
 'O1': (COOP, '3.0.0-dev.14', 'G1.Hub.Payments.Splits.LoggingSettlementAlerts', 'Fatal', 'SYNTHETIC TEST t1220 O1: older Core: EventId_Id and EventId_Name still arrive and the text has no code (TEST)', (7301, 'SETTLEMENT_SPLIT_ABANDONED'), ('73xx', '7301')),
 'X1': (COOP, '3.0.0-dev.23', 'G1.Hub.Payments.Splits.LoggingSettlementAlerts', 'Fatal', 'COOP_REFUND_ASK_REFUSED (7506): SYNTHETIC TEST t1220 X1: a class of the 73xx list logs a 75xx code: the code decides, so this goes to 75xx and only there', None, ('75xx', '7506')),
 'X2': (COOP, '3.0.0-dev.23', 'G1.Hub.Payments.Lines.MonthlyMinimumService', 'Fatal', 'SETTLEMENT_CARD_FEE_MODE_MISSING (7307): SYNTHETIC TEST t1220 X2: two pairs in one text, the first one counts: see also NOC_BOOKS_GAP (7403)', None, ('73xx', '7307')),
 'X3': (COOP, '3.0.0-dev.23', 'G1.Hub.Payments.Lines.MonthlyMinimumService', 'Fatal', 'SYNTHETIC TEST t1220 X3: ' + 'a long text before the code, ' * 8 + 'then PAYOUT_HELD (7306): the code is found far into the line', None, ('73xx', '7306')),
 'N1': ('global-noc', '3.0.0-dev.14', 'G1.Payments.Services.Payouts.PayoutExecutionService', 'Fatal', 'SYNTHETIC TEST t1220 N1: the NOC has a class of the same name as HL\'s PayoutExecutionService; no code, so it must go to "other"', None, ('other', None)),
 'N2': (DSP, '3.0.0-dev.17', 'G1.Dsp.Domains.Orders.Services.SomeOtherService', 'Fatal', 'SYNTHETIC TEST t1220 N2: a Fatal line from a class the rules do not know, no code', None, ('other', None)),
 'N3': (HUB, '3.0.0-dev.16', 'Some.Other.Unknown.Logger', 'Fatal', 'SOME_OTHER_THING (9999): SYNTHETIC TEST t1220 N3: a code outside 73xx-79xx from an unknown class', None, ('other', None)),
 'B78': (DSPCOOP, '3.0.0-dev.1', 'G1.Dsp.Coop.Services.SomeFutureService', 'Fatal', 'DSPCOOP_FUTURE_ALERT (7800): SYNTHETIC TEST t1220 B78: Dsp.Coop 78xx code shows code and name in other (TEST)', None, ('other', '7800')),
 'C790': (DSPCOOP, '3.0.0-dev.1', 'G1.DataBase.Services.DatabaseMigrationHostedService', 'Fatal', 'CORE_DB_MIGRATION_FAILED (7900): SYNTHETIC TEST t1220 C790: Database migration failed (TEST). Application will exit.', None, ('other', '7900')),
 'C791': (DSPCOOP, '3.0.0-dev.1', 'G1.DataBase.Services.DatabaseMigrationHostedService', 'Fatal', 'CORE_DB_INIT_FAILED (7901): SYNTHETIC TEST t1220 C791: Critical error during database initialization (TEST). Application will exit.', None, ('other', '7901')),
 'C792': (DSPCOOP, '3.0.0-dev.1', 'G1.Api.Common.Signatures.Validators.Rfc9421RequestSignatureValidator', 'Fatal', 'CORE_SIGNING_STORE_CONFIG_FAULT (7902): SYNTHETIC TEST t1220 C792: Signing store configuration fault during startup (TEST); refusing the request with 500', None, ('other', '7902')),
 'C793': (DSPCOOP, '3.0.0-dev.1', 'G1.Api.Common.Authentication.OIDC.Zitadels.ZitadelUserDbTokenValidationProcessor', 'Fatal', 'CORE_USER_DB_STORE_CONFIG_FAULT (7903): SYNTHETIC TEST t1220 C793: User DB store configuration fault during auth (TEST); refusing the request with 500', None, ('other', '7903')),
 'D795': (DSPCOOP, '3.0.0-dev.1', 'G1.Dsp.Coop.Signatures.DspCoopRequestSignatureValidator', 'Fatal', 'DSPCOOP_SIGNING_STORE_FAULT (7950): SYNTHETIC TEST t1220 D795: Signing store fault in Dsp.Coop (TEST)', None, ('other', '7950')),
 'D796': (DSPCOOP, '3.0.0-dev.1', 'G1.Dsp.Coop.Services.SomeCoopService', 'Fatal', 'DSPCOOP_RESERVED_END_FAULT (7969): SYNTHETIC TEST t1220 D796: Upper edge of Dsp.Coop 7950-7969 block (TEST)', None, ('other', '7969')),
 'X4': (COOP, '3.0.0-dev.23', 'G1.Hub.Payments.Splits.LoggingSettlementAlerts', 'Fatal', 'CORE_DB_MIGRATION_FAILED (7900): SYNTHETIC TEST t1220 X4: a class of the 73xx list logs a 79xx code: the code decides, so this goes to other and only there', None, ('other', '7900')),
 'N4': (COOP, '3.0.0-dev.23', 'G1.Hub.Payments.Tasks.PayoutExecutionService', 'Error', 'PAYOUT_HELD (7306): SYNTHETIC TEST t1220 N4: an Error-level line with a code is not Critical: no alert', None, None),
 'P1': (COOP, '3.0.0-dev.23', 'G1.Hub.Payments.Lines.MonthlyMinimumService', 'Fatal', 'SETTLEMENT_CARD_FEE_MODE_MISSING (7307): SYNTHETIC TEST t1220 P1: a prod-environment line takes the live route (no env=test label)', None, ('73xx', '7307')),
 'D1': (COOP, '3.0.0-dev.23', 'G1.Hub.Payments.Lines.MonthlyMinimumService', 'Fatal', 'SETTLEMENT_CARD_FEE_MODE_HOLD_FAILED (7308): SYNTHETIC TEST t1220 D1: the same line twice with two thread numbers is ONE alert', None, ('73xx', '7308')),
}
THREADS = {'D1': (7, 12)}
ENV = {'P1': 'prod'}   # every other row is pushed with the environment given on the command line (dev)

def attr(k, v): return {'key': k, 'value': {'stringValue': str(v)}}

def push(base, env, row):
    svc, ver, scope, sev, text, eid, _ = CASES[row]
    env = ENV.get(row, env)
    for th in THREADS.get(row, (7,)):
        body_text = text if svc == DSP else f'({th:>2}) {text}'   # LoggerHelper puts the thread number in front; DSP logs through ILogger directly
        ts = str(time.time_ns())
        attrs = [attr('scope_name', scope), attr('message_template_text', body_text), attr('log_ts_nano', ts)]
        if eid: attrs += [attr('EventId_Id', eid[0]), attr('EventId_Name', eid[1])]
        if svc == DSP: attrs.append(attr('service_tenant_name', 't1220-synthetic'))
        rec = {'timeUnixNano': ts, 'observedTimeUnixNano': ts, 'severityNumber': 21 if sev == 'Fatal' else 17, 'severityText': sev,
               'body': {'stringValue': body_text}, 'attributes': attrs}
        res = [attr('service.name', svc), attr('deployment.environment.name', env), attr('service.namespace', 'internal'), attr('service.version', ver)]
        body = {'resourceLogs': [{'resource': {'attributes': res}, 'scopeLogs': [{'scope': {'name': scope}, 'logRecords': [rec]}]}]}
        req = urllib.request.Request(base.rstrip('/') + '/otlp/v1/logs', data=json.dumps(body).encode(), headers={'Content-Type': 'application/json'})
        try: print(row, th, urllib.request.urlopen(req, timeout=10).status)
        except Exception as e: print(row, th, 'ERR', getattr(e, 'code', e), getattr(e, 'read', lambda: b'')()[:200]); sys.exit(1)

if __name__ == '__main__':
    if sys.argv[1:] == ['--expect']:
        print(json.dumps({r: c[6] for r, c in CASES.items()})); sys.exit()
    base, env, rows = sys.argv[1], sys.argv[2], sys.argv[3:] or list(CASES)
    if env not in ('dev', 'prod'): sys.exit('env must be dev or prod')
    for r in rows: push(base, env, r)
