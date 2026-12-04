# SentinelSRE Platform — Build Log & Steps

This file is the running log of how the project is built: what each phase adds,
the exact commands to run, and what was verified. Update it as each step is done.

Legend: `[x]` done and verified · `[~]` written, not yet run · `[ ]` to do

---

## Goal

Rebuild SentinelSRE as a real SRE platform:

- A payment service running on Kubernetes, packaged with Docker + Helm.
- Real observability: Prometheus, Grafana, Alertmanager, SLO burn-rate alerts.
- An AI remediation agent triggered by real alerts. Its fixes are tested in an
  isolated namespace under k6 load before a canary rollout.
- Infrastructure as code with Terraform, deployed from one Helm chart to:
  - **Oracle Cloud OKE**: always-on cluster, free tier (ARM nodes)
  - **AWS EKS**: short-lived sessions on free credits
  - **Azure AKS**: short-lived sessions on free credits

The old prototype lives at `C:\Users\Net 123\.gemini\antigravity\scratch\sentinel-sre`.
Ideas carried over: the payment domain, the verify-before-promote loop. Everything
that was simulated (metrics, sandbox, watchdog, scripted fixes) is being replaced.

## Where things run (zero local Docker/Kubernetes)

| Purpose | Where | Cost |
| --- | --- | --- |
| Day-to-day development, kind cluster, Docker builds | GitHub Codespaces | Free quota (~120 core-hours/month on personal accounts) |
| Every push: tests, image scan, kind cluster + k6 SLO gate | GitHub Actions | Free on public repos |
| Container registry | GitHub Container Registry (ghcr.io) | Free for public images |
| Always-on cluster | Oracle Cloud OKE, Always Free ARM nodes | Free |
| Metrics/logs for the cloud cluster | Grafana Cloud free tier | Free |
| AWS and Azure deployments | Free-trial credits, `terraform apply` → test → `terraform destroy` | Credits only |

Free-tier limits change. Check each provider's current terms when you sign up, and
**set a budget alert on every cloud account before creating anything.**

---

## Phase 0 — Setup (one-time)

### 0.1 GitHub repo — `[x]`

Done 2026-11-30: https://github.com/pushkarchoudhari/sentinel-sre-platform
(`gh auth refresh -s workflow` was needed so the CLI is allowed to push workflow files.)

On your Windows machine (git and gh are installed there):

```powershell
cd D:\personal\sentinel-sre-platform
git add .
git commit -m "Phase 1: payment service, Helm chart, CI"
gh repo create sentinel-sre-platform --public --source . --push
```

Make it public: Actions minutes and ghcr.io images are free for public repos.

### 0.2 Codespace — `[ ]`

GitHub repo page → **Code** → **Codespaces** → **Create codespace on main**.
Pick the 2-core machine: it lasts longest on the free quota.

`.devcontainer/` installs everything on first start (takes a few minutes):
Python 3.12, Docker, kubectl, helm, kind, k6, Terraform, AWS CLI, Azure CLI, OCI CLI, gh.
The versions are printed at the end of the setup log.

Save quota: **stop the codespace when you're done.** It also auto-stops after 30 idle minutes.
You can see usage at github.com/settings/billing.

- [ ] Codespace created, all tool versions printed

### 0.3 Cloud accounts — `[ ]` (only when you reach that phase)

- [ ] Oracle Cloud Free Tier account (Phase 4). Choose a home region carefully: it can't be
      changed later, and free ARM capacity varies by region (Mumbai/Hyderabad for India).
- [ ] AWS account + AWS Budgets alert at $5 (Phase 5)
- [ ] Azure free account + cost alert (Phase 6). You already know Azure from AZ-104.
- [ ] Grafana Cloud free account (Phase 2/4)

---

## Phase 1 — Service, container, local Kubernetes

### 1.1 Payment service rewrite — `[x]`

`services/payment-service/` (FastAPI). Changes from the prototype:

