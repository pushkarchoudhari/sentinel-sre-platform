#!/usr/bin/env bash
# Checks the monitoring pipeline end to end on the kind cluster:
#   service -> ServiceMonitor -> Prometheus -> recording rules -> alerts, and Grafana.
# Run after traffic has been sent (e.g. the k6 SLO gate). Exits non-zero on failure.
set -euo pipefail

PROM=${PROM_URL:-http://localhost:9090}
GRAFANA=${GRAFANA_URL:-http://localhost:3000}
TIMEOUT=${TIMEOUT_SECONDS:-180}

# Runs an instant PromQL query and prints the first value, or "none".
query() {
  curl -fsG "$PROM/api/v1/query" --data-urlencode "query=$1" |
    python3 -c 'import sys, json; r = json.load(sys.stdin)["data"]["result"]; print(r[0]["value"][1] if r else "none")'
}

# Retries a check until it passes or TIMEOUT expires.
wait_for() {
  local description=$1 check=$2 deadline=$((SECONDS + TIMEOUT))
  until eval "$check"; do
    if ((SECONDS > deadline)); then
      echo "FAIL: $description"
      return 1
    fi
    sleep 5
  done
  echo "ok:   $description"
}

wait_for "Prometheus scrapes 2 payment-service pods" \
  '[ "$(query "count(up{service=\"payments\"} == 1)")" = "2" ]'

wait_for "SLO rules are loaded" \
  'curl -fs "$PROM/api/v1/rules" | grep -q "PaymentAvailabilityBudgetBurnFast"'

wait_for "Availability SLI is recorded (5m window)" \
  '[ "$(query "slo:sli_error:ratio_rate5m{slo=\"availability\"}")" != "none" ]'

wait_for "Latency SLI is recorded (5m window)" \
  '[ "$(query "slo:sli_error:ratio_rate5m{slo=\"latency\"}")" != "none" ]'

echo "      availability error ratio (5m): $(query 'slo:sli_error:ratio_rate5m{slo="availability"}')"
echo "      latency error ratio (5m):      $(query 'slo:sli_error:ratio_rate5m{slo="latency"}')"
echo "      p99 latency (s, 5m):           $(query 'histogram_quantile(0.99, sum by (le) (rate(payment_checkout_duration_seconds_bucket[5m])))')"

if [ "${EXPECT_LEDGER:-postgres}" = "postgres" ]; then
  wait_for "Ledger is backed by Postgres" \
    '[ "$(query "max(payment_ledger_pool_size{backend=\"postgres\"})")" != "none" ]'
  wait_for "Prometheus scrapes both Postgres instances (CloudNativePG)" \
    '[ "$(query "count(up{job=\"payments/ledger\"} == 1)")" = "2" ]'
  echo "      ledger connection wait p99 (s, 5m): $(query 'histogram_quantile(0.99, sum by (le) (rate(payment_ledger_acquire_seconds_bucket[5m])))')"
  echo "      ledger write p99 (s, 5m):           $(query 'histogram_quantile(0.99, sum by (le) (rate(payment_ledger_write_seconds_bucket[5m])))')"
fi

firing=$(query 'count(ALERTS{alertname=~"Payment.*", alertstate="firing"})')
if [ "$firing" != "none" ]; then
  echo "FAIL: $firing payment alerts are firing on a healthy service"
  curl -fsG "$PROM/api/v1/query" --data-urlencode 'query=ALERTS{alertname=~"Payment.*"}'
  exit 1
fi
echo "ok:   no payment alerts firing"

wait_for "Grafana has loaded the SLO dashboard" \
  'curl -fs -u admin:admin "$GRAFANA/api/dashboards/uid/payment-slo" > /dev/null'

echo "All observability checks passed."
