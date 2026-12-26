# Generates grafana/provisioning/alerting/local-critical-log-alerts.yaml (T-1219, reworked in T-1220).
# usage: python3 ops/gen-critical-alert-rules.py grafana/provisioning/alerting/local-critical-log-alerts.yaml
#        python3 ops/gen-critical-alert-rules.py --check <that file>   (writes nothing; exit 1 if the file differs)
#
# WHERE THE CODE COMES FROM (T-1220). A rule cannot rely on EventId_Id / EventId_Name arriving: some services send them, some do not.
# Seen (22 Dec, T-1222): the dev1 Merchant Co-op on Platform.Core 3.0.0-dev.14 still sends them on its 7301 line, with no
# NAME (code) in the text; no line from a service on Core dev.7 to dev.10 was seen with them (DSP lines, T-1220). Each rule reads
# the alert code from the message TEXT, in the form "CLOSED_EVENT_NAME (7308)" (anywhere in the line), and falls back to
# EventId_Id for a service still on an older Core. The block of a line is decided by its code: 73.. to 77.. go to their
# block rule; 78.. and 79.. (Dsp.Coop 78xx and 7950-7969, Platform.Core 7900-7919) go to the sixth ("other") rule with
# their code and name shown. A line with no 73xx-79xx code goes to the block of its logging CLASS (scope_name) and says
# CODE MISSING; anything else Critical is caught by the sixth rule. ops/sweep-critical-alert-texts.py lists 73xx-77xx calls.
import sys

# HOW LONG a line keeps its alert open (minutes), by code (T-1223, 23 Dec 2026). A code whose service repeats the line while
# the state holds needs a window longer than the repeat, so the alert stays one open alert until the state clears.
# Read at G1.Dsp 3.0.0-dev.21: 7701-7707 and 7709 repeat hourly; 7708 every 5 minutes. 7713 (no courier to ask, G1.Dsp
# PR #88, T-1224) repeats every 5 to 6 minutes. 7710 (order-state webhook) repeats
# hourly on G1.Dsp main (not in a tagged build yet), but its text carries the age in minutes and the attempt count before
# character 140, so each repeat is a new alert: a longer window would only stack copies, and it keeps 5 minutes. Every
# other code, and a line with no code, keeps 5 minutes too.
WINDOWS = {'77xx': [('770[1-7]|7709', 90), ('7708|7713', 12)]}
DEFAULT_WINDOW = 5

# (block, what, EventId range, classes, code pattern). A class is matched as the END of scope_name, so a bare class name also
# matches in any namespace; where two services have a class of the same name, the class is written with its namespace.
BLOCKS = [
 ('73xx', 'Settlement and payout alerts (G1.Hub.Libraries, running inside the Merchant Co-op)', '73xx',
  ['LoggingSettlementAlerts', 'G1.Hub.Payments.Lines.MonthlyMinimumService', 'G1.Hub.Payments.Tasks.PayoutExecutionService',
   'G1.Merchant.Coop.Services.Payments.RefundProcessor'], '73..'),
 ('74xx', 'NOC money alerts (Global NOC)', '74xx', ['LoggingNocMoneyAlerts'], '74..'),
 ('75xx', 'Merchant Co-op money alerts', '75xx',
  ['LoggingCoopMoneyAlerts', 'G1.Merchant.Coop.Services.Erasure.CoopCustomerErasureService',
   'G1.Merchant.Coop.Web.Services.MongoReplicaSetStartupCheck'], '75..'),
 ('76xx', 'Merchant Hub alerts (co-op order notice, pending payment, documents, erasure relay)', '76xx',
  ['LoggingHubCoopNoticeAlerts', 'PendingPaymentCheckGuard', 'CoopOrderNotificationWorker', 'LoggingHubErasureAlerts',
   'G1.Merchant.Hub.Domains.Documents.RestaurantDocumentService'], '76..'),
 ('77xx', 'DSP operator alerts (platform pricing, refund credit notes, receipts, re-offer cap, no courier to ask, order-state webhook)', '77xx',
  ['LoggingPlatformPricingAlerts', 'LoggingDspRefundAlerts', 'LoggingDispatchAlerts', 'LoggingDspReceiptAlerts',
   'LoggingDspOrderWebhookAlerts',
   'G1.Dsp.Domains.Dispatch.Providers.Pricing.PlatformPriceProvider', 'G1.Dsp.Domains.Documents.DspDocumentService'], '77..'),
]
ALL_SCOPES = '|'.join('|'.join(b[3]) for b in BLOCKS)

