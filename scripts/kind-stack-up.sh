#!/usr/bin/env bash
# Installs the full stack on an existing kind cluster that already has the image loaded:
# kube-prometheus-stack, CloudNativePG + the ledger cluster, and payment-service.
#
#   bash scripts/kind-stack-up.sh <image-tag>
set -euo pipefail

TAG=${1:?image tag}

helm repo add prometheus-community https://prometheus-community.github.io/helm-charts >/dev/null
helm upgrade --install monitoring prometheus-community/kube-prometheus-stack \
  --version 93.11.1 -n monitoring --create-namespace \
  -f deploy/observability/kube-prometheus-stack-values.yaml --wait --timeout 6m

helm upgrade --install cnpg cloudnative-pg --repo https://cloudnative-pg.github.io/charts \
  --version 0.29.2 -n cnpg-system --create-namespace --wait --timeout 5m
kubectl create namespace payments --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -n payments -f deploy/postgres/ledger-cluster.yaml
kubectl wait -n payments cluster/ledger --for=condition=Ready --timeout=6m

helm upgrade --install payments deploy/helm/payment-service \
  -f deploy/helm/payment-service/values-kind.yaml --set image.tag="$TAG" \
  -n payments --wait --timeout 5m

kubectl get pods -A -o wide