| Prototype | Now | Why it matters |
| --- | --- | --- |
| Hand-written `/metrics` text, percentiles computed in-app | `prometheus_client` Counter + Histogram (bucket at 150ms) | Percentiles must be computed by Prometheus so they aggregate across replicas |
| `/healthz` returned "degraded" on SLO breach | `/healthz` = liveness only, `/readyz` = readiness | A liveness probe that fails during an incident makes Kubernetes restart healthy pods and makes the outage worse |
| Fixed `sleep()` per request | Ledger client with a bounded connection pool | Latency now depends on concurrency, like a real exhausted DB pool |
| In-memory log ring buffer | JSON logs to stdout | Standard for any log pipeline (Loki, CloudWatch, Azure Monitor) |
| Config in source tree | Config from `PAYMENT_CONFIG_PATH` (a ConfigMap in k8s) | Config changes become deployable, reviewable artifacts |
| Any rail accepted | Request validation (rail, amount, merchant) | 4xx vs 5xx split matters for error-rate SLOs |

Verified on Windows (2026-11-30): `pytest` 8 passed, `ruff` clean, server started and
`/readyz`, `/api/checkout`, `/metrics` checked by hand.

In the codespace:

```bash
cd services/payment-service
pytest -q
uvicorn app.main:app --port 8080
# second terminal:
curl -X POST localhost:8080/api/checkout -H 'content-type: application/json' \
  -d '{"amount_inr":500,"rail":"UPI","promo_applied":true,"merchant_id":"M1"}'
curl localhost:8080/metrics | grep payment_
```

### 1.2 Container image — `[~]`

`services/payment-service/Dockerfile`: multi-stage build, slim base, non-root UID 10001,
build args `APP_VERSION` / `GIT_SHA` exposed as the `payment_build_info` metric.

```bash
docker build -t payment-service:0.1.0 --build-arg APP_VERSION=0.1.0 services/payment-service
docker images payment-service          # note the size
docker run --rm -p 8080:8080 payment-service:0.1.0
```

- [ ] Image builds
- [ ] Container serves `/readyz` and `/api/checkout`
- [ ] Image size: ____ MB

### 1.3 Local Kubernetes with kind + Helm — `[~]`

- `deploy/kind/cluster.yaml`: 1 control plane + 2 workers; NodePort 30080 → port 8080.
- `deploy/helm/payment-service/`: Deployment, Service, ConfigMap, HPA, PodDisruptionBudget.
  - Readiness and liveness probes on separate endpoints
  - Rolling update with `maxUnavailable: 0`
  - `checksum/config` annotation: a config change triggers a rollout
  - Pod anti-affinity across nodes, PDB `minAvailable: 1`
  - Hardened pod: non-root, read-only root FS, all capabilities dropped, seccomp, no SA token
- `values-kind.yaml`: NodePort, never pull the image, HPA off (no metrics-server by default).

```bash
kind create cluster --config deploy/kind/cluster.yaml
kind load docker-image payment-service:0.1.0 --name sentinel

helm upgrade --install payments deploy/helm/payment-service \
  -f deploy/helm/payment-service/values-kind.yaml \
  -n payments --create-namespace --wait

kubectl -n payments get pods -o wide      # 2 pods, ideally on different workers
curl localhost:8080/readyz                # also shows up in the Codespaces "Ports" tab
```

Optional, to try the HPA:

```bash
kubectl apply -f https://github.com/kubernetes-sigs/metrics-server/releases/latest/download/components.yaml
kubectl -n kube-system patch deployment metrics-server --type=json \
  -p '[{"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-insecure-tls"}]'
helm upgrade payments deploy/helm/payment-service -f deploy/helm/payment-service/values-kind.yaml \
  -n payments --set autoscaling.enabled=true
```

Experiments to try. Write down what you observed: this is good interview material.

- [ ] Run the load test: `k6 run loadtest/checkout-slo.js`. Record p99 and error rate.
- [ ] Break it: `helm upgrade ... --set config.ledger.pool_size=2 --set config.ledger.write_latency_ms=40`,
      rerun k6 at `-e RATE=80`. The SLO gate should fail on p99. Record the numbers.
- [ ] `helm rollback payments` and confirm k6 passes again.
- [ ] `kubectl drain <worker> --ignore-daemonsets`. Confirm the PDB keeps one pod serving.
- [ ] Tear down: `kind delete cluster --name sentinel`

### 1.4 Load test / SLO gate — `[~]`

