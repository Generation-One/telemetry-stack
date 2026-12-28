# Telemetry Stack

A complete observability stack with OpenTelemetry Collector, Tempo, Prometheus, Grafana, and Loki — secured behind OAuth2-Proxy with Google OAuth.

## Architecture

```
┌─────────────────┐      ┌──────────────────────┐
│  Applications   │─────►│  OpenTelemetry       │
│  (OTLP)         │      │  Collector           │
└─────────────────┘      │  :4317 (gRPC)        │
                         │  :4318 (HTTP)        │
                         └──────────┬───────────┘
                                    │
              ┌─────────────────────┼─────────────────────┐
              ▼                     ▼                     ▼
      ┌───────────────┐     ┌───────────────┐     ┌───────────────┐
      │    Tempo      │     │  Prometheus   │     │     Loki      │
      │   (Traces)    │     │   (Metrics)   │     │    (Logs)     │
      └───────┬───────┘     └───────┬───────┘     └───────┬───────┘
              │                     │                     │
              └─────────────────────┼─────────────────────┘
                                    ▼
                            ┌───────────────┐
                            │    Grafana    │
                            │ (Dashboards)  │
                            └───────┬───────┘
                                    │
                         ┌──────────┴──────────┐
                         │      nginx          │
                         │  (reverse proxy)    │
                         ├─────────────────────┤
                         │ /api/* → direct     │
                         │   (Bearer token)    │
                         │ /* → OAuth2-Proxy   │
                         │   (Google sign-in)  │
                         └─────────────────────┘
```

## Components

| Service | Purpose | Access URL |
|---------|---------|------------|
| **OAuth2-Proxy** | Google OAuth for UI access | `localhost:4180` |
| **OpenTelemetry Collector** | Telemetry ingestion | `localhost:4317` (gRPC), `localhost:4318` (HTTP) |
| **Tempo** | Distributed tracing | `localhost:3200` (internal) |
| **Prometheus** | Metrics storage | Internal (scraped by Grafana) |
| **Loki** | Log aggregation | `localhost:3100` (internal) |
| **Grafana** | Dashboards & visualization | `https://grafana.observability.generation.one` |

## Prerequisites

- Docker and Docker Compose
- Google OAuth credentials
- nginx with certbot SSL

## Authentication

### UI Access (humans)
Google OAuth via oauth2-proxy. All routes except `/api/` require sign-in.

### API Access (machines)
Grafana service account tokens (`glsa_...`) are passed directly to Grafana, bypassing OAuth. Create tokens via Grafana UI (Administration → Service Accounts).

The nginx config in `nginx/` separates these paths:
- `/api/*` → proxied direct to Grafana (Bearer token auth)
- `/*` → proxied via oauth2-proxy (Google OAuth)

## Setup

### 1. Create `.env` file

```bash
# Identity Provider
OAUTH2_PROXY_PROVIDER=google
OAUTH2_PROXY_CLIENT_ID=your-client-id
OAUTH2_PROXY_CLIENT_SECRET=your-client-secret

# Generate with: openssl rand -base64 32
OAUTH2_COOKIE_SECRET=your-base64-cookie-secret

# OAuth callback URL
OAUTH2_PROXY_REDIRECT_URL=https://grafana.observability.generation.one/oauth2/callback

# Allowed domains
OAUTH2_PROXY_ALLOWED_DOMAINS=.observability.generation.one

# Grafana domain
GRAFANA_DOMAIN=grafana.observability.generation.one

# Optional: Custom data paths (defaults shown)
PROMETHEUS_DATA_PATH=./data/prometheus
LOKI_DATA_PATH=./data/loki
TEMPO_DATA_PATH=./data/tempo
```

### 2. Create data directories

```bash
mkdir -p data/prometheus data/loki data/tempo data/grafana
```

### 3. Install nginx configs

```bash
sudo cp nginx/*.conf /etc/nginx/sites-available/
sudo ln -sf /etc/nginx/sites-available/*.conf /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```

### 4. Start the stack

```bash
docker compose up -d
```

## Sending Telemetry Data

Configure your applications to send OTLP data to the collector:

| Protocol | Endpoint |
|----------|----------|
| gRPC | `localhost:4317` |
| HTTP | `localhost:4318` |

### Example: .NET Application

```csharp
builder.Services.AddOpenTelemetry()
    .WithTracing(tracing => tracing
        .AddOtlpExporter(opt => opt.Endpoint = new Uri("http://localhost:4317")))
    .WithMetrics(metrics => metrics
        .AddOtlpExporter(opt => opt.Endpoint = new Uri("http://localhost:4317")));
```

## Data Flow

- **Traces** → OpenTelemetry Collector → Tempo → Grafana
- **Metrics** → OpenTelemetry Collector → Prometheus → Grafana
- **Logs** → OpenTelemetry Collector → Loki → Grafana

## How long things are kept

