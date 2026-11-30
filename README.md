# SentinelSRE Platform

[![ci](https://github.com/pushkarchoudhari/sentinel-sre-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/pushkarchoudhari/sentinel-sre-platform/actions/workflows/ci.yml)

A self-healing Kubernetes platform for a payment service. Prometheus SLO alerts
trigger a remediation agent; its proposed fixes are verified under load in an
isolated namespace before they can reach production through a canary rollout.
One Helm chart deploys to Oracle Cloud (OKE), AWS (EKS) and Azure (AKS).

> **Status: Phase 1 of 7.** The payment service, container image, Helm chart, load
> test and CI pipeline (including an end-to-end test on a throwaway Kubernetes cluster)
> exist. Observability, the agent and cloud deployments are in progress.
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
| Service | FastAPI UPI/card checkout; Prometheus histogram metrics; JSON logs; liveness/readiness split | Done |
| Container | Multi-stage, non-root, multi-arch (amd64 + arm64), build metadata as a metric | Done |
| Kubernetes | Helm chart: HPA, PDB, anti-affinity, config-checksum rollouts, hardened security context | Done |
| Load test | k6, constant arrival rate, fails on SLO breach | Done |
| CI | Lint, tests, Trivy scan, kind cluster + k6 SLO gate on every push, publish to ghcr.io | Done |
| Observability | kube-prometheus-stack, SLO burn-rate alerts, Grafana as code | Planned |
| Remediation | Alert-driven agent, isolated verification with k6, PR-based promotion | Planned |
| Oracle Cloud | Terraform: OKE on free ARM nodes (always-on environment) | Planned |
| AWS / Azure | Terraform: EKS and AKS, GitHub Actions via OIDC | Planned |

## Repository layout

```text
services/payment-service/    FastAPI app, tests, Dockerfile
deploy/helm/payment-service  Helm chart (values-kind.yaml for local)
deploy/kind/                 3-node kind cluster config
loadtest/                    k6 SLO gate
infra/terraform/oci|aws|azure Cloud infrastructure (Phases 4-6)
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
helm upgrade --install payments deploy/helm/payment-service \
  -f deploy/helm/payment-service/values-kind.yaml -n payments --create-namespace --wait
k6 run loadtest/checkout-slo.js
```

## SLOs

| SLI | Target |
| --- | --- |
| Availability: non-5xx checkouts / all checkouts | 99.5% over 30 days |
| Latency: checkouts faster than 150 ms | 99% over 30 days |

## Limitations

- The ledger database is simulated (a bounded async pool with a configurable write
  latency). Phase 2 replaces it with Postgres.
- Nothing is deployed to a cloud yet.
