#!/usr/bin/env bash
# Installs the tools that have no devcontainer feature, plus the service's Python deps.
set -euo pipefail

KIND_VERSION=v0.27.0
K6_VERSION=v1.0.0
ARCH=$(dpkg --print-architecture)   # amd64 or arm64

echo "Installing kind ${KIND_VERSION}"
curl -fsSLo /tmp/kind "https://kind.sigs.k8s.io/dl/${KIND_VERSION}/kind-linux-${ARCH}"
sudo install -m 0755 /tmp/kind /usr/local/bin/kind

echo "Installing k6 ${K6_VERSION}"
curl -fsSL "https://github.com/grafana/k6/releases/download/${K6_VERSION}/k6-${K6_VERSION}-linux-${ARCH}.tar.gz" \
  | tar -xz -C /tmp
sudo install -m 0755 "/tmp/k6-${K6_VERSION}-linux-${ARCH}/k6" /usr/local/bin/k6

echo "Installing OCI CLI"
pip install --user --quiet oci-cli

echo "Installing payment-service dev dependencies"
pip install --quiet -r services/payment-service/requirements-dev.txt

echo
echo "Tool versions:"
docker --version || true
kind version
kubectl version --client
helm version --short
k6 version
terraform version | head -1
aws --version
az version --query '"azure-cli"' -o tsv
oci --version
