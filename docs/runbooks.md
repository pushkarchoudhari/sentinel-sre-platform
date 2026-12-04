# Runbooks

One section per alert. Each alert's `runbook_url` links here.

Useful links on the kind cluster: Prometheus `localhost:9090`, Grafana `localhost:3000`
(dashboard "Payment service SLOs"), payment-service `localhost:8080`.

---

## PaymentAvailabilityBudgetBurn

Fires as `...Fast` (severity `page`) or `...Slow` (severity `ticket`).

**What it means:** the share of checkouts returning 5xx is high enough to spend the 30-day
error budget (0.5% of requests) early. Fast = gone in about 2 days at this rate. Slow =
gone before the 30 days are up.

**Customer impact:** payments are failing. Every failed checkout is lost or retried revenue.

**Check:**

1. Grafana → "Checkout rate by outcome": how big is the `server_error` share, and since when?
   503s with `ledger_unavailable` in the logs mean no database connection was available within
   `ledger.acquire_timeout_ms`: the pool is exhausted or Postgres is down (see the latency runbook, step 3).
2. Did something just change? Check rollout history and when it happened:
   ```bash
   helm -n payments history payments
   kubectl -n payments rollout history deploy/payments
   ```
   "Pods and version" on the dashboard shows whether a new version just rolled out.
3. Read the errors (logs are JSON, one per checkout):
   ```bash
   kubectl -n payments logs -l app.kubernetes.io/name=payment-service --tail=200 | grep checkout_failed
   ```
4. Are the pods healthy? `kubectl -n payments get pods`. Look for restarts or pods not Ready.

**Mitigate:**

- If it started with a release or config change: roll back first, investigate after.
  ```bash
  helm -n payments rollback payments
  ```
- If one pod is bad: `kubectl -n payments delete pod <name>` and let the Deployment replace it.

**Afterwards:** write a post-mortem if the fast alert fired, and add a test for the cause.

---

## PaymentLatencyBudgetBurn

Fires as `...Fast` (severity `page`) or `...Slow` (severity `ticket`).

**What it means:** more than the allowed 1% of checkouts take longer than 150 ms.

**Customer impact:** slow checkouts. Users abandon payment pages, and upstream callers may time out
and retry, which adds even more load.

**Check:**

1. Grafana → "Checkout latency": did p50 go up too (everything slower), or only p99 (queueing)?
2. Is load higher than usual? "Checkout rate by outcome". Is the HPA at max replicas?
   ```bash
   kubectl -n payments get hpa
   ```
3. Ledger (Postgres): Grafana → "Ledger latency (p99)" splits the time in two.
   - **Wait for connection** rising, **write** flat → the pool is too small for the load
     (`ledger.pool_size`), or something holds connections too long. "Ledger connection pool"
     shows in-use pinned at the pool size.
   - **Write** rising → the database is slow: check the Postgres pods and slow-query log
     (`log_min_duration_statement` = 250 ms):
     ```bash
     kubectl -n payments get cluster ledger
     kubectl -n payments logs -l cnpg.io/cluster=ledger --tail=100 | grep duration
     ```
   - Deployed config: `kubectl -n payments get configmap payments-config -o yaml`
4. CPU throttling: `kubectl top pods -n payments` (needs metrics-server).

**Mitigate:**

- A recent config change (e.g. `ledger.pool_size`, `ledger.write_latency_ms`): roll back.
- Load spike with the HPA at max: raise `autoscaling.maxReplicas`.

---

## PaymentMetricsAbsent

**What it means:** Prometheus has had no `payment_build_info` series for 5 minutes. Either every
pod is down, or Prometheus can no longer scrape them. Both are serious: in the second case the
SLO alerts above are blind.

**Check:**

1. `kubectl -n payments get pods,svc,endpoints`
2. Prometheus → Status → Targets: is the `payments` target listed, and what's the error?
3. Does the ServiceMonitor still match the Service labels?
   ```bash
   kubectl -n payments get servicemonitor payments -o yaml
   ```
