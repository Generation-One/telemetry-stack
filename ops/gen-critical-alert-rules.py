# Generates grafana/provisioning/alerting/local-critical-log-alerts.yaml (T-1219). usage: python3 ops/gen-critical-alert-rules.py grafana/provisioning/alerting/local-critical-log-alerts.yaml
# Each block matches the logging classes of its alert sink OR any Fatal line whose EventId_Id attribute is in the block
# (NOC, Co-op, Hub and settlement lines carry it, including the fallback loggers that bypass the sink); DSP lines carry no
# EventId, so the two DSP fallback classes are named. The catch-all takes any Fatal line that matches neither.
import sys
BLOCKS = [
 ('73xx', 'Settlement and payout alerts (G1.Hub.Libraries, running inside the Merchant Co-op)', '7301-7307', 'LoggingSettlementAlerts', '73..'),
 ('74xx', 'NOC money alerts (Global NOC)', '7401-7409, 7411, 7412', 'LoggingNocMoneyAlerts', '74..'),
 ('75xx', 'Merchant Co-op money alerts', '7501-7507, 7509, 7510, 7513-7518', 'LoggingCoopMoneyAlerts', '75..'),
 ('76xx', 'Merchant Hub alerts (co-op order notice, pending payment)', '7601, 7603, 7604', 'LoggingHubCoopNoticeAlerts|PendingPaymentCheckGuard', '76..'),
 ('77xx', 'DSP operator alerts (platform pricing, refund credit notes, re-offer cap)', '7701-7708', 'LoggingPlatformPricingAlerts|LoggingDspRefundAlerts|LoggingDispatchAlerts|PlatformPriceProvider|DspDocumentService', '77..'),
]
ALL_SCOPES = '|'.join(b[3] for b in BLOCKS)
LBL = 'service_name, deployment_environment_name, service_tenant_name, scope_name, event, EventId_Id, EventId_Name'
def q(filt):
    return ('label_replace(sum by (' + LBL + ') (count_over_time({service_name=~".+"} | severity_text="Fatal" | ' + filt + ' '
            '| label_format event=`{{ substr 0 140 (regexReplaceAll "^\\\\(\\\\s*\\\\d+\\\\)\\\\s*" __line__ "") }}` [5m])), '
            '"env", "test", "deployment_environment_name", "dev")')
def rule(uid, title, block, desc, filt):
    return f"""      - uid: {uid}
        title: {title}
        condition: C
        data:
          - refId: A
            relativeTimeRange: {{ from: 300, to: 0 }}
            datasourceUid: P8E80F9AEF21F6940
            model:
              refId: A
              datasource: {{ type: loki, uid: P8E80F9AEF21F6940 }}
              queryType: instant
              editorMode: code
              expr: '{q(filt)}'
          - refId: B
            datasourceUid: __expr__
            model:
              refId: B
              type: reduce
              expression: A
              reducer: last
          - refId: C
            datasourceUid: __expr__
            model:
              refId: C
              type: threshold
              expression: B
              conditions:
                - evaluator: {{ type: gt, params: [0] }}
        # Fires at once: the line itself is the event (the services raise each alert once). The 5 minute window keeps it
        # firing for 5 minutes, then it clears. Best effort: see README "Critical log alerts" for what it cannot promise.
        for: 0s
        # No matching line is the normal state, not a fault. Loki unreachable or the query failing is a fault.
        noDataState: OK
        execErrState: Alerting
        labels:
          team: local-platform
          severity: critical
          block: "{block}"
        annotations:
          summary: 'CRITICAL {block}: {{{{ $labels.service_name }}}} ({{{{ $labels.deployment_environment_name }}}}{{{{ if $labels.service_tenant_name }}}} / {{{{ $labels.service_tenant_name }}}}{{{{ end }}}}): {{{{ if $labels.EventId_Id }}}}{{{{ $labels.EventId_Id }}}} {{{{ $labels.EventId_Name }}}} - {{{{ end }}}}{{{{ $labels.event }}}}'
          description: '{desc} The line is in Loki under scope {{{{ $labels.scope_name }}}} (Grafana Explore: {{service_name="{{{{ $labels.service_name }}}}"}} | severity_text="Fatal"). The EventId is shown when the service exports it (NOC, Co-op, Hub and settlement lines do; DSP lines do not yet), otherwise read the text. This alert clears itself after 5 minutes: that does NOT mean the problem is fixed.'
        isPaused: false
"""
out = ["""# Critical log alerts (T-1219, Dec 2026): every Critical line written by Local's services that reaches Loki
# reaches Grafana's route, so a person is told. The services log each money or dispatch alert once at Critical with a
# fixed EventId (73xx settlement and payout, 74xx NOC, 75xx Merchant Co-op, 76xx Merchant Hub, 77xx DSP). OTLP puts
# Critical into Loki as severity_text="Fatal". NOC, Co-op, Hub and settlement lines also carry EventId_Id and EventId_Name;
# DSP lines do not (checked 19 Dec). So each block matches its alert-sink class (scope_name) OR any line whose EventId_Id
# is in the block (that catches the fallback loggers that bypass the sink, e.g. MerchantCoopDocumentService and
# PayoutExecutionService), and the two DSP fallback classes are named (PlatformPriceProvider, DspDocumentService).
#
# - One rule per block; the sixth catches any other Fatal line, so nothing Critical that reaches Loki goes unseen.
# - Fires at once for 5 minutes per distinct line (the text with its thread number removed and cut at 140 characters),
#   then clears itself. A "resolved" message means the line left the 5 minute window, NOT that the problem is fixed.
# - Dev servers (deployment_environment_name="dev") get env=test, so they take the test-box route: same contact point,
#   repeat once a day. Any other environment carries no env label and takes the live route (4-hourly).
# - Provisioned from file: read-only in Grafana's UI; change it here and restart Grafana only.
apiVersion: 1
groups:
  - orgId: 1
    name: local-critical-logs
    folder: Local live alerts
    interval: 1m
    rules:"""]
for blk, what, ids, scopes, eid in BLOCKS:
    out.append(rule('local-critical-' + blk, f'Local Critical alert {blk}', blk, f'{what}: EventIds {ids}.', f'(scope_name=~".*({scopes})" or EventId_Id=~"{eid}")'))
out.append(rule('local-critical-other', 'Local Critical log line outside 73xx-77xx', 'other',
  'Any other line a Local service wrote at Critical (Fatal), outside the five alert blocks: an unhandled error, or an alert class this rule file does not know yet.',
  f'scope_name!~".*({ALL_SCOPES})" and EventId_Id!~"7[3-7].."'))
open(sys.argv[1], 'w').write('\n'.join(out))
import yaml; d = yaml.safe_load(open(sys.argv[1])); print(len(d['groups'][0]['rules']), 'rules; parses')
print(d['groups'][0]['rules'][4]['data'][0]['model']['expr'][:420])
print(d['groups'][0]['rules'][5]['data'][0]['model']['expr'][-260:])
