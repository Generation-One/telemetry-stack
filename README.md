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

- **Probes:** `blackbox-exporter` (internal, no port). Prometheus job `local-probes` in `prometheus.yml` sends each target once a minute (39 live targets, plus the watcher's heartbeat below): the route server (a real Malta route that must return `"code":"Ok"`), each live box's front door (`/debug/healthz`), srv2's shared services (NOC, Search, both co-ops), every DSP and every Merchant Hub (`/api/health/status`). Modules are in `blackbox/blackbox.yml`.
- **Alerts:** `grafana/provisioning/alerting/local-live-alerts.yaml`, folder "Local live alerts" in Grafana's alert list. One rule, one alert per target, firing after 3 minutes down and resolving when the target answers again. Labels: `box`, `kind`, `instance`.
- **Delivery:** contact point `local-platform-lead` (Grafana webhook, default JSON with `status`, `title`, `message`), routed by the label `team=local-platform`, one notification per target, repeated every 4 hours while down, and once more when it resolves. It posts to an Arc webhook that wakes Local's Platform lead. The webhook address is the secret: it lives only in `grafana/provisioning/secrets/local-live-alerts-webhook-url` on the box (root-owned, git-ignored), read through `$__file{...}`; its source copy is in Arc's Vault. Grafana reads it at start, so restart Grafana after rotating it.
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
- **Silences:** a known, accepted reason is silenced **by check name and reason code, on named targets only, with a date**; any other Unhealthy required check on the same target still alerts. They are the modules `health_hub_dsp_none`, `health_hub_dsp_none_coop_none` and `health_dsp_empty`, and the target lists under their comments in `prometheus.yml`. Each is a fact about a live restaurant, not about alerting: the Merchant lead says when one comes off. To remove one: move its targets to `health_strict` (or a narrower module) in `prometheus.yml`, HUP Prometheus, and the next probe tells you what it was hiding.
- **Tests:** `sudo bash blackbox/test/test.sh` on a box with Docker (it starts the stack's blackbox version and a throwaway web server on a throwaway network, probes canned bodies through each module). For a Docker-free local check of the CEL expressions, fixtures, Prometheus job references, and Grafana alert rules: `node --test blackbox/test/verify-config.mjs` (Node 22+). Run them before changing a module.
- **The test box (dev1, `env=test`):** jobs `dev1-probes` (front door, NOC, both co-ops and Search on `/health/ready`, DSPs and Hubs answering), `dev1-health` (the Hubs and DSPs read for Unhealthy, with dev1b's DSP silenced like apt2's two), and `dev1-books-check` (below). Rules in group `local-test-box`: **"Local test box (dev1) service not answering"** (5 minutes: Radiate deploys to dev1 all the time), **"Local test box (dev1) service reports Unhealthy"** (15 minutes), **"Local test box (dev1) books check reports Unhealthy"** (15 minutes), and **"Local test box (dev1) books check reports Degraded"** (1 hour). All carry `env=test`, and the notification policy has a first route for `env=test` with `repeat_interval: 24h` to the same contact point, because tests break dev1 on purpose.
- **Daily books check (09 step 11a, paired with `G1.Noc.Global` PR #31):** jobs `local-books-check` (`https://noc.generation.one/api/health/status`) and `dev1-books-check` (`https://fogbox-dev1.generation.one/global-noc/api/health/status`) probe the NOC's `BOOKS_CHECK` item through two CEL modules in `blackbox/blackbox.yml`:
  - `health_books_unhealthy` → Grafana rule `local-books-check-unhealthy` ("Local books check reports Unhealthy", **15 minutes**, `severity=critical`, group `local-books-check`; test box: `local-testbox-books-unhealthy`): fires on `BOOKS_CHECK` `Unhealthy` (`BOOKS_CHECK_GAP` or `BOOKS_CHECK_ERROR`), any unrecognized status, or a missing/malformed `BOOKS_CHECK` item. Stays quiet on `Healthy`, `Degraded`, `Unknown`, or when only `DB_CONNECTED` is `Unhealthy`.
  - `health_books_degraded` → Grafana rule `local-books-check-degraded` ("Local books check reports Degraded", **1 hour**, `severity=warning`, group `local-books-check`; test box: `local-testbox-books-degraded`): fires on `BOOKS_CHECK` `Degraded` (`BOOKS_CHECK_STALE` > 36h in `BooksCheckHealthCheckProvider`, `BOOKS_CHECK_NO_REPORT`, or `BOOKS_CHECK_STORE_ERROR`) or stuck `Unknown`. Passes on `Unhealthy` so a books gap never fires two alerts.
  - Before `G1.Noc.Global` PR #31 is deployed to a box, `/api/health/status` returns 404, blackbox skips CEL (`probe_failed_due_to_cel == 0`), and neither rule false-alerts. Once PR #31 deploys, both probes activate without another config change.
- **Search:** the live Search on srv2 runs 2.x and stays on `/openapi/schema.json` (job `local-probes`) until a 3.x Search is live there. dev1's own Search is 3.0.0-dev.4 and answers `/health/ready`, so it is probed there.
- **To make a dev1 service Unhealthy on purpose:** point its co-op entry at nothing or switch the entry off. The Hub treats an entry as active only while `isEnabled`, `isSubscribed` and `utcLastSynced` is within 18 hours, so stopping the co-op takes up to 18 hours to show; changing the entry's `isEnabled` shows at the Hub's next 5-minute recheck. Put it back as soon as the rule has fired.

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
- **Not covered:** both observability and osrm-mt-1 dying at once. Planned that way (two servers, two failures).
- **To rotate the webhook URL:** write the new value into `grafana/provisioning/secrets/local-live-alerts-webhook-url` on observability and restart Grafana, **and** into `/etc/watch-observability/webhook-url` on osrm-mt-1 (read at each run, no restart needed).
- **To remove it:** on osrm-mt-1 `sudo systemctl disable --now watch-observability.timer`, delete `/etc/systemd/system/watch-observability.*`, `/usr/local/lib/watch-observability`, `/etc/watch-observability` and `/var/lib/private/watch-observability` (and its symlink `/var/lib/watch-observability`), then `sudo systemctl daemon-reload`; on observability remove the `watch-status` service and the `watcher-heartbeat` target (HUP Prometheus) and `docker rm -f watch-status`.

## License

MIT
