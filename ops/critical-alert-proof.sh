#!/usr/bin/env bash
# Proof of the Critical log alert rules WITHOUT paging anyone (T-1219, reworked in T-1220). Run ON the observability box
# (needs `sudo docker`, python3 with PyYAML, a copy of this repo's ops/ and grafana/ folders).
#
#   critical-alert-proof.sh up   <old-rules.yaml> <new-rules.yaml>   start the throwaway stack
#   critical-alert-proof.sh push [row ...]                           push the synthetic rows (ops/synthetic-critical-lines.py)
#   critical-alert-proof.sh show                                     what the OLD and the NEW rules did, per row
#   critical-alert-proof.sh check [--resolved]                       PASS/FAIL per row for the NEW rules
#   critical-alert-proof.sh down                                     remove everything, including the copies of the real database
#
# Why a throwaway LOKI as well as a throwaway Grafana: the real Grafana reads the real Loki with these same rules and a real
# webhook, so a synthetic Fatal line pushed into the real Loki would page a person. Here the Loki is a new container of the same
# image and config, the two Grafanas (one per rules file) are the same image started from a COPY of the real database, and all
# of them sit on a Docker network with no route out (--internal), so even a stray copy of the real webhook address in the
# database copy cannot reach anyone. Before anything starts the script checks the network really is internal; after the Grafanas
# are up it checks every string in each one's alerting config, and nothing is pushed unless all of them are its throwaway receiver.
# The copy of the real database holds users, tokens and encrypted secrets: it is made readable by Grafana's user only (uid 472),
# the work dir is mode 700, and any failure while starting removes everything again (trap).
set -euo pipefail
W=/tmp/t1220-proof; NET=t1220-net; HERE=$(cd "$(dirname "$0")" && pwd)
D() { sudo -n docker "$@"; }
G() { D exec "t1220-grafana-$1" curl -s -H 'X-Forwarded-Email: ops@generation.one' "http://127.0.0.1:3000$2"; }
case "${1:-}" in
up)
  OLD=$(readlink -f "$2"); NEW=$(readlink -f "$3")
  [ -e "$W" ] && { echo "$W exists: run '$0 down' first"; exit 1; }
  IMG_G=$(D inspect grafana --format '{{.Image}}'); IMG_L=$(D inspect loki --format '{{.Image}}')
  mkdir -p "$W"; chmod 700 "$W"; D network create --internal $NET >/dev/null
  trap 'echo "up failed: tearing down"; "$0" down' ERR
  [ "$(D network inspect $NET --format '{{.Internal}}')" = true ] || { echo "network $NET is not internal"; exit 1; }
  sudo -n cat /opt/telemetry-stack/loki-config.yaml > $W/loki-config.yaml
  D run -d --name t1220-loki --network $NET --memory 512m --tmpfs /tmp/loki:rw,mode=1777,size=300m \
    -v $W/loki-config.yaml:/etc/loki/local-config.yaml:ro "$IMG_L" -config.file=/etc/loki/local-config.yaml >/dev/null
  for v in old new; do
    mkdir -p $W/$v/prov/alerting $W/$v/prov/datasources $W/$v/www/cgi-bin $W/$v/data
    sudo -n cp -a /var/lib/docker/volumes/telemetry-stack_grafana_storage/_data/. $W/$v/data/; sudo -n chown -R 472:0 $W/$v/data; sudo -n chmod -R u+rwX,go-rwx $W/$v/data
    sudo -n cat /opt/telemetry-stack/grafana/provisioning/datasources/all.yaml | sed 's#http://loki:3100#http://t1220-loki:3100#' > $W/$v/prov/datasources/all.yaml
    cp "$([ $v = old ] && echo "$OLD" || echo "$NEW")" $W/$v/prov/alerting/local-critical-log-alerts.yaml
    cat > $W/$v/prov/alerting/contact.yaml <<EOF
apiVersion: 1
contactPoints:
  - orgId: 1
    name: local-platform-lead
    receivers:
      - uid: local-platform-lead-webhook
        type: webhook
        disableResolveMessage: false
        settings:
          url: http://t1220-recv-$v:8080/cgi-bin/alert
          httpMethod: POST
policies:
  - orgId: 1
    receiver: grafana-default-email
    group_by: ['grafana_folder', 'alertname']
    routes:
      - receiver: local-platform-lead
        object_matchers:
          - ['team', '=', 'local-platform']
          - ['env', '=', 'test']
        group_by: ['alertname', 'instance']
        group_wait: 30s
        group_interval: 5m
        repeat_interval: 24h
      - receiver: local-platform-lead
        object_matchers:
          - ['team', '=', 'local-platform']
        group_by: ['alertname', 'instance']
        group_wait: 30s
        group_interval: 5m
        repeat_interval: 4h
