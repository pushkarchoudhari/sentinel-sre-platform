"""Throwaway namespace where a candidate config is proven under load before promotion.

Each sandbox gets:
- its own single-instance Postgres (CloudNativePG), so verification never writes to the
  production ledger
- a NetworkPolicy that blocks all egress except DNS, the Kubernetes API and its own pods,
  so a candidate can't reach production services
- a ResourceQuota and LimitRange, so a bad candidate can't starve the cluster
- the production image, and load replayed at the production request rate
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass
from typing import Any

import yaml

from sentinel_agent import k8s
from sentinel_agent.context import REPO_ROOT

CHART = REPO_ROOT / "deploy/helm/payment-service"
RELEASE = "candidate"


@dataclass
class LoadResult:
    passed: bool
    p99_ms: float | None
    error_rate: float | None
    seconds: float
    log_tail: str

    def summary(self) -> str:
        return f"{'PASS' if self.passed else 'FAIL'} p99={self.p99_ms} ms, errors={self.error_rate}"


def _api_server_endpoints() -> list[tuple[str, int]]:
    slices = k8s.get_json("endpointslices", "-n", "default", "-l", "kubernetes.io/service-name=kubernetes")
    out = []
    for s in slices["items"]:
        ports = [p["port"] for p in s.get("ports", [])]
        for ep in s.get("endpoints", []):
            out += [(addr, port) for addr in ep["addresses"] for port in ports]
    return out


def isolation_manifests() -> str:
    api_rules = [
        {"to": [{"ipBlock": {"cidr": f"{ip}/32"}}], "ports": [{"protocol": "TCP", "port": port}]}
        for ip, port in _api_server_endpoints()
    ]
    docs: list[dict[str, Any]] = [
        {
            "apiVersion": "networking.k8s.io/v1",
            "kind": "NetworkPolicy",
            "metadata": {"name": "sandbox-egress"},
            "spec": {
                "podSelector": {},
                "policyTypes": ["Egress"],
                "egress": [
                    {"to": [{"podSelector": {}}]},  # own namespace only
                    {
                        "to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}}}],
                        "ports": [{"protocol": "UDP", "port": 53}, {"protocol": "TCP", "port": 53}],
                    },
                    *api_rules,  # CloudNativePG's instance manager talks to the API server
                ],
            },
        },
        {
            "apiVersion": "v1",
            "kind": "ResourceQuota",
            "metadata": {"name": "sandbox-quota"},
            "spec": {"hard": {"requests.cpu": "2", "requests.memory": "3Gi", "pods": "12"}},
        },
        {
            "apiVersion": "v1",
            "kind": "LimitRange",
            "metadata": {"name": "sandbox-defaults"},
            "spec": {
                "limits": [
                    {
                        "type": "Container",
                        "defaultRequest": {"cpu": "50m", "memory": "64Mi"},
                        "default": {"memory": "512Mi"},
                    }
                ]
            },
        },
    ]
    return yaml.safe_dump_all(docs)


POSTGRES = """
apiVersion: postgresql.cnpg.io/v1
kind: Cluster
metadata:
  name: ledger
spec:
  instances: 1
  bootstrap:
    initdb: {database: ledger, owner: payments}
  storage: {size: 1Gi}
  resources:
    requests: {cpu: 100m, memory: 256Mi}
    limits: {memory: 512Mi}
