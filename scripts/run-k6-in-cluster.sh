#!/usr/bin/env bash
# Runs loadtest/checkout-slo.js as a Kubernetes Job next to the service, so latency
# is measured inside the cluster rather than across the internet from the CI runner.
# Exits non-zero if k6 thresholds (the SLOs) fail.
#
#   bash scripts/run-k6-in-cluster.sh [namespace] [service] [rate] [duration]
#   JOB_NAME=background-load NO_WAIT=1 ...   start it and return immediately (background load)
set -euo pipefail

NS=${1:-payments}
SVC=${2:-payments}
RATE=${3:-30}
DURATION=${4:-1m}
K6_IMAGE=${K6_IMAGE:-grafana/k6:2.4.0}
JOB=${JOB_NAME:-k6-slo-gate}

kubectl -n "$NS" delete job "$JOB" --ignore-not-found --wait=true
kubectl -n "$NS" create configmap k6-script --from-file=checkout-slo.js=loadtest/checkout-slo.js \
  --dry-run=client -o yaml | kubectl apply -f -

kubectl -n "$NS" apply -f - <<EOF
apiVersion: batch/v1
kind: Job
metadata:
  name: $JOB
spec:
  backoffLimit: 0
  ttlSecondsAfterFinished: 600
  template:
    spec:
      restartPolicy: Never
      securityContext:
        runAsNonRoot: true
        runAsUser: 12345
      containers:
        - name: k6
          image: $K6_IMAGE
          args: ["run", "-e", "BASE_URL=http://$SVC.$NS.svc.cluster.local", "-e", "RATE=$RATE",
                 "-e", "DURATION=$DURATION", "/scripts/checkout-slo.js"]
          resources:
            requests: { cpu: 200m, memory: 128Mi }
            limits: { memory: 512Mi }
          volumeMounts:
            - { name: script, mountPath: /scripts }
      volumes:
        - name: script
          configMap: { name: k6-script }
EOF

if [ -n "${NO_WAIT:-}" ]; then
  echo "started $JOB in the background"
  exit 0
fi

echo "Waiting for $JOB to finish..."
for _ in $(seq 1 240); do
  succeeded=$(kubectl -n "$NS" get job "$JOB" -o jsonpath='{.status.succeeded}')
  failed=$(kubectl -n "$NS" get job "$JOB" -o jsonpath='{.status.failed}')
  if [ "${succeeded:-0}" = "1" ] || [ "${failed:-0}" -gt 0 ]; then
    break
  fi
  sleep 5
done

kubectl -n "$NS" logs "job/$JOB" --tail=60
if [ "$(kubectl -n "$NS" get job "$JOB" -o jsonpath='{.status.succeeded}')" != "1" ]; then
  echo "FAIL: k6 SLO gate did not pass"
  exit 1
fi
echo "ok:   k6 SLO gate passed inside the cluster"