`loadtest/checkout-slo.js` (k6): constant arrival rate (30 req/s by default), 75% UPI / 25% card.
Fails if error rate ≥ 0.5% or p99 ≥ 150 ms, the same SLOs as the README.
Constant *arrival* rate matters: a fixed number of looping users would slow down along
with the service and hide the latency problem.

### 1.5 CI pipeline — `[x]`

`.github/workflows/ci.yml`:

| Job | What it does |
| --- | --- |
| `test` | ruff lint + format check, pytest |
| `helm-lint` | `helm lint`, `helm template` |
| `image` | docker build → Trivy scan (fails on fixable HIGH/CRITICAL) |
| `e2e` | creates a kind cluster on the runner, deploys the chart, runs the k6 SLO gate |
| `publish` | `main` only: multi-arch (amd64 + arm64) image to `ghcr.io/<you>/payment-service` |

arm64 is needed because Oracle's free nodes are ARM.

- [x] All jobs green (run 3, 2026-11-30). First two runs failed, see below.
- [x] CI badge in README
- [x] ghcr.io package is public: `docker pull ghcr.io/pushkarchoudhari/payment-service:main`
      (anonymous pull verified)

What happened on the first runs (worth telling in an interview):

1. `aquasecurity/trivy-action@0.28.0` no longer existed. Pinned to `v0.36.0` and bumped
   every action to its current major (checkout v7, setup-python v7, docker/* v4-v7...).
2. **Trivy blocked the image with 4 HIGH CVEs.** 3 in Starlette 0.41 (DoS via Range header,
   SSRF via UNC paths, form-limit DoS) because FastAPI was pinned to an old version, and 1 in
   Debian's `libzstd1`. Fix: bumped FastAPI to 0.165 (Starlette 1.10) and added
   `apt-get upgrade` to the runtime stage. The gate worked exactly as intended.

First e2e result (kind v1.35, 3 nodes, 2 replicas, k6 at 30 req/s for 45s):

| Metric | Result | SLO |
| --- | --- | --- |
| Requests | 1350, 0 failed | error rate < 0.5% |
| p50 / p95 / p99 latency | 10.6 / 11.1 / 11.6 ms | p99 < 150 ms |

That's the healthy baseline. Phase 3 chaos experiments will compare against it.

---

## Phase 2 — Observability

### 2.1 Prometheus, Grafana, Alertmanager — `[x]` (verified in CI)

`deploy/observability/kube-prometheus-stack-values.yaml`, chart `kube-prometheus-stack` **93.11.1**
(pinned to the latest of the previous major rather than a release from the same day).

- Scrape and rule evaluation every 15s, 2 days retention (small cluster)
- `*SelectorNilUsesHelmValues: false` so Prometheus picks up ServiceMonitors/rules from any release
- kind's control-plane components (etcd, scheduler, controller-manager, kube-proxy) disabled:
  they listen on localhost on kind, so their default alerts would fire forever
- NodePorts: Prometheus `localhost:9090`, Grafana `localhost:3000` (admin / admin, local only)

In the codespace:

```bash
kind create cluster --config deploy/kind/cluster.yaml
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm upgrade --install monitoring prometheus-community/kube-prometheus-stack \
  --version 93.11.1 -n monitoring --create-namespace \
  -f deploy/observability/kube-prometheus-stack-values.yaml --wait --timeout 6m

docker build -t payment-service:0.1.0 services/payment-service
kind load docker-image payment-service:0.1.0 --name sentinel
helm upgrade --install payments deploy/helm/payment-service \
  -f deploy/helm/payment-service/values-kind.yaml -n payments --create-namespace --wait

k6 run loadtest/checkout-slo.js
bash scripts/verify-observability.sh
```

Then open the **Ports** tab in the codespace: 3000 = Grafana -> dashboard "Payment service SLOs".

### 2.2 Chart integration — `[x]`

New templates, all off by default (they need the Prometheus Operator CRDs) and on in `values-kind.yaml`:

| Template | Purpose |
| --- | --- |
| `servicemonitor.yaml` | Prometheus scrapes `/metrics` on every pod every 15s |
| `prometheusrule.yaml` | Wraps `rules/slo-rules.yaml` |
| `dashboard.yaml` | ConfigMap with `grafana_dashboard: "1"`; Grafana's sidecar loads it automatically |

### 2.3 SLOs and burn-rate alerts — `[x]`

`deploy/helm/payment-service/rules/slo-rules.yaml`, generated by `scripts/gen_slo_rules.py`
(CI fails if someone edits the YAML without the script).

- **Recording rules:** error ratio for both SLIs over 5m, 30m, 1h, 2h, 6h, 1d, 3d, 30d.
  The availability ratio uses `or ... * 0` so it's recorded as 0, not missing, when there are no 5xx.
- **Alerts** (multi-window, multi-burn-rate, Google SRE Workbook):

| Alert | Condition (burn rate = error ratio / budget) | Severity |
| --- | --- | --- |
| `...BudgetBurnFast` | 14.4x over 1h **and** 5m, or 6x over 6h **and** 30m | page |
| `...BudgetBurnSlow` | 3x over 1d **and** 2h, or 1x over 3d **and** 6h | ticket |
| `PaymentMetricsAbsent` | no `payment_build_info` for 5m | page |

  The long window proves it's significant; the short window makes the alert stop soon after recovery.

- **Unit tests** (`deploy/observability/tests/slo-rules.test.yaml`, run with `promtool test rules`):
  healthy traffic -> no alerts and SLIs = 0; 10% errors -> fast page; 20% slow -> latency page;
  2% errors -> slow ticket but **no** page; no metrics -> absent alert.

### 2.4 Dashboard as code — `[x]`

`deploy/helm/payment-service/dashboards/payment-slo.json`: 30-day SLIs, error budget left,
checkout rate by outcome, p50/p95/p99, burn rate (with the 14.4 page line), pods per version.

### 2.5 Runbooks — `[x]`

`docs/runbooks.md`: one section per alert (what it means, impact, what to check, how to mitigate).
Every alert's `runbook_url` points to its section.

### 2.6 CI — `[x]`

- New `rules` job: generator up to date, `promtool check rules`, `promtool test rules`
- `e2e` now installs kube-prometheus-stack, deploys, runs k6, then `scripts/verify-observability.sh`:
  2 pods scraped, rules loaded, both SLIs recorded, no payment alerts firing, Grafana dashboard loaded

Result (run 46480591473, 2026-11-30):

```
ok:   Prometheus scrapes 2 payment-service pods
ok:   SLO rules are loaded
ok:   Availability SLI is recorded (5m window)       error ratio 0
ok:   Latency SLI is recorded (5m window)            error ratio 0
ok:   no payment alerts firing
ok:   Grafana has loaded the SLO dashboard
```

Issues hit:

1. `promtool test` failed: expected `0.1`, got `0.09999999999999999`. Fixed by wrapping the test
   expression in `round(..., 0.001)`.
2. Not a failure, but worth knowing: **k6 measured p99 = 12.2 ms, Prometheus estimated 24.8 ms.**
   `histogram_quantile` interpolates linearly inside a bucket, and the requests fell in the
   10-25 ms bucket. Prometheus percentiles are estimates whose accuracy depends on the bucket
   layout. That's why the latency SLO is defined as "share of requests under 150 ms", and 150 ms
   is a bucket boundary: that count is exact.

### 2.7 Real Postgres ledger (CloudNativePG) — `[x]` (verified in CI, 2026-12-04)

The simulated ledger is replaced by a real database. Every successful checkout is now a row in
`ledger_entries`.

| Piece | Details |
| --- | --- |
| `app/ledger.py` | `PostgresLedger` (asyncpg pool) when `DATABASE_URL` is set, `SimulatedLedger` otherwise (unit tests, quick local runs) |
| Config knobs | `ledger.pool_size` (per pod), `ledger.acquire_timeout_ms` (then HTTP 503), `ledger.write_latency_ms` (injected `pg_sleep`: a real slow query holding a real connection; chaos knob for Phase 3) |
| Metrics | `payment_ledger_pool_size`, `payment_ledger_connections_in_use`, `payment_ledger_acquire_seconds` (waiting for a connection), `payment_ledger_write_seconds` |
| `deploy/postgres/ledger-cluster.yaml` | CloudNativePG `Cluster` with 2 instances (primary + streaming replica, anti-affinity) and a `PodMonitor` for the Postgres exporter |
| Chart | `database.secretName: ledger-app` injects CNPG's generated connection URI; startup probe allows ~60 s for the DB |
| EKS | `aws-ebs-csi-driver` add-on (IAM via EKS Pod Identity) and a default encrypted `gp3` StorageClass (`deploy/aws/`) |
| Dashboard | "Ledger connection pool" and "Ledger latency (p99): wait vs write" panels |

Design decisions:

- **Readiness ignores the database.** It's shared by every replica: if `/readyz` checked it, a DB
  outage would mark all pods unready at once and the Service would have no endpoints. Instead
  checkout returns 503, which the availability SLO counts and the alerts catch.
- **Schema creation uses `pg_advisory_lock`**, so two replicas starting together don't race on
  `CREATE TABLE IF NOT EXISTS` (that race can fail with a duplicate `pg_type` error). Tested.
- **Wait vs write split** in the metrics is what makes the latency runbook work: rising *wait*
  with flat *write* = pool too small; rising *write* = slow database.

Tests: 12 unit/integration tests. The 3 Postgres ones run in CI against a real `postgres:17`
service container (write persists, pool exhaustion gives `LedgerUnavailable`, concurrent schema
creation is safe).

CI e2e result (kind, CNPG 1.30 via chart 0.29.2, 2 Postgres instances, k6 30 req/s in-cluster):

```
ok:   Prometheus scrapes 2 payment-service pods
ok:   Prometheus scrapes both Postgres instances (CloudNativePG)
k6:   p(99) = 5.72 ms  (SLO < 150 ms)
ok:   Prometheus measured the load-test traffic (>100 checkouts in 5m)
      availability error ratio 0, latency error ratio 0
      ledger connection wait p99 0.5 ms, ledger write p99 7.6 ms
ok:   no payment alerts firing
```

Issue hit, and it was mine: the first Postgres run passed with **NaN** SLIs. k6 ran before
Prometheus had discovered the new pods, so the load was never measured, and the check only tested
that the SLI series *existed*. Fixed in two places: `verify-observability.sh targets` now runs
*before* the load test (wait until every target is scraped), and the final check fails unless
Prometheus counted >100 checkouts and the SLIs are real numbers. Lesson: a check that can pass on
no data isn't a check.

### 2.8 Optional, later

- [ ] Loki for logs, OpenTelemetry tracing
- [ ] Try it yourself in the codespace: shrink the pool (`--set config.ledger.pool_size=2
      --set config.ledger.write_latency_ms=40`), run `bash scripts/run-k6-in-cluster.sh payments
      payments 80 10m`, and watch "Ledger latency (p99)" wait climb and
      `PaymentLatencyBudgetBurnFast` go pending -> firing. Screenshot it for the README.

## Phase 3 — Chaos, verification, remediation agent

- [ ] Chaos scenarios as real changes: bad config release, bad image release, pool exhaustion,
      pod kill, CPU throttling (Helm values / Chaos Mesh)
- [ ] Agent service: receives Alertmanager webhooks, gathers context (PromQL, logs, recent
      Helm diff), asks the LLM for a fix as a change to Helm values or code
- [ ] Verification in a throwaway namespace: ResourceQuota, NetworkPolicy deny-all egress,
      deploy the candidate, run k6, compare against SLOs
- [ ] Only verified fixes open a GitHub PR; a human approves
- [ ] Eval: 10+ injected incidents; record success rate, attempts, time to fix, LLM cost

## Phase 4 — Oracle Cloud OKE (always-on, free)

- [ ] Terraform (`infra/terraform/oci/`): VCN, subnets, OKE basic cluster,
      node pool on `VM.Standard.A1.Flex` (ARM) within the Always Free limits
- [ ] Terraform state in OCI Object Storage (S3-compatible backend)
- [ ] Deploy with the same Helm chart + `values-oci.yaml` (image from ghcr.io, LoadBalancer service)
- [ ] Ship metrics to Grafana Cloud (Grafana Alloy / Prometheus remote_write)
- [ ] GitHub Actions deploy job to OKE on merge to `main`
- [ ] Argo Rollouts canary with Prometheus analysis + auto-rollback
- [ ] Public URL for the README (with rate limiting)

Note: if ARM capacity is "out of host capacity" in your region, retry later or try a smaller
shape. This is a known Oracle free-tier issue.

## Phase 5 — AWS EKS (moved ahead of OCI and Postgres)

Done first because AWS is the most-requested cloud in DevOps/SRE job descriptions in India.

### 5.1 Code — `[x]` (validated in CI; not yet applied)

| Path | What it creates |
| --- | --- |
| `infra/terraform/aws/bootstrap/` | S3 state bucket (versioned, encrypted, public access blocked, S3-native locking); GitHub OIDC provider; IAM role `sentinel-sre-github-actions` that only this repo's `aws` environment can assume |
| `infra/terraform/aws/eks/` | VPC (2 AZs, private node subnets, single NAT), EKS 1.35 (spot managed node group, 1–3 × t3.medium), add-ons incl. metrics-server, ECR repo (immutable tags, scan on push, keep last 10) |
| `deploy/helm/payment-service/values-aws.yaml` | Image from ECR, public NLB, HPA on, monitoring on |
| `.github/workflows/aws.yml` | Manual deploy/destroy + nightly destroy at 00:00 IST |
| `scripts/run-k6-in-cluster.sh` | k6 SLO gate as a Kubernetes Job (also used by the kind e2e now) |

Design decisions:

- **No AWS keys in GitHub.** Actions exchanges its OIDC token for 1-hour credentials. The role trust
  policy only accepts tokens from `repo:pushkarchoudhari/sentinel-sre-platform:environment:aws`.
- **Load test runs inside the cluster.** From a GitHub runner (US) to Mumbai, network RTT alone is
  ~250 ms, which would fail a 150 ms SLO for reasons that have nothing to do with the service.
  The public NLB gets its own reachability check.
- **Cost guards:** spot nodes, one NAT gateway, `upgrade_policy = STANDARD` (never pay for EKS
  extended support), 3-day log retention, auto-destroy after each test run and every night.
- **Destroy order:** Kubernetes-created load balancers are deleted before `terraform destroy`,
  otherwise their network interfaces block the VPC subnets from being deleted.

CI checks per stack on every push: `terraform fmt`, `validate`, `tflint` (AWS ruleset),
Trivy IaC scan (fails on HIGH/CRITICAL).
Issues hit: Trivy scanned example manifests inside the downloaded EKS module (skipped `.terraform`);
Trivy flagged the state bucket for not using a customer-managed KMS key. Suppressed with a written
reason: a CMK costs ~$1/month even while everything else is destroyed; use SSE-KMS in production.

### 5.2 Your one-time setup — `[ ]`

1. **AWS account** at aws.amazon.com (needs a card for verification). Turn on **MFA for the root user**.
2. **Budget alert first:** Billing → Budgets → Create budget → *Monthly cost budget*, **$5**, alert to
   cpushkar9601@gmail.com at 80% and 100%.
3. **Temporary admin user for the bootstrap:** IAM → Users → Create user `bootstrap-admin` →
   attach `AdministratorAccess` → Security credentials → Create access key (CLI).
4. **In your codespace:**
   ```bash
   aws configure              # paste the access key; region ap-south-1
   cd infra/terraform/aws/bootstrap
   terraform init && terraform apply
   ```
   Copy the three outputs.
5. **Delete the access key** of `bootstrap-admin` in IAM (or delete the user). From now on nothing
   uses long-lived keys. Keep `terraform.tfstate` from the bootstrap folder somewhere safe
   (e.g. download it from the codespace): it's tiny and only needed to change the bootstrap later.
6. **Repo variables** (or send me the outputs and I'll set them):
   ```bash
   gh variable set AWS_ROLE_ARN    --body "<github_actions_role_arn>"
   gh variable set TF_STATE_BUCKET --body "<state_bucket>"
   gh variable set AWS_REGION      --body "ap-south-1"
   ```
   The `aws` GitHub environment already exists. Optional: add yourself as a required reviewer
   (repo Settings → Environments → aws) so every AWS run waits for your click.

### 5.3 First run — `[ ]`

Actions tab → **aws** → Run workflow → `action=deploy`, `keep_running=false`.
Takes ~30–40 min (EKS creation ~12 min, destroy ~10 min). Cost per full run: roughly $0.20–0.30.

Record here: cluster creation time ____, k6 p99 ____, any errors and fixes ____.
Then take screenshots for the README: the workflow run, `kubectl get nodes,pods`, Grafana on EKS.

To explore by hand: run with `keep_running=true`, then in the codespace
`aws eks update-kubeconfig --region ap-south-1 --name sentinel` (add your IAM user ARN to
`extra_admin_principal_arns` first). Run `action=destroy` when done; the nightly job is only a backstop.

## Phase 6 — Azure (short sessions on credits)

- [ ] Terraform remote state: Storage Account container
- [ ] Resource group, VNet, AKS (free control-plane tier), ACR or ghcr.io
- [ ] GitHub Actions → Azure via OIDC federated credentials
- [ ] Same Helm chart + `values-azure.yaml`
- [ ] Write down AWS vs Azure vs OCI differences hit along the way (IAM, load balancers,
      registry auth, node images)

## Phase 7 — Multi-cloud (stretch)

- [ ] DNS failover with health checks: primary OKE, secondary EKS or AKS
- [ ] Game day: break the primary, measure failover time, write a post-mortem

---

## Decisions log

| Date | Decision | Reason |
| --- | --- | --- |
| 2026-11-30 | Rebuild in a new repo instead of extending the prototype | Prototype's simulated parts are too intertwined to retrofit |
| 2026-11-30 | Liveness ≠ readiness ≠ SLO | Restarting pods because of an SLO breach amplifies outages |
| 2026-11-30 | Config changes roll pods (checksum annotation) instead of hot reload in k8s | Bad config then goes through the same canary/rollback path as bad code |
| 2026-11-30 | Ledger is still simulated in Phase 1 | Keeps Phase 1 small; real Postgres arrives in Phase 2 |
| 2026-11-30 | No local Docker/Kubernetes: Codespaces for dev, GitHub Actions for e2e | Can't run Docker/k8s on the local machine |
| 2026-11-30 | Oracle Cloud OKE as the always-on cluster; AWS and Azure as short sessions | OKE + ARM nodes are free indefinitely; EKS/AKS nodes cost money |
| 2026-11-30 | Multi-arch images (amd64 + arm64) on ghcr.io | OCI free nodes are ARM; one registry works for all three clouds |
| 2026-11-30 | k6 with constant arrival rate as the SLO gate | Closed-loop load hides latency regressions |
| 2026-11-30 | SLO rules generated from a script, unit-tested with promtool | 16 near-identical rules are easy to get subtly wrong; alerts that never fire are worse than none |
| 2026-11-30 | Multi-window multi-burn-rate alerts instead of `error_rate > X` | Pages only when the budget is really at risk; short window resets the alert quickly after recovery |
| 2026-11-30 | Latency SLO as a ratio under a bucket boundary, not a p99 threshold | Histogram percentiles are interpolated estimates (12 ms real vs 25 ms estimated in CI) |
| 2026-12-01 | AWS EKS phase moved ahead of Postgres and OCI | AWS is the biggest keyword gap for target roles |
| 2026-12-01 | GitHub OIDC to AWS, no access keys; role locked to the `aws` environment | Long-lived CI keys are the most common cloud credential leak |
| 2026-12-01 | k6 runs as an in-cluster Job on EKS | Runner-to-Mumbai RTT (~250 ms) would fail the SLO regardless of the service |
| 2026-12-01 | Ephemeral EKS: create, verify, destroy; nightly destroy | EKS + NAT cost ~$0.2/hr; nothing should run unattended |
| 2026-12-04 | Postgres via CloudNativePG operator, 2 instances | Real pool exhaustion / slow queries / failover for Phase 3 chaos; same manifests on kind and EKS |
| 2026-12-04 | Readiness does not check the database | A shared-dependency check makes every pod unready at once |
| 2026-12-04 | Verification fails unless traffic was actually measured | First run passed on NaN SLIs |
| 2026-11-30 | Trivy fails CI on fixable HIGH/CRITICAL; `apt-get upgrade` in the image | Base images lag behind Debian security fixes; caught a real libzstd1 CVE on day one |