EOF
    # one file per POST: two posts that arrive together would interleave in a single appended log (busybox cat writes in 8 KB pieces)
    mkdir -p $W/$v/www/cgi-bin $W/$v/www/posts
    printf '#!/bin/sh\necho "Content-type: text/plain"; echo\ncat > /www/posts/$(date -u +%%s).$$\necho ok\n' > $W/$v/www/cgi-bin/alert
    chmod 755 $W/$v/www/cgi-bin/alert; chmod 777 $W/$v/www $W/$v/www/posts
    D run -d --name t1220-recv-$v --network $NET --memory 32m --entrypoint /bin/httpd -v $W/$v/www:/www prom/prometheus -f -v -p 8080 -h /www >/dev/null
    D run -d --name t1220-grafana-$v --network $NET --memory 512m \
      -e GF_AUTH_PROXY_ENABLED=true -e GF_AUTH_PROXY_HEADER_NAME=X-Forwarded-Email -e GF_AUTH_PROXY_HEADER_PROPERTY=email \
      -e GF_SMTP_ENABLED=false -e GF_AUTH_PROXY_AUTO_SIGN_UP=true -e GF_USERS_AUTO_ASSIGN_ORG_ROLE=Admin -e GF_USERS_ALLOW_SIGN_UP=false \
      -v $W/$v/data:/var/lib/grafana -v $W/$v/prov:/etc/grafana/provisioning "$IMG_G" >/dev/null
  done
  for i in $(seq 1 60); do sleep 2; c=$(D run --rm --network $NET --entrypoint curl "$IMG_G" -s -o /dev/null -w '%{http_code}' http://t1220-loki:3100/ready || true); [ "$c" = 200 ] && break; done; echo "loki ready=$c after ~$((i*2)) s"
  [ "$c" = 200 ] || { echo "loki never became ready (last answer: $c)"; exit 1; }
  for v in old new; do
    for i in $(seq 1 60); do sleep 2; c=$(D exec t1220-grafana-$v curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:3000/api/health || true); [ "$c" = 200 ] && break; done; echo "grafana-$v health=$c after ~$((i*2)) s"
    # GUARD: every address in this Grafana's alerting config must be its own throwaway receiver, or nothing is pushed.
    # An email integration cannot send while Grafana's SMTP is off; a webhook must point at this Grafana's own receiver.
    # (the throwaway Grafana is started with GF_SMTP_ENABLED=false; read it back from the container, the admin API needs a server admin)
    SMTP=$([ "$(D inspect t1220-grafana-$v --format '{{range .Config.Env}}{{println .}}{{end}}' | grep -c '^GF_SMTP_ENABLED=false$')" = 1 ] && echo false || echo '?')
    G $v /api/alertmanager/grafana/config/api/v1/alerts | SMTP_ENABLED=$SMTP python3 -c "
import json,os,sys
want='http://t1220-recv-$v:8080/'; urls=[]
def walk(o):
    if isinstance(o,dict):
        for x in o.values(): walk(x)
    elif isinstance(o,list):
        for x in o: walk(x)
    elif isinstance(o,str) and '://' in o: urls.append(o)      # every address-like string anywhere in the config, not only the key 'url'
cfg=json.load(sys.stdin); walk(cfg)
kinds=sorted({c.get('type') for r in cfg.get('alertmanager_config',{}).get('receivers',[]) for c in r.get('grafana_managed_receiver_configs',[])})
problems=['address not the throwaway receiver: '+u for u in urls if not u.startswith(want)]
if not any(u.startswith(want) for u in urls): problems.append('no throwaway receiver address found')
for k in kinds:
    if k=='webhook': continue
    if k=='email' and os.environ['SMTP_ENABLED']=='false': continue
    problems.append('integration type %s can send (smtp enabled=%s)' % (k, os.environ['SMTP_ENABLED']))
print('  guard grafana-$v: integrations %s, smtp enabled=%s, %d address(es), problems: %s' % (kinds, os.environ['SMTP_ENABLED'], len(urls), problems or 'none'))
sys.exit(1 if problems else 0)" || { echo "GUARD FAILED for grafana-$v: tearing down"; "$0" down; exit 1; }
  done
  for v in old new; do G $v /api/v1/provisioning/alert-rules | python3 -c "import json,sys;r=json.load(sys.stdin);print('  grafana-$v rules:',len(r),sorted(x['uid'] for x in r if x['uid'].startswith('local-critical')))"; done ;;
push)
  IP=$(D inspect t1220-loki --format '{{(index .NetworkSettings.Networks "'$NET'").IPAddress}}'); shift
  python3 "$HERE/synthetic-critical-lines.py" "http://$IP:3100" dev "$@" ;;
show)
  echo "=== OLD rules (origin/master, T-1219) ==="; python3 "$HERE/check-critical-alert-proof.py" $W/old/www/posts --show
  echo; echo "=== NEW rules ==="; python3 "$HERE/check-critical-alert-proof.py" $W/new/www/posts --show
  echo; for v in old new; do echo "webhook posts to the throwaway receiver ($v): $(ls $W/$v/www/posts | wc -l)"; done ;;
check) shift; python3 "$HERE/check-critical-alert-proof.py" $W/new/www/posts "$@" ;;
down)
  for n in t1220-grafana-old t1220-grafana-new t1220-recv-old t1220-recv-new t1220-loki; do D rm -f $n >/dev/null 2>&1 || true; done
  D network rm $NET >/dev/null 2>&1 || true
  case "$W" in /tmp/t1220-proof) [ -d "$W" ] && sudo -n python3 -B -c "import shutil;shutil.rmtree('$W')" ;; esac; echo "removed" ;;
*) sed -n 2,14p "$0"; exit 2 ;;
esac