"""


class Sandbox:
    def __init__(self, values_file: str = "values-kind.yaml", keep: bool = False, postgres: bool = True) -> None:
        self.namespace = f"verify-{uuid.uuid4().hex[:6]}"
        self.values_file = CHART / values_file
        self.keep = keep
        self.postgres = postgres
        self._installed = False

    # ------------------------------------------------------------ lifecycle

    def create(self) -> None:
        k8s.kubectl("create", "namespace", self.namespace)
        k8s.kubectl("label", "namespace", self.namespace, "sentinel/sandbox=true")
        k8s.apply_manifest(isolation_manifests(), self.namespace)
        if not self.postgres:
            return
        k8s.apply_manifest(POSTGRES, self.namespace)
        k8s.kubectl(
            "wait", "-n", self.namespace, "cluster/ledger", "--for=condition=Ready", "--timeout=6m", timeout=420
        )

    def destroy(self) -> None:
        if not self.keep:
            k8s.kubectl("delete", "namespace", self.namespace, "--wait=false", check=False)

    def __enter__(self) -> Sandbox:
        self.create()
        return self

    def __exit__(self, *exc: object) -> None:
        self.destroy()

    def can_reach(self, url: str) -> bool:
        """Runs a throwaway pod in the sandbox and reports whether it can fetch url.

        Success is read from a marker in the output, not kubectl's exit code, which
        `kubectl run --rm -i` doesn't reliably pass through.
        """
        name = f"probe-{uuid.uuid4().hex[:5]}"
        proc = subprocess.run(
            ["kubectl", "-n", self.namespace, "run", name, "--image=busybox:1.37", "--restart=Never",
             "--rm", "-i", "--quiet", "--command", "--", "sh", "-c",
             f"wget -q -T 5 -O /dev/null {url} && echo REACHED || echo BLOCKED"],
            capture_output=True, text=True, timeout=180,
        )  # fmt: skip
        return "REACHED" in proc.stdout

    def start_test_server(self) -> str:
        """A tiny web server inside the sandbox: the positive control for isolation checks."""
        k8s.kubectl(
            "-n", self.namespace, "run", "web", "--image=busybox:1.37", "--port=8080", "--command", "--",
            "sh", "-c", "mkdir -p /www && echo ok > /www/index.html && httpd -f -p 8080 -h /www",
        )  # fmt: skip
        k8s.kubectl("-n", self.namespace, "expose", "pod", "web", "--port=8080")
        k8s.kubectl("-n", self.namespace, "wait", "pod/web", "--for=condition=Ready", "--timeout=120s", timeout=150)
        return f"http://web.{self.namespace}.svc.cluster.local:8080/"

    # ------------------------------------------------------------ test a config

    def deploy(self, config: dict[str, Any], image: str) -> None:
        repo, tag = image.rsplit(":", 1)
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False, encoding="utf-8") as f:
            yaml.safe_dump({"config": config}, f)
            override = f.name
        k8s.helm(
            "upgrade", "--install", RELEASE, str(CHART), "-n", self.namespace,
            "-f", str(self.values_file), "-f", override,
            "--set", f"image.repository={repo}", "--set", f"image.tag={tag}",
            "--set", "service.type=ClusterIP", "--set", "autoscaling.enabled=false", "--set", "replicaCount=2",
            "--set", "monitoring.serviceMonitor.enabled=false", "--set", "monitoring.rules.enabled=false",
            "--set", "monitoring.dashboard.enabled=false", "--set", "database.secretName=ledger-app",
            "--wait", "--timeout", "4m",
        )  # fmt: skip
        self._installed = True

    def load(self, rps: int, duration: str = "45s") -> LoadResult:
        start = time.monotonic()
        proc = subprocess.run(
            ["bash", "scripts/run-k6-in-cluster.sh", self.namespace, RELEASE, str(rps), duration],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=600,
        )
        out = proc.stdout + proc.stderr
        return LoadResult(
            passed=proc.returncode == 0,
            p99_ms=_k6_metric(out, r"p\(99\)=([\d.]+)(ms|s|µs)"),
            error_rate=_k6_rate(out),
            seconds=round(time.monotonic() - start, 1),
            log_tail=out[-1500:],
        )

    def test(self, config: dict[str, Any], image: str, rps: int) -> LoadResult:
        self.deploy(config, image)
        return self.load(rps)


def _k6_metric(text: str, pattern: str) -> float | None:
    m = re.search(pattern, text)
    if not m:
        return None
    value, unit = float(m.group(1)), m.group(2)
    return round(value * {"ms": 1, "s": 1000, "µs": 0.001}[unit], 2)


def _k6_rate(text: str) -> float | None:
    # threshold line looks like: 'rate<0.005' rate=12.34%
    m = re.search(r"'rate<[\d.]+'\s+rate=([\d.]+)%", text)
    return round(float(m.group(1)) / 100, 5) if m else None


def production_image(namespace: str = "payments", deployment: str = "payments") -> str:
    d = k8s.get_json("deployment", deployment, "-n", namespace)
    return d["spec"]["template"]["spec"]["containers"][0]["image"]


def dump(obj: Any) -> str:
    return json.dumps(obj, indent=2, default=str)