# Stage 1: read "NAME (code)" out of the text (a line without it passes unchanged, with no error).
RX = r'regexp `(?P<rx_name>[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+) \((?P<rx_code>7[3-9]\d\d)\)`'
# Stage 2: the code and name come from the text, else from EventId_* (older Core); event = the line without its thread number
# "(7) " and without a leading "NAME (code): ", cut at 140 characters (the dedupe key).
LF = ('label_format alert_code=`{{ if .rx_code }}{{ .rx_code }}{{ else }}{{ .EventId_Id }}{{ end }}`, '
      'alert_name=`{{ if .rx_name }}{{ .rx_name }}{{ else }}{{ .EventId_Name }}{{ end }}`, '
      'event=`{{ substr 0 140 (regexReplaceAll "^[A-Z][A-Z0-9]*(_[A-Z0-9]+)+ \\\\(7[3-9]\\\\d\\\\d\\\\):?\\\\s*" '
      '(regexReplaceAll "^\\\\(\\\\s*\\\\d+\\\\)\\\\s*" __line__ "") "") }}`')
LBL = 'service_name, deployment_environment_name, service_tenant_name, scope_name, event, alert_code, alert_name'

def count(filt, minutes):
    return ('sum by (' + LBL + ') (count_over_time({service_name=~".+"} | severity_text="Fatal" | ' + RX + ' | ' + LF +
            ' | ' + filt + ' [%dm]))' % minutes)

def q(filt, windows=()):
    # One count per window, joined with "or". The codes of the windows are disjoint, so no series appears twice.
    parts = [count(filt + ' | alert_code=~"' + codes + '"', m) for codes, m in windows]
    rest = filt + (' | alert_code!~"' + '|'.join(c for c, _ in windows) + '"' if windows else '')
    parts.append(count(rest, DEFAULT_WINDOW))
    return 'label_replace(' + ' or '.join(parts) + ', "env", "test", "deployment_environment_name", "dev")'

def rule(uid, title, block, desc, filt):
    windows = WINDOWS.get(block, [])
    longest = max([DEFAULT_WINDOW] + [m for _, m in windows])
    clears = 'after %d minutes' % DEFAULT_WINDOW
    if windows:
        clears = ', '.join('after %d minutes (codes %s)' % (m, c.replace('|', ', ').replace('770[1-7]', '7701-7707')) for c, m in windows) + ', otherwise ' + clears
    return f"""      - uid: {uid}
        title: {title}
        condition: C
        data:
          - refId: A
            relativeTimeRange: {{ from: {longest * 60}, to: 0 }}
            datasourceUid: P8E80F9AEF21F6940
            model:
              refId: A
              datasource: {{ type: loki, uid: P8E80F9AEF21F6940 }}
              queryType: instant
              editorMode: code
              expr: '{q(filt, windows)}'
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
        # Fires at once: the line itself is the event. The window in the query keeps it firing that long after the last
        # line, then it clears. Best effort: see README "Critical log alerts" for what it cannot promise.
        for: 0s
        # No matching line is the normal state, not a fault. Loki unreachable or the query failing is a fault.
        noDataState: OK
        execErrState: Alerting
        labels:
          team: local-platform
          severity: critical
          block: "{block}"
        annotations:
          summary: 'CRITICAL {block}: {{{{ $labels.service_name }}}} ({{{{ $labels.deployment_environment_name }}}}{{{{ if $labels.service_tenant_name }}}} / {{{{ $labels.service_tenant_name }}}}{{{{ end }}}}): {{{{ if $labels.alert_code }}}}{{{{ $labels.alert_code }}}}{{{{ if $labels.alert_name }}}} {{{{ $labels.alert_name }}}}{{{{ end }}}}{{{{ else }}}}CODE MISSING{{{{ end }}}} - {{{{ $labels.event }}}}'
          description: '{desc} The line is in Loki under scope {{{{ $labels.scope_name }}}} (Grafana Explore: {{service_name="{{{{ $labels.service_name }}}}"}} | severity_text="Fatal"). The code is read from the message text ("NAME (code)") or, on an older Core, from EventId_Id. CODE MISSING means the service did not put its code in the text: the block comes from the logging class, so read the line. This alert clears itself {clears} without a new line: that does NOT mean the problem is fixed.'
        isPaused: false
"""

