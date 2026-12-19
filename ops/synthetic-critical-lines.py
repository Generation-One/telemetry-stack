# Push ONE obviously-synthetic Fatal line per scope straight into Loki's OTLP endpoint, shaped like the real ones
# (service_name, deployment_environment_name, scope_name, severity_text=Fatal, EventId_* where the real service sends them).
# Everything carries service_tenant_name "t1219-synthetic" or message "SYNTHETIC TEST", so a person can tell. usage: synth.py <env dev|prod> <id...>
import json, sys, time, urllib.request
CASES = {
 7301: ('merchant-coop', 'G1.Hub.Payments.Splits.LoggingSettlementAlerts', 'SETTLEMENT_SPLIT_ABANDONED', 'SYNTHETIC TEST t1219: Settlement 00000000-0000-0000-0000-000000007301: stopped asking https://example.invalid for its split (TEST)'),
 7403: ('global-noc', 'G1.Payments.Records.LoggingNocMoneyAlerts', 'NOC_BOOKS_GAP', 'SYNTHETIC TEST t1219: Books check stripe:TEST (TEST): 0 gap(s) between Stripe and the NOC\'s book'),
 7510: ('merchant-coop', 'G1.Merchant.Coop.Services.Payments.LoggingCoopMoneyAlerts', 'COOP_DISCOVERY_SIGNING_FAILED', 'SYNTHETIC TEST t1219: Discovery signing failed (TEST).'),
 7601: ('merchant', 'G1.Merchant.Hub.Domains.MerchantCoop.Services.LoggingHubCoopNoticeAlerts', 'HUB_COOP_ORDER_NOTICE_FAILING', 'SYNTHETIC TEST t1219: Order 00000000-0000-0000-0000-000000007601: co-op order notice has been failing (TEST)'),
 7603: ('merchant', 'G1.Merchant.Hub.Domains.Payments.Services.PendingPaymentCheckGuard', 'HUB_PENDING_PAYMENT_UNRESOLVED', 'SYNTHETIC TEST t1219: Order 00000000-0000-0000-0000-000000007603: payment status still unresolved (TEST)'),
 7704: ('dsp', 'G1.Dsp.Domains.Dispatch.Providers.Pricing.LoggingPlatformPricingAlerts', None, 'SYNTHETIC TEST t1219: DSP platform fee is not charged at launch (TEST)'),
 7707: ('dsp', 'G1.Dsp.Domains.Documents.LoggingDspRefundAlerts', None, 'SYNTHETIC TEST t1219: DSP credit note issuance failed: order 00000000-0000-0000-0000-000000007707 (TEST)'),
 7708: ('dsp', 'G1.Dsp.Domains.Offers.Contracts.LoggingDispatchAlerts', None, 'SYNTHETIC TEST t1219: DSP automatic re-offer stopped: order 00000000-0000-0000-0000-000000007708 (TEST)'),
 7307: ('merchant-coop', 'G1.Merchant.Coop.Services.Documents.MerchantCoopDocumentService', 'SETTLEMENT_CARD_FEE_MODE_MISSING', 'SYNTHETIC TEST t1219: Settlement 00000000-0000-0000-0000-000000007307 has malformed card-fee mode metadata (TEST)'),
 7306: ('merchant-coop', 'G1.Hub.Payments.Tasks.PayoutExecutionService', 'PAYOUT_HELD', 'SYNTHETIC TEST t1219: Payout 00000000-0000-0000-0000-000000007306 was held after a final gateway refusal (TEST), but the alert sink failed.'),
 7701: ('dsp', 'G1.Dsp.Domains.Dispatch.Providers.Pricing.PlatformPriceProvider', None, 'SYNTHETIC TEST t1219: DSP pricing and ordering stopped: stored platformPricing is invalid (TEST)'),
 7799: ('dsp', 'G1.Dsp.Domains.Orders.Services.SomeOtherService', None, 'SYNTHETIC TEST t1219: a DSP Fatal line from a class the rules do not know'),
 9999: ('merchant', 'Some.Other.Unknown.Logger', None, 'SYNTHETIC TEST t1219: a Fatal line from a class the rules do not know'),
}
env = sys.argv[1]; ids = [int(x) for x in sys.argv[2:]] or list(CASES)
def attr(k, v): return {'key': k, 'value': {'stringValue': str(v)}}
for i in ids:
    svc, scope, name, msg = CASES[i]; ts = str(time.time_ns())
    rec = {'timeUnixNano': ts, 'observedTimeUnixNano': ts, 'severityNumber': 21, 'severityText': 'Fatal',
           'body': {'stringValue': '(7) ' + msg}, 'attributes': [attr('scope_name', scope), attr('message_template_text', '(7) ' + msg), attr('log_ts_nano', ts)] + ([attr('EventId_Id', i), attr('EventId_Name', name)] if name else []) + ([attr('service_tenant_name', 't1219-synthetic')] if svc == 'dsp' else [])}
    body = {'resourceLogs': [{'resource': {'attributes': [attr('service.name', svc), attr('deployment.environment.name', env), attr('service.namespace', 'internal')]}, 'scopeLogs': [{'scope': {'name': scope}, 'logRecords': [rec]}]}]}
    r = urllib.request.Request('http://LOKI_HOST:3100/otlp/v1/logs', data=json.dumps(body).encode(), headers={'Content-Type': 'application/json'})
    try: print(i, urllib.request.urlopen(r, timeout=10).status)
    except Exception as e: print(i, 'ERR', getattr(e, 'code', e), getattr(e, 'read', lambda: b'')()[:200])