Logs sent to this stack have one place, Loki, and one keeping time, 30 days: `limits_config.retention_period` in `loki-config.yaml` (`loki.retention` in the Helm chart's `values.yaml`). Loki removes a block of lines once its newest line is 30 days old, so removal trails by a few hours. Grafana's alert history quotes the start of the line that raised an alert and is kept the same 30 days (`docker-compose.yml`). The collector only passes logs on; in `docker-compose.yml` its own container log is capped at three files of 10 MB. Traces are kept 2 hours: `block_retention` in `tempo-config.yaml` (the Helm chart sets no trace period, so Tempo's default of 14 days applies). Images are not all pinned, so read the values back from the running server after an update.

## Test Data

Sample OTLP payloads are available in the `test-data/` directory.

## Nginx Configs

The `nginx/` directory contains the reverse proxy configs for all services:
- `grafana.observability.generation.one.conf` — Grafana (OAuth + API token passthrough)
- `auth.observability.generation.one.conf` — OAuth2-Proxy callback
- `ingest.observability.generation.one.conf` — OTLP ingestion endpoint
- `stands.observability.generation.one.conf` — StandPanel

## Live probes and alerts (Local)

Added December 2026, after Local's route server was down for five months with nobody told.

- **Probes:** `blackbox-exporter` (internal, no port). Prometheus job `local-probes` in `prometheus.yml` sends each target once a minute (40 live targets, plus the watcher's heartbeat below): the route server (a real Malta route that must return `"code":"Ok"`), each live box's front door (Zitadel's `/debug/ready`, which asks its database; `/debug/healthz` on srv1 and osrm-mt-1), the link server (the public file iPhones read to open links; its `/health` does not ask its database), srv2's shared services (NOC, Search, both co-ops), every DSP and every Merchant Hub (`/api/health/status`). Modules are in `blackbox/blackbox.yml`.
- **Alerts:** `grafana/provisioning/alerting/local-live-alerts.yaml`, folder "Local live alerts" in Grafana's alert list. One rule, one alert per target, firing after 3 minutes down and resolving when the target answers again. Labels: `box`, `kind`, `instance`.
- **Delivery:** contact point `local-platform-lead` (Grafana webhook, default JSON with `status`, `title`, `message`), routed by the label `team=local-platform` (and, since T-1223, the top route of the policy), one notification per target, repeated every 4 hours while down, and once more when it resolves. It posts to an Arc webhook that wakes Local's Platform lead. The webhook address is the secret: it lives only in `grafana/provisioning/secrets/local-live-alerts-webhook-url` on the box (root-owned, git-ignored), read through `$__file{...}`; its source copy is in Arc's Vault. Grafana reads it at start, so restart Grafana after rotating it.
- **`alert-sink`:** a tiny receiver that only logs what it gets (`sudo docker logs alert-sink`). Point the contact point at `http://alert-sink:8080/cgi-bin/alert` to test without waking anyone; its `/test-ok` file is a safe probe target for a test fire (move it aside to make the probe fail).

### Add a target

1. Add its URL to `prometheus.yml` under the right module and labels (`box`, `kind`). Use a route that answers 200 without signing in and is cheap: `/health/ready` on 3.x services, `/api/health/status` on 2.x hubs and DSPs.
2. Check it from the box: `curl -s -o /dev/null -w '%{http_code}\n' <url>`.
3. Reload Prometheus without a restart: `sudo docker kill -s HUP prometheus`, then check `probe_success` for it in Grafana's Explore.

The alert rule covers every target in the job, so no rule change is needed. After a change to the alerting file, restart Grafana only (`sudo docker restart grafana`).

## Alerts that read health, and the test box (Local)

Added 11 Dec 2026 (T-1211, master plan part 09 step 2). A Merchant Hub's or DSP's `/api/health/status` answers 200 even when its body says `"overallStatus":"Unhealthy"`, so "answering" (above) never notices. This reads the body.

- **Probes:** job `local-health` in `prometheus.yml` probes every live Hub and DSP again, once a minute, through a module that fails the probe when `overallStatus` is `Unhealthy` (`blackbox/blackbox.yml`, `fail_if_body_json_matches_cel`). `probe_failed_due_to_cel` is 1 exactly when that happened, so a service that is simply down does not fire this rule (the rule above covers that). Items that are not required never count; a body that is not JSON, or has no `overallStatus`, fails. **A 200 with a body that is not JSON (an HTML maintenance page, say) fires both this rule and "not answering"; that is accepted (Plan Owner, 11 Dec 2026), because it is a broken service either way.**
- **Rule:** `local-service-unhealthy` ("Local service reports Unhealthy", group `local-health`): after **15 minutes**, label `severity=warning`, same contact point and route as the rest (`team=local-platform`, repeat every 4 h). A slow start or a co-op briefly offline does not wake anyone.
- **Silences:** a known, accepted reason is silenced **on named targets only, with a date**; any other Unhealthy required check on the same target still alerts. For 2.x servers it goes by check name and reason code (`health_hub_dsp_none`, `health_hub_dsp_none_coop_none`, `health_dsp_empty`). **3.x servers send no reason code**, so there it goes by check name alone, and only for a server that is empty on purpose, never for one that trades: `health_dsp_empty_by_id` (dev1b's DSP) and `health_hub_no_dsp` (the store reviewers' Hub, which has no delivery company). A restaurant that takes orders uses `health_trading`, which also fails on Degraded. The targets are under their comments in `prometheus.yml`. Each is a fact about a live restaurant, not about alerting: the Merchant lead says when one comes off. To remove one: move its targets to `health_strict` (or a narrower module) in `prometheus.yml`, HUP Prometheus, and the next probe tells you what it was hiding.
- **Tests:** `sudo bash blackbox/test/test.sh` on a box with Docker (it starts the stack's blackbox version and a throwaway web server on a throwaway network, probes canned bodies, 2.x and 3.x, through the modules, 97 checks). Run it before changing a module. It pins, for each module, which bodies pass and which fail. After a change to the address lists: `python3 blackbox/test/check-targets.py` (no Docker), which also fails while a blank is left in them.
- **The test box (dev1, `env=test`):** jobs `dev1-probes` (front door, NOC, both co-ops and Search on `/health/ready`, DSPs and Hubs answering) and `dev1-health` (the Hubs and DSPs read for Unhealthy, with dev1b's DSP silenced like apt2's two). Rules in group `local-test-box`: **"Local test box (dev1) service not answering"** (5 minutes: Radiate deploys to dev1 all the time) and **"Local test box (dev1) service reports Unhealthy"** (15 minutes). Both carry `env=test`, and the notification policy has a first route for `env=test` with `repeat_interval: 24h` to the same contact point, because tests break dev1 on purpose.
- **Search:** the live Search on srv2 runs 2.x and stays on `/openapi/schema.json` (job `local-probes`) until a 3.x Search is live there. dev1's own Search is 3.0.0-dev.4 and answers `/health/ready`, so it is probed there.
- **To make a dev1 service Unhealthy on purpose:** point its co-op entry at nothing or switch the entry off. The Hub treats an entry as active only while `isEnabled`, `isSubscribed` and `utcLastSynced` is within 18 hours, so stopping the co-op takes up to 18 hours to show; changing the entry's `isEnabled` shows at the Hub's next 5-minute recheck. Put it back as soon as the rule has fired.

## Critical log alerts (73xx to 79xx)

Added 19 Dec 2026 (T-1219; master plan part 09, live-key gate). Local's services write each money or dispatch alert **once, at Critical**, with a fixed EventId. Until this, only the container log and Loki held them, and no rule read Loki, so nobody was told. Now a Critical line that reaches Loki reaches the route above. **This is best-effort log-window alerting, not guaranteed delivery** (see "What this does not promise").

- **How a line gets here:** each service sends its logs over OTLP to this box (`fb-otel-collector` on a Local box, then `ingest.observability.generation.one`, then Loki). Critical arrives as `severity_text="Fatal"`.
- **Where the alert code comes from (T-1220, 20 Dec 2026).** The rules read it from the **message text**, in the shape `NAME (code)` (for example `SETTLEMENT_CARD_FEE_MODE_HOLD_FAILED (7308): ...`), and fall back to the `EventId_Id` / `EventId_Name` attributes only for a line from an older Core. Reason: a rule cannot rely on `EventId_Id` arriving. **Seen:** about 34,000 real DSP lines (Core dev.7 to dev.10, dev.15 to dev.17 of the DSP) carry none; the dev1 Merchant Co-op on Core 3.0.0-dev.14 still sends `EventId_Id=7301` / `EventId_Name` as labels on its 7301 line, with no `NAME (code)` in the text (read in Loki, 22 Dec, T-1222). No Core code that drops the EventId was found (`LogSafetyFilterSink` only sanitises its Name). A rule that waits for `EventId_Id` therefore sees nothing from a service that does not send it. A real NOC line from NOC `3.0.0-dev.14` (which ran a Core older than dev.7: NOC `main` pins Core dev.10) still prints the id inside the text as JSON (`Stripe event {"Id":7407,"Name":"NOC_STRIPE_CATCHUP_HELD"} ...`, because the NOC's text uses `{EventId}` as a placeholder), which is not the `NAME (code)` shape; that line keeps `EventId_Id`, so the fallback covers it. **Whether the NOC keeps `EventId_Id` on a later Core was not checked**, and the log filter redacts that `{EventId}` placeholder, so NOC alerts need `NAME (code)` in their text like the others.
- **Which block a line goes to.** (1) By its code: `73xx` to `77xx` go to that block's rule, and `78xx` / `79xx` (`78xx` reserved for `G1.Dsp.Coop`, `7900-7919` for `G1.Platform.Core`, `7950-7969` for `G1.Dsp.Coop` PR #36) go to the sixth rule ("CRITICAL other") with their code and name shown, whatever class logged it. (2) A Critical with **no 73xx-79xx code** goes to the block of its logging class (the class lists below), and its alert says **CODE MISSING**, so a person still hears of it and knows to ask the service to fix its text. (3) Anything else (no 73xx-79xx code and an unknown class, or a code outside 73xx-79xx) goes to the sixth rule, "CRITICAL other" (CODE MISSING). A line's `NAME (code)` is the first such pair in the text; the NAME is capital letters, digits and underscores with at least one underscore.
- **Rules** (generated by `ops/gen-critical-alert-rules.py`): `grafana/provisioning/alerting/local-critical-log-alerts.yaml`, group `local-critical-logs`, folder "Local live alerts". One rule per block (`73xx`, `74xx`, `75xx`, `76xx`, `77xx`) and a sixth, "Local Critical alert 78xx/79xx and other". Each rule counts Fatal lines over its window (5 minutes, longer for the DSP codes that repeat, see "Windows" below), per distinct line, and fires at once (`for: 0s`). Label `severity=critical`, `team=local-platform`, `block=<73xx..other>`, `alert_code`, `alert_name`; the summary reads `CRITICAL <block>: <service> (<env>/<tenant>): <code> <name> - <event>`, or `CODE MISSING - <event>`. `deployment_environment_name=dev` gets `env=test` and takes the test-box route (once a day); **any other value, or none, carries no `env` label and takes the live route (every 4 hours)**. Same contact point as every other alert.
- **Dedupe:** one alert per distinct line (the same labels): the thread number at the start of the line (`(17) `, `( 6) `) and a leading `NAME (code): ` are stripped before comparing. The text is cut at 140 characters, so two different lines with the same first 140 characters are one alert. The policy groups by `alertname` and `instance`, and these rules have no `instance`, so **several distinct lines at once go out as one webhook post per rule** (`alerts` array), not one per line (lines a few seconds apart can come as two posts, the second up to about 5 to 6 minutes later). The same line again after the window has passed fires again. A service that writes a line once per episode gets one alert that clears itself after the window. **"Resolved" here does not mean the problem is fixed**; the message says so.
- **Windows (T-1223, 23 Dec 2026).** An alert stays open for its window after the last line: 5 minutes, except where G1.Dsp repeats the line while the state holds: **90 minutes for 7701-7707 and 7709** (hourly), **12 minutes for 7708 and 7713** (every 5 to 6 minutes). Set in `WINDOWS` in the generator. The other side of a long window: a second event with the same first 140 characters while the alert is still open makes no new message (the chat has been told, and has not been told it is over); for 7709 that is any second failure for the same order, because all its kinds read the same up to there. **Ops: after repairing the prices (7701 to 7704), check by hand that a price comes back; a second fault within 90 minutes makes no new message.** So a stuck DSP item is one open alert, posted again every 4 hours (test: 24), and "resolved" follows 90 (or 12) minutes after it clears, instead of a post and a "resolved" every hour. 7710 repeats hourly too, but its text carries the age in minutes before the 140 character cut, so each repeat is a new alert: it keeps 5 minutes until that text is stable.
- **No-data is normal** (no Critical line is the healthy state); a Loki query that fails is an alert (`execErrState: Alerting`).
- **Class lists** (a class is matched as the end of Loki's `scope_name`; a class two services share is written in full): 73xx `LoggingSettlementAlerts`, `G1.Hub.Payments.Lines.MonthlyMinimumService`, `G1.Hub.Payments.Tasks.PayoutExecutionService` (Hub.Libraries; **not** the NOC's class of the same short name, `G1.Payments.Services.Payouts.PayoutExecutionService`, which stays in "other"), `G1.Merchant.Coop.Services.Payments.RefundProcessor`; 74xx `LoggingNocMoneyAlerts`; 75xx `LoggingCoopMoneyAlerts`, `...Coop.Services.Erasure.CoopCustomerErasureService` (7530), `...Coop.Web.Services.MongoReplicaSetStartupCheck` (7529); 76xx `LoggingHubCoopNoticeAlerts`, `PendingPaymentCheckGuard`, `CoopOrderNotificationWorker`, `LoggingHubErasureAlerts`, `...Hub.Domains.Documents.RestaurantDocumentService`; 77xx `LoggingPlatformPricingAlerts`, `LoggingDspRefundAlerts`, `LoggingDispatchAlerts`, `LoggingDspReceiptAlerts` (7709, **new in T-1220; it was in no list before**), `LoggingDspOrderWebhookAlerts` (7710, the Delivery lead's order-state webhook outbox, **added in T-1221 before that alert deploys, so it never lands in "other"**), `...Dsp.Domains.Dispatch.Providers.Pricing.PlatformPriceProvider`, `...Dsp.Domains.Documents.DspDocumentService`. **Left out on purpose:** `MerchantCoopDocumentService` logs both 7307 (73xx) and 7515 (75xx), so no class can place it; its alert lands in "other" until its text carries the code. A class that logs codes of two blocks must stay out of the lists.
- **Services still to fix their text:** `ops/critical-alert-text-sweep.md` lists every Critical call in the 73xx-77xx services whose text lacks `NAME (code)` (57 of 73 on 20 Dec, after Hub.Libraries PR #95 head 77fb93ad: 16 are shaped, all in that PR), with file and line. Each service fixes its own at its next re-pin. Until it does, its alert says CODE MISSING but still reaches the right block.
- **Back-test:** `ops/backtest-critical-alert-rules.py <old.yaml> <new.yaml>` (run on the box) runs every rule's query against the real Loki, read-only, over 30 days. On 20 Dec 2026 it found 31 distinct Fatal lines (18 from real services: NOC, Coop, DSP; 13 are the T-1219 test lines still inside the 30 days), and **every one lands in the same block under the old and the new rules, none in no rule and none in two**. The real DSP lines (7707, 7708) have no code in their text, so they land in 77xx by class under both files and read CODE MISSING under the new one; the services' text fix removes that.
- **The Loki datasource is pinned to its existing uid, `P8E80F9AEF21F6940`** (`grafana/provisioning/datasources/all.yaml`). Grafana made that uid up on 10 Dec 2026, and a rule file has to name it. **Never change it on a running Grafana:** it refuses a different uid at start ("data source not found") and crash-loops, which happened once on 19 Dec (first deploy of this change; rolled back in 1.5 minutes). A rebuilt Grafana takes the uid from this file.
- **Test it without waking anyone: `ops/critical-alert-proof.sh`** (run on the box). It starts a **throwaway Loki** (the same image and config as the real one, its own data), two throwaway Grafanas (one with the rules before the change, one with the new rules) from a **copy** of the real Grafana database, and a throwaway receiver for each, all on a Docker network with no route out; it checks before pushing that every webhook address is a throwaway receiver. `ops/synthetic-critical-lines.py` pushes 35 synthetic Fatal lines (all but one with no `EventId`: row O1 keeps `EventId_Id` and `EventId_Name` on purpose, to prove the older-Core fallback; the text is in the shape `NAME (code): SYNTHETIC TEST t1220 <row>: ...`): one per class of the money alerts (7307, 7308, the payout fallback 7305/7306, 7530), one per block (including 7710, 7800, Core 7900-7903, and Dsp.Coop 7950/7969 in "other"), the code-missing cases, an unknown class, the NOC's same-named class, an Error-level line (no alert), a prod line, and one line sent twice from two threads (one alert), a listed class logging another block's code (including 7900 to "other": the code wins), two `NAME (code)` pairs in one text (the first counts), and a code far into a long text. `ops/check-critical-alert-proof.py` prints PASS or FAIL per row, firing and resolved. **Why a throwaway Loki and not the real one:** the real Grafana already runs these rules against the real Loki and posts to a real webhook, so a synthetic Fatal line in the real Loki would page a person (T-1219 did exactly that once, on purpose, at the deploy). The back-test above does read the real Loki, read-only.

### EventIds declared in code and what covers them

Read from the services' `main` on 19 Dec 2026, plus the rows added by T-1220 on 20 Dec. **Rule = the block rule above: by its code, else by its scope class.** "No rule" lines are the gaps.

| EventId | Name | Logger class | Level | Note |
|---|---|---|---|---|
| 7301 | `SETTLEMENT_SPLIT_ABANDONED` | LoggingSettlementAlerts | Critical |  |
| 7302 | `COOP_BOOKS_GAP` | LoggingSettlementAlerts | Critical |  |
| 7303 | `SETTLEMENT_SPLITS_BEFORE_SWITCH` | LoggingSettlementAlerts | Critical |  |
| 7304 | `RECIPIENT_OWES` | LoggingSettlementAlerts | Critical |  |
| 7305 | `PAYOUT_REVERSED` | LoggingSettlementAlerts | Critical |  |
| 7306 | `PAYOUT_HELD` | LoggingSettlementAlerts | Critical |  |
| 7401 | `NOC_DUPLICATE_PAYMENT` | LoggingNocMoneyAlerts | Critical |  |
| 7402 | `NOC_PAYMENT_AMOUNT_REFUSED` | LoggingNocMoneyAlerts | Critical |  |
| 7403 | `NOC_BOOKS_GAP` | LoggingNocMoneyAlerts | Critical |  |
| 7404 | `NOC_REFUND_FAILED` | LoggingNocMoneyAlerts | Critical |  |
| 7405 | `NOC_REFUND_NOTICE_NOT_TAKEN` | LoggingNocMoneyAlerts | Critical |  |
| 7406 | `NOC_REFUND_FAILED_AFTER_NOTICE` | LoggingNocMoneyAlerts | Critical |  |
| 7407 | `NOC_STRIPE_CATCHUP_HELD` | LoggingNocMoneyAlerts | Critical |  |
| 7408 | `NOC_PAYMENT_RESULT_HELD` | LoggingNocMoneyAlerts | Critical |  |
| 7409 | `NOC_PAYMENT_RESULT_GIVEN_UP` | LoggingNocMoneyAlerts | Critical |  |
| 7410 | `NOC_REFUND_REOPENED` | LoggingNocMoneyAlerts | Information | Information: a recovery notice, not an alert; no rule |
| 7411 | `NOC_ERASURE_STRIPE_METADATA_FAILED` | LoggingNocMoneyAlerts | Critical |  |
| 7501 | `COOP_CANCELED_RESULT_FOR_SETTLED_ORDER` | LoggingCoopMoneyAlerts | Critical |  |
| 7502 | `COOP_PAID_RESULT_NOT_SETTLED` | LoggingCoopMoneyAlerts | Critical |  |
| 7503 | `COOP_PAID_RESULT_REFUSED_BY_HUB` | LoggingCoopMoneyAlerts | Critical |  |
| 7504 | `COOP_PARTIAL_REFUND_NEEDS_LINES` | LoggingCoopMoneyAlerts | Critical |  |
| 7505 | `COOP_PAID_RESULT_FORWARD_PENDING` | LoggingCoopMoneyAlerts | Critical |  |
| 7506 | `COOP_REFUND_ASK_REFUSED` | LoggingCoopMoneyAlerts | Critical |  |
| 7507 | `COOP_REFUND_FORWARD_REFUSED_BY_HUB` | LoggingCoopMoneyAlerts | Critical |  |
| 7508 | `COOP_REFUND_INTENT_UNRESOLVED` | LoggingCoopMoneyAlerts | Warning | Warning, not Critical, so no rule |
| 7509 | `COOP_REFUND_ASK_OWED_TOO_LONG` | LoggingCoopMoneyAlerts | Critical |  |
| 7510 | `COOP_DISCOVERY_SIGNING_FAILED` | LoggingCoopMoneyAlerts | Critical |  |
| 7513 | `COOP_REFUND_CURRENCY_MISMATCH` | LoggingCoopMoneyAlerts | Critical |  |
| 7514 | `COOP_REFUND_NOTICE_UNUSABLE` | LoggingCoopMoneyAlerts | Critical |  |
| 7515 | `COOP_PAYOUT_STATEMENT_FAILED` | LoggingCoopMoneyAlerts | Critical |  |
| 7516 | `COOP_REFUND_FORWARD_REFUSED_BY_DSP` | LoggingCoopMoneyAlerts | Critical |  |
| 7517 | `COOP_DSP_REFUND_FORWARD_PENDING` | LoggingCoopMoneyAlerts | Critical |  |
| 7518 | `COOP_STRIPE_FEE_BELOW_CARD_FEE_LINES` | LoggingCoopMoneyAlerts | Critical |  |
| 7601 | `HUB_COOP_ORDER_NOTICE_FAILING` | LoggingHubCoopNoticeAlerts | Critical |  |
| 7602 | `HUB_COOP_ORDER_NOTICE_RECOVERED` | LoggingHubCoopNoticeAlerts | Information | Information: a recovery notice, not an alert; no rule |
| 7603 | `HUB_PENDING_PAYMENT_UNRESOLVED` | PendingPaymentCheckGuard | Critical |  |
| 7604 | `HUB_PAYMENT_RECORD_UNVERIFIED` | PendingPaymentCheckGuard | Critical |  |
| 7701 | `DSP_PLATFORM_FIXED_FEE_INVALID` | LoggingPlatformPricingAlerts | Critical (one logging call picks the id) |  |
| 7702 | `DSP_PLATFORM_PERCENTAGE_INVALID` | LoggingPlatformPricingAlerts | Critical (one logging call picks the id) |  |
| 7703 | `DSP_PLATFORM_MINIMUM_FEE_INVALID` | LoggingPlatformPricingAlerts | Critical (one logging call picks the id) |  |
| 7704 | `DSP_PLATFORM_FEE_NOT_CHARGED` | LoggingPlatformPricingAlerts | Critical |  |
| 7705 | `DSP_REFUND_NOTICE_UNMATCHED` | LoggingDspRefundAlerts | Critical |  |
| 7706 | `DSP_CREDIT_NOTE_OVER_CAP` | LoggingDspRefundAlerts | Critical |  |
| 7707 | `DSP_CREDIT_NOTE_ISSUANCE_FAILED` | LoggingDspRefundAlerts | Critical |  |
| 7708 | `DSP_ORDER_REOFFER_CAP_REACHED` | LoggingDispatchAlerts | Critical |  |
| 7713 | `DSP_ORDER_NO_COURIER_TO_ASK` | LoggingDispatchAlerts | Critical | G1.Dsp PR #88 (open on 24 Dec); also see "Orders with no courier" |
| 7307 | `SETTLEMENT_CARD_FEE_MODE_MISSING` | `LoggingSettlementAlerts`, `MonthlyMinimumService` (3 direct calls, Hub.Libraries PR #95), `RefundProcessor` (Coop) | Critical | covered by the 73xx class list. **`MerchantCoopDocumentService` (Coop `:1343`) also logs 7307 but is in no class list** (it logs 7515 too), so until its text carries the code it lands in "other", CODE MISSING |
| 7412 | `NOC_ERASURE_STRIPE_CUSTOMER_SCRUB_FAILED` | `LoggingNocMoneyAlerts` | Critical | on NOC `main` since the NOC #58 merge; covered by the 74xx scope rule. **It alerts once, but a stuck scrub must re-alert every 24 hours (Penny): see below** |
| 7308 | `SETTLEMENT_CARD_FEE_MODE_HOLD_FAILED` | `MonthlyMinimumService` | Critical | Hub.Libraries PR #95 (open); one of the 16 Critical texts that carry `NAME (code)` at its head 77fb93ad |
| 7520 | `COOP_ERASURE_CARRY_GAVE_UP` | `LoggingCoopMoneyAlerts` | Critical | found by the T-1220 sweep |
| 7529 | `COOP_MONGO_NOT_REPLICA_SET` | `MongoReplicaSetStartupCheck` | Critical | Coop branch `feat/t1220-coop-erased-notice-flag` (f29362d, open); the text has the bare name, no number |
| 7530 | `COOP_ERASURE_ORDER_WRITE_FAILED` | `CoopCustomerErasureService` | Critical | Coop branch `feat/t1220-coop-erased-notice-flag` (f29362d, open); the text has the bare name, no number |
| 7605 | `HUB_DOCUMENT_CURRENCY_INVALID` | `RestaurantDocumentService` | Critical | found by the T-1220 sweep |
| 7607 | `HUB_ERASURE_ONWARD_GAVE_UP` | `LoggingHubErasureAlerts` | Critical | found by the T-1220 sweep |
| 7608 | `HUB_ERASED_ORDER_DOCUMENT_HELD` | `RestaurantDocumentService` | Critical | found by the T-1220 sweep |
| 7709 | `DSP_RECEIPT_ISSUANCE_FAILED` | `LoggingDspReceiptAlerts` | Critical | **was in no rule's list before T-1220** (it fell to "other"); now in the 77xx class list |
| 7710 | `DSP_ORDER_WEBHOOK_OVERDUE` | `LoggingDspOrderWebhookAlerts` | Critical | G1.Dsp order-state webhook outbox (T-1221, Delivery lead): fires once an order-state webhook is unacknowledged by the Hub for 15 min and repeats hourly while stuck; **in the 77xx class list since T-1221 (telemetry-stack), before the outbox deploys to dev1** |
| 7511, 7512 | not declared anywhere | | | no rule needed |
| 78xx | reserved (`G1.Dsp.Coop` future codes) | `G1.Dsp.Coop` | Critical | routed to `local-critical-other` ("CRITICAL other") with code and name shown when written as `NAME (code)` |
| 7900 | `CORE_DB_MIGRATION_FAILED` | `DatabaseMigrationHostedService` (`G1.Platform.Core`) | Critical | `G1.Platform.Core` block 7900-7919; routed to `local-critical-other` ("CRITICAL other") with code and name shown; on branch `fix/t1222-core-critical-codes-and-route-lows`, not on Core `main` at 22 Dec, so no 79xx line can reach Loki until that merges and the services re-pin |
| 7901 | `CORE_DB_INIT_FAILED` | `DatabaseMigrationHostedService` (`G1.Platform.Core`) | Critical | `G1.Platform.Core` block 7900-7919; routed to `local-critical-other` ("CRITICAL other") with code and name shown; on branch `fix/t1222-core-critical-codes-and-route-lows`, not on Core `main` at 22 Dec, so no 79xx line can reach Loki until that merges and the services re-pin |
| 7902 | `CORE_SIGNING_STORE_CONFIG_FAULT` | `Rfc9421RequestSignatureValidator` (`G1.Platform.Core`) | Critical | `G1.Platform.Core` block 7900-7919; routed to `local-critical-other` ("CRITICAL other") with code and name shown; on branch `fix/t1222-core-critical-codes-and-route-lows`, not on Core `main` at 22 Dec, so no 79xx line can reach Loki until that merges and the services re-pin |
| 7903 | `CORE_USER_DB_STORE_CONFIG_FAULT` | `ZitadelUserDbTokenValidationProcessor` (`G1.Platform.Core`) | Critical | `G1.Platform.Core` block 7900-7919; routed to `local-critical-other` ("CRITICAL other") with code and name shown; on branch `fix/t1222-core-critical-codes-and-route-lows`, not on Core `main` at 22 Dec, so no 79xx line can reach Loki until that merges and the services re-pin |
| 7904-7919 | reserved (`G1.Platform.Core`) | `G1.Platform.Core` | Critical | routed to `local-critical-other` ("CRITICAL other") with code and name shown when written as `NAME (code)` |
| 7950 | `DSPCOOP_SIGNING_STORE_FAULT` (`G1.Dsp.Coop` PR #36) | `DspCoopRequestSignatureValidator` (`G1.Dsp.Coop`) | Critical | alerts; routed to `local-critical-other` ("CRITICAL other") with code and name shown when written as `NAME (code)` |
| 7951-7956 | `G1.Dsp.Coop` PR #36 (signature and connected-account errors) | `G1.Dsp.Coop` | Error | no alert, because every rule filters `Fatal` |
| 7957-7969 | reserved (`G1.Dsp.Coop`) | `G1.Dsp.Coop` | not declared in the code yet | no alert until declared at Critical; routed to `local-critical-other` when written as `NAME (code)` |

### What this does not promise or cover (open)

0. **What the tests proved:** (T-1219) one synthetic Fatal line per block on a throwaway Grafana, a repeated line making one alert, a 30-day back-test of the queries. (T-1220) on a throwaway Loki and Grafana, 26 synthetic rows (25 with no `EventId`; O1 keeps it on purpose) all reach the right block with their code (or CODE MISSING), where the T-1219 rules sent most of the same rows to "other" with no code and 4 more to their block without the code in the alert; and the 30-day real-line back-test above. **Not proved here:** the real contact point and webhook delivery for a `prod` line, a line that reaches Loki more than 5 minutes late (it would be missed), Loki being unreachable for a long time, a service restarting, and very long lines. **No real Coop alert line from a Core 3.0.0-dev.7 or later build exists in Loki yet** (Coop 3.0.0-dev.23 pins dev.8 and has not logged a Critical); that the Coop's lines lose `EventId` too is shown by the code and by DSP, which logs the same way. The proof of delivery to the real contact point on dev1 (one forced Critical per block reaching the webhook with its code) waits for the services to carry `NAME (code)` in their text.

0a. **Known limits of the rules (found by the fresh read, left as they are).** (i) A class name in a list matches the END of Loki's `scope_name` without a dot in front, so a class called `FakePendingPaymentCheckGuard` would match `PendingPaymentCheckGuard`; none of the 20 listed names is a suffix of another class today. (ii) A line from an older Core with an `EventId_Id` outside 73xx-79xx (including `0`) and no `NAME (code)` in its text is routed by class or to "other", and its alert prints that number instead of CODE MISSING. (iii) The sweep counts a call as shaped when its template starts `{EventName} ({EventCode})`; it does not check that the name argument is an enum, and a string there would be redacted in Production (`[redacted] (7306)`), so keep that argument an enum.
1. **A stuck erasure scrub (7412) re-alerting every 24 hours: NOT DONE here.** The alert clears after 5 minutes and the route's 24 hour repeat cannot repeat a cleared alert. The NOC (PR #58) raises 7412 once per scrub; the fix has to be in the NOC: log the same Critical line again every 24 hours while a scrub stays open (its alert sweep already runs every pass), after which these rules re-fire it each time with no change here. Owner: Money lead / NOC; until it lands this live-key row stays open.
2. **"Alert could not be raised" lines.** Several services log at Error that an alert could not be sent (7307 in the Co-op's RefundProcessor, 7405 and 7409 sweeps in the NOC, the discovery-signing sink). Not Critical, so not caught. None seen in 30 days.
3. **Silence.** A rule exists (see "Silent service log alerts (Local)" below) but is PAUSED (`isPaused: true`) until the move; it covers the five listed services only (not `dsp-coop`, not `radiate`). The probes ("not answering") cover a service that is down, not one that is up but not shipping logs.
4. **Fleet-level contact.** A held order is also emailed to the live fleet's named person ("Held orders" below). Every other DSP alert reaches only the Platform lead. Who is woken after 1 Feb is Frank's call (02-alerts).

## Held orders: the email to the fleet (Local)

Added 23 Dec 2026 (T-1223). A held order is a delivery order that has ended while it is not clear whether the food arrived: its money waits until a person at the delivery fleet decides. G1.Dsp logs it when the order ends and then hourly. Our alert chat hears of it through the 77xx Critical rule, as before; this adds an email to the fleet's named person that lists the orders waiting.

- **Rule:** `local-held-order`, in `grafana/provisioning/alerting/local-held-order-alerts.yaml` (written by hand, not generated). It reads the whole line: `DSP_RECEIPT_ISSUANCE_FAILED (7709)` with `(attempts 0, code DELIVERY_NOT_READY, `. The other 7709 cases (split missing, a receipt that keeps failing) never email the fleet. It does not use the failing field: Platform.Core prints that as `[redacted]` (in Production, and on dev1 on 23 Dec).
- **Which fleet:** live lines only from the tenant `localcoop`; every `dev` line goes to the test address. **Another live fleet gets no email until it is added** (the tenant filter in the query, its screen address in `order_link`, and an address, contact point and route of its own). Our chat still hears of it.
- **Who gets what:** live: `HELD_ORDER_EMAIL_LIVE`, the list of all waiting orders, again every 4 to 5 hours while any is held. Test: `HELD_ORDER_EMAIL_TEST`, subject starts "TEST", again once a day. No "resolved" email. The alert stays open 90 minutes after the last line, so a decided order can still be listed for a while. If the rule cannot run its query, that goes to our chat (as `DatasourceError`), never to the fleet. That is why the rule says `execErrState: Error`: with `Alerting`, Grafana raises cleared orders again when Loki fails.
- **No customer details:** the email holds the order number, the link and what to do.
- **Top route:** `local-platform-lead`, so a rule that matches no other route is not mailed by accident.

### How many emails

Grafana has no daily mail quota, so the two routes set the bound: each sends **one list of all its held orders, never more than one an hour**. Counted with one address in each of the two settings (each further address multiplies its route). Read from Grafana 12.3.0's source; the proof below has checks for the one list and the hourly step.

| In any 24 hours, at most | Live | Test |
|---|---|---|
| One order that stays undecided | 7 | 2 |
| Ten held at once | 8 | 3 |
| Any mix of orders all day, or Loki failing and coming back | 25 | 25 |

- **So 50 a day is the ceiling for the two routes together,** as long as Grafana is not restarted (below). The first two rows also assume Loki stays up. Another live fleet with a route of its own adds 25.
- **No held order is left out to keep to it.** It joins the next list within an hour, and its alert stays on for 90 minutes after its last line. A send that the mail server refuses is tried again an hour later while the order is still held.
- **Not covered:** Grafana crashing over and over (it saves what it has sent every 15 minutes, so each start can send the list again); one clean restart or a change to the alert settings can add one; a mail server that accepts a message and then drops it (the next repeat is the next chance); anything else that mails from this Grafana (a rule made by hand, a contact point's **Test** button). A hard limit would have to sit outside Grafana, in whatever accepts the mail.

### Private files and settings (on the server, never in git)

| What | Where | Owner and mode |
|---|---|---|
| The mail account's **SMTP** key (not an API key) | `grafana/provisioning/secrets/smtp-key`, the key alone | `root:root`, `0640` (Grafana runs as user 472 in group 0) |
| `GRAFANA_SMTP_ENABLED=true`, `GRAFANA_SMTP_HOST=` (host:port), `GRAFANA_SMTP_USER=` (the SMTP login), `HELD_ORDER_EMAIL_LIVE=`, `HELD_ORDER_EMAIL_TEST=` | the server's `.env` | readable only by whoever runs `docker compose` (`0600`) |

Mail goes to the server in `GRAFANA_SMTP_HOST` with STARTTLS required, from `no-reply@generation.one`.

**A missing file or setting does not stop Grafana.** The container's start checks the key file: absent, empty or unreadable means mail is switched off, the log says `held-order mail is OFF`, and every other alert works as before. A missing address means nobody gets that email, and a missing mail server name means every send fails (the log says so); Grafana starts all the same.

### Roll-out, in this order

1. **Before mail goes on,** look in Grafana for anything made by hand: Alerting > Alert rules (every rule of this repo is marked provisioned; any other was made by hand, and may name its own contact point), and Alerting > Contact points > `grafana-default-email` (the address it holds). With mail on, both can send.
2. In the mail account: make the SMTP key, and allow this server if the account limits which servers may send.
3. **Compare what the server runs with what is pinned,** before anything changes: `sudo docker inspect grafana --format '{{.Config.Image}}'` and `sudo docker exec grafana grafana server -v`, against `sudo docker run --rm --entrypoint grafana grafana/grafana:12.3.0 server -v` (this also fetches the pinned image). Version and commit must be the same; if they are not, stop and change the pin first. Keep a copy of `docker-compose.yml`, `grafana/provisioning/alerting/` and `.env`.
4. Put the key file in place, then the `.env` lines, then the new `docker-compose.yml` and alerting files.
5. Recreate **only** Grafana: `sudo docker compose up -d --no-deps grafana`. A `docker restart` is not enough (new environment settings need a new container). Its data is in a volume and stays. Compose fetches `grafana/grafana:12.3.0` if the box does not hold it under that name.
6. Check: `sudo docker logs grafana 2>&1 | grep -i -E "held-order|provision|smtp|level=error"` shows no provisioning error and no `held-order mail is OFF`; in Grafana the rule "Local held order waiting for a decision" is there and healthy, the two `fleet-held-orders-*` contact points exist, the default policy goes to `local-platform-lead`, and the other rules are as before.
7. After the move, before relying on it: in Explore, `{service_name="dsp"} | service_tenant_name="localcoop"` shows the live fleet's lines (no line with that tenant means no email), and `https://fleet.the-local.one/ops/` opens the fleet's screen (the link in the email).
8. Test the mail: Alerting > Contact points > new contact point, type Email, your own address, **Test**, then leave without saving. Then make one held order on a test server: the test address gets the email within about 3 minutes (within the hour if another test order is already waiting), and its link opens that order.

### Way back

If the courier alerts are in too ("Orders with no courier"), take them back first: the steps below leave their rule behind.

- **Mail only:** set `GRAFANA_SMTP_ENABLED=false` in `.env`, then `sudo docker compose up -d --no-deps grafana`. All other alerts go on.
- **All of it:** Grafana keeps a provisioned rule and contact point after their file is gone. Set `GRAFANA_SMTP_ENABLED=false` in `.env` and keep the new `docker-compose.yml` (it pins the version that was running). Put the old alerting files back, delete `local-held-order-alerts.yaml`, copy `ops/held-order-way-back.yaml` into `grafana/provisioning/alerting/`, run `sudo docker compose up -d --no-deps --force-recreate grafana`, check Grafana is up, then delete that copy.

### Proof and limits

- `python3 ops/held-order-email-proof.py` (needs Docker with the compose plugin, `openssl` and this repo's git history; about 1 hour 45 minutes, most of it waiting for one hourly email) starts throwaway Grafana 12.3.0, Loki, a mail catcher and a chat receiver on a network with no route out, pushes made-up lines, and prints who got what. It pushes nothing until Grafana uses the routing from the files (for up to a minute after a start it mails through its own built-in routing), prints for each run when Grafana applied that routing and when the first line was pushed, and is red for a run where that is not shown. It keeps each run's Grafana log, mails and chat messages in the folder it prints (`--save` names one): delete that folder afterwards. Each switch-off (one protection removed) must turn it red for its own reason. The empty database is not the real one: before the roll-out, Ops can start it on the alert server from a copy of the real database (`sudo python3 ops/held-order-email-proof.py --only shipped,unconfigured --data-from /var/lib/docker/volumes/telemetry-stack_grafana_storage/_data`), which changes nothing there and mails nobody.
- **Best effort, like every log alert here:** a line that never reaches Loki, Grafana being down, the mail server refusing for good or a wrong address means no email. A failed send shows only in Grafana's log. A key nobody uses may be cancelled, so send a test mail now and then.

## Orders with no courier: telling the fleet's duty person (Local)

Added 24 Dec 2026 (T-1224). An order is waiting **now** and needs a person. G1.Dsp writes one of two Critical lines and repeats it every 5 to 6 minutes while the state holds: `7708` (the offers were missed or declined, no more go out by themselves) and `7713` (nobody can be asked, so no offer has been out for 5 minutes; G1.Dsp PR #88, not merged when this was written). The fleet's duty person gets a list of those orders. Our alert chat hears of the same lines through the 77xx Critical rule, as before.

- **Rule:** `local-courier-waiting`, in `grafana/provisioning/alerting/local-courier-alerts.yaml` (written by hand). One entry per order, whichever line it was. It stays open 12 minutes after the last line.
- **Which fleet:** the live route serves the tenant `localcoop` by name, and the query names it too. Lines from `dev` servers go to the test address. **The demo fleet and any other fleet reach nobody at a fleet.** A new live fleet is added in the query, in a route of its own and in `order_link`.
- **Who gets what:** live: `HELD_ORDER_EMAIL_LIVE` (the same person as for held orders). A new order reaches them within about 6 minutes, then the whole list again every 30 minutes. Test: `HELD_ORDER_EMAIL_TEST`, at most one an hour, again once a day. No "resolved" email.
- **How many emails (live):** one when orders newly start waiting (those of the same 5 minutes share it), plus the whole list again every 30 to 35 minutes while any waits (41 to 48 a day if one is left all day). Never more than one every 5 minutes, so 288 a day at the very most. Count this against the mail account's daily limit.
- **It needs mail switched on** ("Held orders", roll-out). With mail off, nobody at the fleet is told; our chat still is.
- **Not covered:** what G1.Dsp raises neither line for (an order whose courier was removed, while the couriers it is then offered to keep missing it), and the same best-effort limits as every log alert here.

### Changing how the person is reached

Only the `contactPoints:` block at the end of `local-courier-alerts.yaml` changes: set another `type` and its `settings`, keep `name` and `uid`, then `sudo docker compose up -d --no-deps --force-recreate grafana`. The rule, the routes and the held-order email stay as they are. A key goes in its own file under `grafana/provisioning/secrets/`, read with `$__file{...}`. **Put the file there before the restart: Grafana does not start if it is missing.** To add a way beside email instead of replacing it, add a second receiver under the same `name` with a new `uid`, and add that `uid` to `ops/courier-alerts-way-back.yaml`.

Example, Pushover (read from Grafana 12.3.0's source, **not tried**):

```yaml
      - uid: fleet-courier-live
        type: pushover
        disableResolveMessage: true
        settings:
          userKey: $__file{/etc/grafana/provisioning/secrets/pushover-user}
          apiToken: $__file{/etc/grafana/provisioning/secrets/pushover-token}
          priority: '2'    # rings again until the person taps "acknowledge"
          retry: '60'
          expire: '1800'
          uploadImage: false
          title: 'Local: orders without a courier ({{ len .Alerts.Firing }})'
          message: |-
            {{ range .Alerts.Firing }}{{ .Annotations.order_link }}
            {{ end }}
```

### Way back

Grafana keeps a provisioned rule and contact point after their file is gone. Put the earlier `local-live-alerts.yaml` and `local-critical-log-alerts.yaml` back, delete `local-courier-alerts.yaml`, copy `ops/courier-alerts-way-back.yaml` into `grafana/provisioning/alerting/`, run `sudo docker compose up -d --no-deps --force-recreate grafana`, check Grafana is up, then delete that copy. Going back on held orders too: do this first.

### Proof

`python3 ops/courier-alert-email-proof.py` (same needs as the held-order proof; about 40 minutes) starts throwaway Grafana 12.3.0, Loki, a mail catcher and a chat receiver with no route out, pushes made-up lines and prints who got what. Like that one, it pushes nothing until Grafana uses the routing from the files, is red for a run where that is not shown, and keeps each run's log, mails and chat messages in the folder it prints. It also shows the person being reached another way after only the contact point changed.

### The fleet's duty person on their phone

Added 24 Dec 2026 (T-1224). The mail account sends 300 a day for everything and these alerts alone can use most of it, so the live fleet's person can get them on their phone as well (Pushover). **The mail stays as it is, and so does our chat.**

| Alert | On the phone |
|---|---|
| An order no courier can take (7713, 7708) | **rings** until acknowledged; again with every new list (every 30 minutes) |
| A held order (7709) | an ordinary message, with the same timing as its mail |
| Test servers, the demo fleet, other fleets | nothing |

**No order leaves by phone:** the message says how many orders, what to do and the fleet screen (`fleet.the-local.one/ops`). Which orders is in the mail and on the screen. Grafana adds a link to our alert screen, which cannot be turned off. No name, address or phone number.

**Set up** (after "Held orders" and "Orders with no courier" are in; our own person below need not be set up, and both may be the same human with the same key):

0. On the alert server copy `docker-compose.yml`, the whole of `grafana/provisioning/alerting/` and `grafana/fleet-person/`.
1. In `grafana/provisioning/secrets/` (both `root:root`, `0640`): our application token in `duty-person-sender`, and their Pushover user key in **`fleet-person-to.new`**. Not in `fleet-person-to` yet.
2. **Prove the key with one message. Only a key Pushover accepts goes into the live file.** Tell the person first: their phone rings.
   ```bash
   sudo bash -c 'cd /opt/telemetry-stack/grafana/provisioning/secrets
     ans=$(printf "data-urlencode = \"user=%s\"\ndata-urlencode = \"token=%s\"\n" "$(tr -d "[:space:]" < fleet-person-to.new)" "$(tr -d "[:space:]" < duty-person-sender)" |
       curl -sS -m 30 -K - --data-urlencode "message=A test from Local, no order. Please say when this arrived." -d priority=2 -d retry=60 -d expire=600 https://api.pushover.net/1/messages.json)
     case "$ans" in
       *"\"status\":1"*) mv fleet-person-to.new fleet-person-to && echo "PASS: sent, and the key is in the live file" ;;
       *) echo "STOP: not accepted, the live file is unchanged. Pushover said: ${ans:-nothing}"; exit 1 ;;
     esac'
   ```
   `PASS`: the person says when it arrived; write that time down. **`STOP`: go no further.** The reason is in the line on your screen (a wrong user key, or our token); tell the Platform lead, fix it, and do not send the same key again and again. This shows their key, our token and their phone, not Grafana's way there, which only the proof below shows.
3. `.env`: `FLEET_PERSON_CONTACTS=./grafana/fleet-person/pushover.yaml`
4. `sudo docker compose up -d --no-deps --force-recreate --pull never grafana`; `sudo docker logs grafana 2>&1 | grep 'fleet person'` says `fleet person: ON`; `sudo docker exec grafana grafana server -v` says 12.3.0 before and after.

- **Not set up:** as before. **A key missing:** as before for mail and chat; the log says `NOT REACHED`, and Pushover refuses each try (it still receives the message). **A wrong key:** as before for mail and chat. At set-up step 2 catches it, on the screen. A key that stops working **later** shows only in Grafana's log (`sudo docker logs grafana 2>&1 | grep -i pushover`; `ON` cannot tell): nothing watches it, so run step 2 again now and then.
- **A missing or wrong key is tried again at every step** (every 5 minutes for the courier list). Pushover blocks for a while an address that keeps sending requests it refuses (pushover.net/api), and our own person's messages leave from the same server: fix the key, or take the line out of `.env`.
- **To change a key:** steps 1 and 2 with the new one, then `sudo docker restart grafana`.
- **Another way instead of Pushover:** edit `grafana/fleet-person/pushover.yaml` (or name another file in `.env`), keep names and uids, **put no order number or order link in the text**, and **keep `disableResolveMessage: true`**: with it off, a way that fails at its "it is over" message holds the finished orders in the mail's group, and the next order's mail waits for the next step (an hour for held orders).
- **Pushover's free limit** is 10,000 messages a month for the account that owns our application, shared by everything we send (pushover.net/api, read 24 Dec). One list every 30 minutes all month is about 1,440.
- **Way back:** take the line out of `.env` and run step 4's command: the phone entries are removed, the mail entries stay. Do this **before** going back on the courier or held-order alerts. Never delete `local-fleet-person.yaml` under this `docker-compose.yml`: the container then cannot start.
- **Proof:** `python3 ops/fleet-person-proof.py` (as for `ops/duty-person-proof.py`, which it builds on; about an hour, never timed). Like it, it pushes no line until Grafana uses the routing from the files, is red for a run where that is not shown, and keeps what each run did in the folder it prints.

## A person as second receiver of our own alerts (Local)

Added 24 Dec 2026 (T-1224). Every alert about Local's live services reached one place, the Platform lead's chat, on the Arc host: with that host down, nobody heard. **One person** can now be rung too, on their phone (Pushover), on a way that does not touch that host. The rule (Mai, 24 Dec):

> A person is rung only when ordering or delivery has been down for 15 minutes while Eat Me is open, or when money is blocked. A shorter fault, or one outside opening hours, goes to the agents' chat. If it's still there when Eat Me opens, the person is rung then.

**The chat gets everything as before; its routes are not changed.** The person gets only rings: no ordinary message, no "it is over". **Nothing is sent to anyone until the server says so** ("Settings").

### What rings them

| What | Rings | How soon | Again |
|---|---|---|---|
| **Ordering or delivery down:** "not answering" for Eat Me's server and kitchen screen, the delivery company, the restaurants' co-op, the delivery co-op (without it a courier's phone stops hearing of offers within an hour), the network centre, the route server, the sign-in of Eat Me's kitchen and of the fleet | while open | 15 minutes | every 2 hours |
| Eat Me's server or the delivery company says **Unhealthy**; or Eat Me's server says its delivery company refuses it or does not answer it (the one **Degraded** reading that rings) | while open | 15 minutes (the refusal: 15 to 20, the server rechecks every 5) | every 2 hours |
| The alert server **cannot check** those (its prober or Prometheus is gone) | while open | 15 minutes | every 2 hours |
| The **alert server is down** (sent by the watcher on its own server) | while open | 15 to 20 minutes | every 2 hours |
| **Delivery prices stopped** (7701, 7702, 7703) | while open | 15 minutes after the first line | every 2 hours while a line is under 65 minutes old |
| The **day's cap on sign-up texts** (7532, only "daily hard cap reached") | while open; if closed, at opening on the same UTC day | at once | once |
| **A paid order not getting through** (7408, 7603, 7604): one ring for all of them | **any hour** | at once | every 4 hours while a line is under an hour old |
| **Stripe** does not answer or refuses our key (5 failures in 15 minutes) | while open | at the 5th | every 2 hours |
| The co-op's **signed record** is not valid, so the app refuses every card (the line in both the first and last 5 minutes of 15) | while open | 10 to 15 minutes | every 2 hours |
| The move-day **test address** | any hour | 3 minutes | every 2 hours |

Everything else is for the chat alone. Test servers and the demo fleet ring nobody. Each ringing message says what is wrong in plain words, then **"Next:"** and the line written at set-up; the money ones say "Don't refund anything in Stripe". No order number, amount or log text leaves the server; a "not answering" ring names the address; Grafana adds a link to its alert list.

- The rules are in `local-person-alerts.yaml`. Each names its own receiver (no line in the notification policy). **A new restaurant, fleet or service does not ring until it is added there** (and in `prometheus.yml`, job `local-person-health`).
- **A rule whose query fails is quiet, and still says it is healthy.** So each ringing log query has a twin for the chat that sends `DatasourceError` when it cannot be run, and the read-back runs every query against the log store.
- The two Stripe and signed-record alerts also reach the chat ("Stripe catch-up is failing", "The co-op signed record is being left out"): no Critical alert covered those lines.
- An iPhone needs "Critical Alerts" switched on in the Pushover app for a ring to get through silent and Focus.
- **Before planned work** set a silence in Grafana (label `box`, or the rule's name), or it rings.

### Opening hours

One setting for the one restaurant, in Malta time (summer time is handled). Give the hours it is **open**; a close earlier than the open runs past midnight; a day not named is closed. On the alert server, in `/opt/telemetry-stack`:

```bash
sudo python3 ops/write-opening-hours.py --open 'mon-sun 11:00-23:00'
```

It prints the week: **read it back** to the person who gave it. **Never edit the hours file by hand** (one Grafana cannot read stops Grafana, and every alert with it); write it with this and run the read-back. It writes `grafana/duty-person/opening-hours.server.yaml` (switched on by the `.env` line below, then recreate Grafana) and `watch-observability/opening-hours` (copy it to the watcher's server beside `install.sh`, run `sudo bash install.sh`). **Without hours the person is rung at any hour**, Grafana's log says `opening hours NOT SET`, `install.sh` prints it, and the read-back fails. The example hours above are not Eat Me's: fill in the real ones at the move.

### Settings (on the servers, never in git)

| What | Alert server, in `grafana/provisioning/secrets/` (`root:root`, `0640`) | Watcher's server, in `/etc/watch-observability/` (`root:root`, `0600`) |
|---|---|---|
| The person's Pushover user key | `duty-person-to` | `duty-person-to` |
| Our Pushover application token | `duty-person-sender` | `duty-person-sender` |
| One line: what to do next, naming a role, never a person or a number | `duty-person-next` | `duty-person-next` |
| Opening hours | `.env`: `DUTY_PERSON_HOURS=./grafana/duty-person/opening-hours.server.yaml` | `opening-hours` beside `install.sh` |
| The switch, last | `.env`: `DUTY_PERSON_CONTACTS=./grafana/duty-person/pushover.yaml` | `sudo bash install.sh` again |

- **Without the `DUTY_PERSON_CONTACTS` line** a ring goes only to `alert-sink`, which logs one line and keeps none of the text; the log says `duty person: OFF`.
- **With the line but a key missing,** Grafana starts and the chat is told as before; the log says `duty person: NOT REACHED`, and Pushover refuses each try (it still receives the text).
- **A name in `.env` with no file behind it** makes `docker compose up` refuse; the running container stays.
- **The next line names a role,** for example "Call the person who looks after Local's servers." It goes to an outside company with every ring, so **no name and no number goes in it**; the name and number go on the page the person gets at set-up. A line with a phone number (six digits or more) or an email address is **refused**: it is not sent, the log says `next step REFUSED`, the read-back fails and `install.sh` stops. A name cannot be caught by a machine: don't write one.
- **The next line missing:** the message says so, the log says `next step NOT WRITTEN`, the read-back fails. The characters `$ { } < > &` are dropped from it.
- **After changing a value:** check the pair first (step 3), then `sudo docker restart grafana` (values are read at start). The watcher reads its own at every run.

### Roll-out, in this order

**No new Grafana image is pulled here.** Every command that makes the container again has `--pull never`; `sudo docker exec grafana grafana server -v` says 12.3.0 before and after each.

1. A yes for Pushover (a new outside company that gets alert text), a person, and a Pushover application of ours (free; the person pays for their app once).
2. **After the roll-out under "Held orders"** (this `docker-compose.yml` carries its Grafana version pin). Copy to the alert server `docker-compose.yml`, the **whole** of `grafana/provisioning/alerting/` (the person's rules need `local-opening-hours.yaml`: without it Grafana does not start), `grafana/duty-person/`, `ops/write-opening-hours.py`, `ops/duty-person-readback.sh`, `ops/duty-person-rules-check.py` and `alert-sink/www/cgi-bin/duty-person` (executable); then `sudo docker compose up -d --no-deps --pull never grafana`. The log says `duty person: OFF`. It needs no person and no yes. `prometheus.yml` is not copied here: its job `local-person-health` comes with the move-day file. That job needs `blackbox/blackbox.yml` with the module `health_hub_dsp_auth` first (write the file in place, then `sudo docker restart blackbox-exporter`); without it Eat Me's reading fails and the read-back says so.
3. Put the three files on the alert server and **check the key and token with Pushover before anything uses them** (no message is sent):
   ```bash
   sudo bash -c 'cd /opt/telemetry-stack/grafana/provisioning/secrets
     ans=$(printf "data-urlencode = \"user=%s\"\ndata-urlencode = \"token=%s\"\n" "$(tr -d "[:space:]" < duty-person-to)" "$(tr -d "[:space:]" < duty-person-sender)" |
       curl -sS -m 30 -K - https://api.pushover.net/1/users/validate.json)
     case "$ans" in
       *"\"status\":1"*) echo "PASS: Pushover accepts this key and token" ;;
       *) echo "STOP: not accepted. Pushover said: ${ans:-nothing}"; exit 1 ;;
     esac'
   ```
   `STOP`: go no further (each send Pushover refuses counts against the server's address, and it blocks an address that keeps sending them). `PASS`: write the hours ("Opening hours"), add the two `.env` lines, run the command of step 2 again, then `sudo bash ops/duty-person-readback.sh`: it ends `PASS`. It fails, naming it, while anything is missing: a key, the next line, the hours, an address on the ring list that Prometheus does not watch, or no log line from a server the money rules read (before the move most of those are still missing).
4. On the watcher's server copy the new `watch-observability/` folder with its `opening-hours` file, run `sudo bash install.sh` (it makes the three files, empty, and says `duty person: OFF`), write the values, check them as in step 3 (with `cd /etc/watch-observability`), and run it again: `duty person: ON` and the opening hours.
5. **Do steps 3 and 4 once the moved servers are up, not before** (the move takes servers on the list down on purpose).
6. **See both ways arrive, each confirmed by the person with the time.** Tell them first: both ring.
   - Through Grafana: move the test address aside (the move guide's step "one alert, seen arriving"; the address is watched only once the move-day list is in `prometheus.yml`). After it, `sudo docker logs grafana 2>&1 | grep -i pushover` shows no error.
   - From the watcher, on its server (rings only the person: the temporary folder has no chat address):
     ```bash
     d=$(sudo mktemp -d)
     sudo cp /etc/watch-observability/duty-person-to /etc/watch-observability/duty-person-sender /etc/watch-observability/duty-person-next "$d"/
     sudo env STATE_DIRECTORY="$d" CREDENTIALS_DIRECTORY="$d" WATCH_URL_BASE=http://127.0.0.1:9 WATCH_PERSON_FAILS_NEEDED=1 WATCH_HOURS_FILE=/dev/null \
       bash /usr/local/lib/watch-observability/watch-observability.sh
     sudo rm -r "$d"
     ```
     The last line ends `alerted=0 person=1 body=`.

### What still reaches nobody

- **Live lines that never reach the log store.** On 21 Dec no live line from the network centre or the co-op arrived there (most likely no collector on their server): until the moved servers ship logs, the rules for 7408, Stripe, the signed record and the sign-up cap see nothing. The move's checklist has to show a line from each.
- **Logs that stop arriving** later: every log rule then says nothing.
- **A Stripe account that can list events but not take payments.**
- **The alert server and the watcher's server both down.**
- **An alert server that answers but cannot send** (its way out, its names or Grafana's sending broken): the watcher only asks whether it answers.
- **The way to the person broken** (a wrong or withdrawn key, Pushover down, the phone off or the app signed out): only in Grafana's log and the watcher's journal. See one arrive again now and then.
- **The alert server's address blocked by Pushover** (many refused requests within a few minutes; it stays blocked while they go on: pushover.net/api, read 24 Dec). **Pushover's free limit** is 10,000 messages a month for the account that owns our application.
- **One of the watcher's files deleted** (not emptied) while the person is set up there: systemd then refuses to start the watcher at all. Empty them, never delete them.
- **One person.** If they do not acknowledge (Pushover stops after 50 rings), nobody else is rung.
- **Rings that may be for nothing:** a price fault fixed within its first 15 minutes; the watcher's server unable to reach the alert server for 15 minutes though both are fine.

### Each morning

```bash
cd /opt/telemetry-stack && sudo python3 ops/duty-person-rules-check.py
```

It ends `PASS`, or `RED` naming what failed:
- any person rule whose query fails, sees nothing, logged an evaluation error in Grafana in the last 24 hours, fewer than nine person rules, or a rules file Grafana has not loaded;
- any failed delivery of a message to the phone (Pushover / `local-duty-person-ring`) or to the chat (`local-platform-lead` webhook) in Grafana's last 24 hours of logs, naming which channel failed;
- any service a person alert reads the log of that sent zero `deployment_environment_name="prod"` lines to Loki within its expected window (`global-noc` 26h for daily `BooksCheckTask`, `merchant-coop` 2h for hourly `OrderStatisticsCalculationService`, Eat Me's Hub `merchant` with `service_tenant_name="eatme"` 2h for hourly `DspCoopFleetSyncTask`, and `dsp` with `service_tenant_name="localcoop"` 2h for 30-minute `DspCoopCustomerSyncTask`);
- the live co-op's public `GET https://merchant-mt.generation.one/api/discovery` fetched from inside the Grafana container (checking both outbound HTTPS/DNS and that `signedRecord` is present, signed, and unexpired).

The watcher on `osrm-mt-1` cannot be read from `observability.generation.one`: by default the script prints `not checked here` with the one command Ops runs on `osrm-mt-1` instead:

```bash
sudo journalctl -t watch-observability --since "24 hours ago" --no-pager | grep -E "webhook (answered|file)|could not be (posted|rung)|way answered|next step REFUSED" || true
```

(Pass `--watcher-log <file>` if you have copied that output locally and want the script to check it too.) Any question that could not be asked fails (`RED`), never `ok`. No secret, key, token, webhook URL, or person's address is printed. It is read only and calls no Grafana API (a call with a made-up address would create an admin user). **Do not use the rule's health in Grafana for this:** a person rule shows as healthy while its query fails. Unit tests (Python only, no container): `python3 ops/test-duty-person-rules-check.py`.

### Changing how the person is reached

Write `grafana/duty-person/<way>.yaml` with the same contact point name and uid, another `type` and `settings`, name it in `.env`, recreate Grafana. Rules and the chat stay. A way that needs other values needs a line in the start script too (`docker-compose.yml`). **Then check Grafana came up** (`sudo docker logs grafana`): a contact point file it refuses stops it, and every alert with it. Back: take the `.env` line out and recreate again. For the watcher, `tell` in `watch-observability.sh` is the only thing to change.

### Way back

- **The phone only:** take the `DUTY_PERSON_CONTACTS` line out of `.env`, `sudo docker compose up -d --no-deps --pull never grafana`; on the watcher's server empty the two key files (never delete them) and run `sudo bash install.sh` again.
- **All of it:** Grafana keeps provisioned rules and contact points after their files are gone. Put the earlier `docker-compose.yml` back, delete `local-person-alerts.yaml`, `local-opening-hours.yaml` and `local-duty-person.yaml`, copy `ops/duty-person-way-back.yaml` into `grafana/provisioning/alerting/`, run `sudo docker compose up -d --no-deps --force-recreate --pull never grafana`, check Grafana is up, then delete that copy. (Never delete those three under the new `docker-compose.yml`: the container then cannot start.) Going back on the courier or held-order alerts too: do this first.

### Proof

`python3 ops/duty-person-proof.py` (Docker with the compose plugin, `openssl`, this repo's git history; about two hours in one go, never timed; a second copy with another `PROOF_TAG` and `--only` list runs beside it) starts throwaway Grafana 12.3.0, Loki, Prometheus, a receiver in place of our chat and a stand-in for Pushover on networks with no route out, and shows who is rung and when: the shipped 15 minutes, open, closed and at opening. Each switch-off must turn it red for its own reason. It also runs the watcher's tests and their switch-offs. It pushes no line until Grafana uses the routing from the files, is red for a run where that is not shown, and keeps each run's Grafana log and what the stand-ins received in the folder it prints.

## An order the restaurant did not accept (Local)

Added 24 Dec 2026 (T-1224, finish-list row 5). When nobody presses Accept, Eat Me's Hub cancels the order 3 min 30 s after it was placed and refunds it, and wrote only an Information line: nobody outside the kitchen heard. Now **the restaurant person** (whoever answers restaurants while Eat Me is open) is rung for each such order, so they can ring the kitchen before the next customer is let down too. The first customer is still let down: the alert comes about 5 minutes after the order was placed (worked out, not measured).

- **Rule:** `local-unaccepted-order`, in `grafana/provisioning/alerting/local-restaurant-order-alerts.yaml`. It matches the whole text `Scheduled cancel applied, Placed -> Ending` (G1.Merchant.Hub `OrderStateService.CancelScheduledOrder`). An unpaid order that runs out (`PendingPayment -> Ending`) and an order the kitchen rejects (another line) do not set it off. Window 10 minutes, `for: 0s`, `noDataState: OK`, `execErrState: Error`.
- **One message per order.** The log hides the order's id, so two lines can be identical, and lines of one Hub often share one millisecond. Each line's `observed_timestamp` (nanoseconds) becomes the label `cancelled_at`, and both routes group by it: a second order is sent while the first alert is still open. No "resolved" message. `repeat_interval` (4 h) is longer than the window, so one order is sent once.
- **Who gets it:** Eat Me's live lines (tenant `eatme`, named in the query and in the route) go to the contact point `restaurant-person`. Test box lines go to our own alert chat, marked TEST. Another restaurant, or the rule failing (no `cancelled_at`), falls to the top route: our own alert chat, never the person. It never reaches the fleet's duty person.
- **What it says** (Pushover, rings until acknowledged): "Eat Me didn't accept an order and it was cancelled. Ring them now: is the kitchen tablet signed in?" and "Open Orders on the kitchen screen: the newest one marked Cancelled is it." No order number, no customer detail.
- **Works only with the kitchen screen that moves** (v2.3.0-dev.4 or later): the old screen (2.2.2) rejects by itself and leaves another line.

### Settings (on the alert server, never in git)

| What | Where |
|---|---|
| The restaurant person's Pushover user key | `grafana/provisioning/secrets/restaurant-person-to` (`root:root`, `0640`) |
| Our Pushover application token | the same `duty-person-sender` as the duty person (README, "A person as second receiver") |
| The switch, last | `.env`: `RESTAURANT_PERSON_CONTACTS=./grafana/restaurant-person/pushover.yaml` |

- Without the `.env` line the person's copy goes only to `alert-sink`, which logs one line without the text; Grafana's log says `restaurant person: OFF`. With it and both files filled: `restaurant person: ON`. With a file missing: `restaurant person: NOT REACHED`, and Grafana still starts.
- **Another way of reaching them** (decided Mon 28 Dec): write `grafana/restaurant-person/<way>.yaml` with the same name and uid and another `type` and `settings`, name it in `.env`, recreate Grafana. The rule and routes stay.
- **Another restaurant:** its tenant in the query and in the route, and the text must name the restaurant.

### Roll-out and way back

The move page is `arc/briefs/unaccepted-order-alert-move-1224.md` in the Local One workspace (how it goes on, how it is seen arriving on dev1, what is read back at the move). **Way back:** take the `.env` line out; for all of it, put the earlier `docker-compose.yml` and `local-live-alerts.yaml` back, delete `local-restaurant-order-alerts.yaml` and `local-restaurant-person.yaml`, copy `ops/unaccepted-order-way-back.yaml` into `grafana/provisioning/alerting/` for one start (`sudo docker compose up -d --no-deps --force-recreate --pull never grafana`), check Grafana is up, then delete that copy.

### Proof

`python3 ops/unaccepted-order-proof.py` (Docker with the compose plugin, `openssl`, this repo's git history; about 45 minutes, never timed): each variant gets its own throwaway Loki, Grafana 12.3.0, a stand-in for Pushover and one for our chat, on a network with no route out. It covers one order, two 2 minutes apart, three within a minute, **two in the same millisecond**, 30 quiet minutes, the lines that must stay quiet, a test box line, Loki lost, not set up, key missing and the way back (11 green), and 10 switch-offs that must each be red for their own case. It pushes no line until Grafana uses the routing from the files, is red for a run where that is not shown, and keeps each run's Grafana log and what the stand-ins received in the folder it prints.

## Watching the watcher

Added 11 Dec 2026 (T-1211, master plan part 09 step 1). The live alerts above can't announce their own death: if Grafana or Prometheus stops, nothing is sent. So a second, tiny check runs from another Local-owned server and watches them, and this stack watches it back.

```
osrm-mt-1 (timer, every 5 min) --GET /cgi-bin/status--> observability :3216 (watch-status)
                               --POST /cgi-bin/beat---> "I ran"
observability Prometheus --probes every minute--> watch-status /cgi-bin/heartbeat
```

- **`watch-status`** (this compose file; folder `watch-status/`): a status page plus one heartbeat write (`beat` stores the time of the watcher's last run in a tmpfs). busybox httpd from the Prometheus image already on the box, no new tool. `/cgi-bin/status` answers 200 only when Grafana's health route is ok, Prometheus is ready and the newest `local-probes` sample is younger than 3 minutes; else 503. The body is words and a number (`grafana=ok prometheus=ready probe_age_s=7`), no versions, no config. `/cgi-bin/beat` (POST) records the time the watcher last ran; `/cgi-bin/heartbeat` answers 200 while that is under 10 minutes old (and for 15 minutes after the container starts), else 503. Published on 3216; `watch-status/httpd.conf` lets in only osrm-mt-1 (57.131.31.165) and this stack's Docker network.
- **The watcher** (`watch-observability/`, installed on osrm-mt-1 by `install.sh`): a systemd timer every 5 minutes. After **3 failures in a row** (HTTP not 200, or no answer) it posts **once** to the same Arc webhook the Grafana alerts use (JSON `status`, `title`, `message`), and **once** when the status page answers 200 again. A post that is refused is retried on the next run and is not repeated once it has gone through. The webhook URL is read from a root-only file (`/etc/watch-observability/webhook-url`, filled from the Vault item `local-live-alerts-webhook-url`) as a systemd credential, put into a private curl config file, never on a command line, in the journal or in a message. Its state: `sudo cat /var/lib/watch-observability/last-check`; its log: `sudo journalctl -t watch-observability`.
- **The other way:** Prometheus probes `watch-status`'s heartbeat as a target (`kind=watcher-heartbeat`), so the existing rule "Local service not answering" alerts when the watcher's timer has been quiet for about 13 minutes. The target is commented out in `prometheus.yml` until the watcher is installed on osrm-mt-1 (switch it on in the same change as the install; the page answers 200 for 15 minutes after the container starts, then needs a beat). Anything on osrm-mt-1 or in the stack's Docker network can POST a beat, so a faked beat could hide a dead watcher; both are ours, so that risk is accepted.
- **Tests:** `bash watch-observability/test/test.sh` (a fake status page and a fake webhook on loopback; needs bash, curl, jq, python3).
- **The person (T-1224):** with their two files filled in, the watcher also rings them after 15 minutes while Eat Me is open, straight from this server, so it does not depend on the Arc host ("A person as second receiver of our own alerts").
- **Not covered:** both observability and osrm-mt-1 dying at once. Planned that way (two servers, two failures).
- **To rotate the webhook URL:** write the new value into `grafana/provisioning/secrets/local-live-alerts-webhook-url` on observability and restart Grafana, **and** into `/etc/watch-observability/webhook-url` on osrm-mt-1 (read at each run, no restart needed).
- **To remove it:** on osrm-mt-1 `sudo systemctl disable --now watch-observability.timer`, delete `/etc/systemd/system/watch-observability.*`, `/usr/local/lib/watch-observability`, `/etc/watch-observability` and `/var/lib/private/watch-observability` (and its symlink `/var/lib/watch-observability`), then `sudo systemctl daemon-reload`; on observability remove the `watch-status` service and the `watcher-heartbeat` target (HUP Prometheus) and `docker rm -f watch-status`.

## Silent service log alerts (Local)

Added December 2026, after prod Loki received no lines from `merchant-coop`, `global-noc`, `dsp-coop` or `search` for 29 days with no alert (likely no `fb-otel-collector` on `srv2`).

- **Rule file:** `grafana/provisioning/alerting/local-silent-service-alerts.yaml`, group `local-silent-services`, folder "Local live alerts", `interval: 5m`, `uid: local-silent-service`. Provisioned alongside `local-live-alerts.yaml` and `local-critical-log-alerts.yaml` via the `./grafana/provisioning:/etc/grafana/provisioning` mount in `docker-compose.yml`, so Grafana loads it automatically on restart (`sudo docker restart grafana`).
- **Paused before the move:** shipped with `isPaused: true` so merging or pulling before the move does not page for the `srv2` services that have never shipped yet. Switch `isPaused` to `false` on the move checklist once every moved live box runs `fb-otel-collector` and has sent at least one `deployment_environment_name="prod"` line per expected service to Loki, then restart Grafana.
- **Quiet time (`26h`, ONE operational value):** set once in `count_over_time({deployment_environment_name="prod", service_name=~".+"}[26h])` with `for: 0s`. Reason: among the services with periodic `Information` logs in Production, Global NOC's daily `BooksCheckService` has the longest normal gap (~24h), plus a 2h margin for tick jitter and retries. Local Ops verifies real 30-day max gaps in Loki for the five listed services before unpausing.
- **Expected services and boxes (ONE list in the rule):** `merchant` (`apt2,apt3,apt4`), `merchant-coop` (`srv2`), `global-noc` (`srv2`), `dsp` (`cmt`), `search` (`srv2`). `dsp-coop` and `radiate` are NOT watched by this rule because they log nothing when idle; nothing notices if those two stop sending logs (their front doors are probed by `local-probes` and Radiate by the heartbeat watcher). The `box` label is cosmetic (Loki has no box label): `merchant` (`apt2`, `apt3`, `apt4`) is one `service_name`, so the rule fires only when all boxes of that service are silent; a lost collector on one `apt` box is invisible. Live lines carry `service_name` and `deployment_environment_name` (and `service_tenant_name` on `merchant` and `dsp`). A service absent from that list will not alert when silent; add or remove a service by editing one `label_replace(vector(0), ...)` line in the file and restarting Grafana.
- **Fail closed and routing:** `noDataState: Alerting` and `execErrState: Alerting`. Label `team: local-platform` (no `env: test`) routes through `local-live-alerts.yaml` to the `local-platform-lead` contact point on the 4-hourly live route (same contact point as the money alerts). Because the rule carries no `instance` label and the policy groups by `['alertname', 'instance']`, a whole-Loki outage pages once (either one `DatasourceError`/`DatasourceNoData` alert or one webhook POST batching all 5 silent services).

## A service that keeps answering 503 (Local)

Added 27 Dec 2026 (after launch, T-1222). Written; **not run**. A store fault that is thought to be short answers 503 with `Retry-After: 60` and logs an Error, not a Critical, so nothing told anyone while a service did that for an hour.

- **Rule:** `grafana/provisioning/alerting/local-service-503-alerts.yaml`, uid `local-service-503`. It counts the line Platform Core writes for every answer of 500 or above, `HTTP <method> <route> -> 503 failed: ...`, per service, environment and tenant.
- **Seen:** `merchant`, `merchant-coop`, `dsp`, `global-noc` and `search` by that line. The merchant co-op answers some 503s outside its request log (payment results from the NOC, `POST api/payments/webhook`), so two Errors count there too: "Membership store fault during PartyNetworkDiscoveryLookup ... refusing the request with 503" and "Server misconfiguration: ... answering 503". The same "Membership store fault" with another stage has a request line beside it and is not counted again. If G1.Coop.Common changes those words, change the rule.
- **When it rings:** 3 or more such answers in **each** of seven 2-minute stretches in a row: more than one a minute, for over 10 minutes. A steady fault rings about 12 to 14 minutes after it starts. A service that says "not ready" rings with no customer at all, from its own image health check. A restart is over long before.
- **One client can ring it, on purpose.** Our own .NET clients ask again up to 3 times within seconds, whatever `Retry-After` says, so one call can write 4 lines; one such call in every stretch rings. A route that still answers 503 to a real caller after 10 minutes is a fault worth seeing while there is little traffic. A caller that does wait the 60 seconds gives 2 a stretch and does not ring.
- **Who hears:** our own alert chat (`team=local-platform`, the live route, again every 4 hours). Nobody's phone. Test servers (`deployment_environment_name="dev"`) are not counted.
- **"Resolved"** comes about 17 to 24 minutes after the 503s stop or become rare. It does not mean the cause is fixed.
- **A "resolved" that comes with a `DatasourceError` means nothing:** Loki did not answer, so Grafana lost sight of the service; it may still be answering 503.
- **Not seen:** Radiate; the delivery co-op (`dsp-coop`) writes no request line, so only its own "refusing the request with 503" Error counts (change the rule when it gets the line); a 503 from Traefik or nginx in front of a stopped service ("not answering" above has that); a fault on a rarely used call (fewer than 3 in a stretch); a service whose logs do not reach Loki. One held payment result the merchant co-op keeps refusing gives about 3 lines a stretch in its first hour (the held task once a minute, the Stripe catch-up every 2 minutes), so it may ring here, and alert 7408 rings first.
- **Paused** (`isPaused: true`). After the move, once each moved server's lines are seen in Loki: set `isPaused: false` in the file on the alert server, `sudo docker restart grafana`, and read in Grafana that the rule is healthy. **Way back:** `isPaused: true` again and restart Grafana. Taking the rule out for good needs a `deleteRules` entry for its uid: Grafana keeps a provisioned rule when its file goes.
- **Before planned work** that answers 503 for long, set a silence on the rule's name.
- **Proof:** `python3 ops/service-503-proof.py` on a box with Docker (on build1 inside Docker's network namespace). Never run yet. Stopped by Ctrl-C or a plain `timeout`, it still removes its containers; after a `kill -9`, remove what `docker ps -aq --filter label=t1222-503` lists.

## License

MIT