def classes_re(cs):
    return '.*(' + '|'.join(c.replace('.', '\\\\.') for c in cs) + ')'

out = ["""# Critical log alerts (T-1219, Dec 2026; reworked in T-1220 for Core 3.0.0-dev.7 and later): every Critical line written by
# Local's services that reaches Loki reaches Grafana's route, so a person is told. The services log each money or dispatch
# alert once at Critical with a fixed EventId (73xx settlement and payout, 74xx NOC, 75xx Merchant Co-op, 76xx Merchant Hub,
# 77xx DSP). OTLP puts Critical into Loki as severity_text="Fatal".
#
# THE CODE IS READ FROM THE MESSAGE TEXT. A service may not send EventId_Id / EventId_Name (seen: DSP lines on Core dev.7 to
# dev.10 do not; the dev1 Merchant Co-op on Core dev.14 does, on its 7301 line, with no code in the text), so a service puts
# "CLOSED_EVENT_NAME (7308)" in the text of each Critical line and the rules read it from there (EventId_Id is the fallback).
# - The block is decided by the code: 73.. to 77.. go to their block rule; 78.. and 79.. (Dsp.Coop 78xx and 7950-7969,
#   Platform.Core 7900-7919) go to the sixth ("other") rule with their code and name shown, whatever class logged the line.
# - A line with no 73xx-79xx code in its text lands in the block of its logging CLASS (scope_name) and says CODE MISSING.
# - The sixth rule also takes any other Fatal line (no 73xx-79xx code, class unknown), so nothing Critical goes unseen.
# - Fires at once per distinct line (the text without its thread number and without a leading "NAME (code): ", cut at 140
#   characters) and clears itself once no such line is left in the window: 5 minutes, except the DSP codes that repeat
#   while the state holds (90 minutes for 7701-7707 and 7709; 12 minutes for 7708 and 7713; see WINDOWS in the generator).
#   A "resolved" message means the line left the window, NOT that the problem is fixed.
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
for blk, what, ids, classes, code in BLOCKS:
    filt = f'(alert_code=~"{code}" or (alert_code!~"7[3-9].." and scope_name=~"{classes_re(classes)}"))'
    out.append(rule('local-critical-' + blk, f'Local Critical alert {blk}', blk, f'{what}: codes {ids}.', filt))
out.append(rule('local-critical-other', 'Local Critical alert 78xx/79xx and other', 'other',
  'Critical (Fatal) lines with a 78xx or 79xx code (Platform.Core 7900-7919, Dsp.Coop 78xx and 7950-7969), plus any other Critical line outside the 73xx-77xx blocks whose class is not in those rules (an unhandled error, a class that logs more than one block, or an alert class not added here yet).',
  f'(alert_code=~"7[89].." or (alert_code!~"7[3-9].." and scope_name!~"{classes_re([ALL_SCOPES])}"))'))
text = '\n'.join(out)
if sys.argv[1] == '--check':
    same = open(sys.argv[2]).read() == text
    print(sys.argv[2], 'matches the generator' if same else 'DIFFERS from the generator')
    sys.exit(0 if same else 1)
open(sys.argv[1], 'w').write(text)
import yaml; d = yaml.safe_load(open(sys.argv[1])); print(len(d['groups'][0]['rules']), 'rules; parses')
print(d['groups'][0]['rules'][0]['data'][0]['model']['expr'])
print(d['groups'][0]['rules'][5]['data'][0]['model']['expr'][-330:])
