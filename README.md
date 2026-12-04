# SentinelSRE Platform

[![ci](https://github.com/pushkarchoudhari/sentinel-sre-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/pushkarchoudhari/sentinel-sre-platform/actions/workflows/ci.yml)

A self-healing Kubernetes platform for a payment service. Prometheus SLO alerts
trigger a remediation agent; its proposed fixes are verified under load in an
isolated namespace before they can reach production through a canary rollout.
One Helm chart deploys to Oracle Cloud (OKE), AWS (EKS) and Azure (AKS).

> **Status: Phase 2 of 7.** The payment service, Helm chart, load test, SLO monitoring
> (Prometheus, burn-rate alerts, Grafana) and CI are working: every push deploys everything
> to a throwaway Kubernetes cluster and checks it end to end. The remediation agent and
> cloud deployments are next.
> See [steps.md](steps.md) for the full build log and roadmap.

## Architecture (target)

```mermaid
flowchart LR
    U[Load / users] --> S[payment-service<br/>Deployment + HPA]
    S -->|/metrics| P[Prometheus]
    P -->|burn-rate alert| A[Alertmanager]
    A -->|webhook| G[Remediation agent]
    G -->|candidate fix| V[Verify namespace<br/>quota + deny-all egress<br/>k6 SLO gate]
    V -->|passed| PR[GitHub PR]
    PR -->|merge, CI/CD| R[Argo Rollouts canary<br/>auto-rollback]
    R --> S
```

## What's built

| Area | Details | Status |
| --- | --- | --- |
| Service | FastAPI UPI/card checkout; Prometheus histogram metrics; JSON logs; liveness/readiness/startup probes | Done |
| Database | Postgres ledger via CloudNativePG (2 instances, PodMonitor); asyncpg pool with wait/write metrics; integration-tested | Done |
| Container | Multi-stage, non-root, multi-arch (amd64 + arm64), build metadata as a metric | Done |
| Kubernetes | Helm chart: HPA, PDB, anti-affinity, config-checksum rollouts, hardened security context | Done |
| Load test | k6, constant arrival rate, fails on SLO breach | Done |
| Observability | kube-prometheus-stack; SLO recording rules + multi-window burn-rate alerts (unit-tested with promtool); Grafana dashboard as code; runbooks | Done |
| CI | Lint, tests, Trivy scan, promtool rule tests, kind cluster + monitoring stack + k6 SLO gate + observability checks on every push, publish to ghcr.io | Done |
| Remediation | Alert-driven agent, isolated verification with k6, PR-based promotion | Planned |
| Oracle Cloud | Terraform: OKE on free ARM nodes (always-on environment) | Planned |
| AWS | Terraform: VPC, EKS (spot), ECR; GitHub Actions via OIDC (no keys); deploy, in-cluster k6 SLO gate, auto-destroy | Code done, first apply pending |
| Azure | Terraform: AKS, ACR, OIDC federated credentials | Planned |

## Repository layout

```text
services/payment-service/    FastAPI app, tests, Dockerfile
deploy/helm/payment-service  Helm chart (values-kind.yaml for local)
deploy/kind/                 3-node kind cluster config
deploy/observability/        kube-prometheus-stack values, promtool rule tests
docs/runbooks.md             One runbook per alert
scripts/                     SLO rule generator, observability checks
loadtest/                    k6 SLO gate
infra/terraform/aws/         Bootstrap (state bucket, OIDC role) and EKS stack
infra/terraform/oci|azure    Planned
.devcontainer/               GitHub Codespaces environment with all tools
.github/workflows/           CI
steps.md                     Build log, commands, decisions
```

## Quick start

No local Docker or Kubernetes needed: open the repo in **GitHub Codespaces**
(Code → Codespaces → Create). The dev container installs Docker, kind, kubectl, helm,
k6, Terraform and the cloud CLIs. Then:

```bash
# Unit tests
(cd services/payment-service && pytest -q)

# Build, run on a local 3-node cluster, load test
docker build -t payment-service:0.1.0 services/payment-service
kind create cluster --config deploy/kind/cluster.yaml
kind load docker-image payment-service:0.1.0 --name sentinel
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm upgrade --install monitoring prometheus-community/kube-prometheus-stack --version 93.11.1 \
  -n monitoring --create-namespace -f deploy/observability/kube-prometheus-stack-values.yaml --wait
helm upgrade --install payments deploy/helm/payment-service \
  -f deploy/helm/payment-service/values-kind.yaml -n payments --create-namespace --wait
k6 run loadtest/checkout-slo.js
bash scripts/verify-observability.sh   # Grafana: localhost:3000, Prometheus: localhost:9090
```

## SLOs

| SLI | Target |
| --- | --- |
| Availability: non-5xx checkouts / all checkouts | 99.5% over 30 days |
| Latency: checkouts faster than 150 ms | 99% over 30 days |

Alerts page when the error budget burns 14.4x too fast (1h and 5m windows) or 6x (6h and 30m),
and open a ticket at 3x (1d/2h) or 1x (3d/6h). See [docs/runbooks.md](docs/runbooks.md).

## Limitations

- Nothing is deployed to a cloud yet: the AWS stack is written and validated, first apply pending.
