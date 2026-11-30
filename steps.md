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
- [ ] Make the ghcr.io package public: github.com/pushkarchoudhari?tab=packages →
      payment-service → Package settings → Change visibility → Public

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

## Phase 2 — Observability (next, in the codespace)

- [ ] `kube-prometheus-stack` Helm chart (Prometheus Operator, Grafana, Alertmanager) on kind
- [ ] `ServiceMonitor` for payment-service (in the chart, behind a values flag)
- [ ] SLOs: availability 99.5% (5xx ratio), latency 99% of requests < 150ms
- [ ] Recording rules + multi-window burn-rate alerts (fast 1h/5m, slow 6h/30m)
- [ ] Grafana dashboard as code (JSON in the repo): RED metrics, error budget remaining
- [ ] Replace the simulated ledger with real Postgres (CloudNativePG operator)
- [ ] Optional: Loki for logs, OpenTelemetry tracing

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

## Phase 5 — AWS (short sessions on credits)

- [ ] Terraform remote state: S3 bucket + DynamoDB lock table
- [ ] VPC (2 AZs), EKS cluster, managed node group (spot instances), ECR or ghcr.io
- [ ] GitHub Actions → AWS via OIDC (no long-lived keys)
- [ ] Same Helm chart + `values-aws.yaml`
- [ ] Session routine: `terraform apply` → deploy → k6 → screenshots → `terraform destroy`.
      EKS control plane ≈ $0.10/hr, so never leave it running overnight.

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
| 2026-11-30 | Trivy fails CI on fixable HIGH/CRITICAL; `apt-get upgrade` in the image | Base images lag behind Debian security fixes; caught a real libzstd1 CVE on day one |
