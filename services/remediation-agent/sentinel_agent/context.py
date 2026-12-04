"""Evidence the agent collects for a diagnosis: alerts, SLO and ledger metrics, and the
deployed config compared with the reviewed baseline in the repo."""

from __future__ import annotations

import math
import pathlib
from dataclasses import asdict, dataclass, field
from typing import Any

import httpx
import yaml

from sentinel_agent import k8s
from sentinel_agent.guardrails import drift

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
CHART_VALUES = REPO_ROOT / "deploy/helm/payment-service/values.yaml"

# name -> PromQL. Values are 5-minute views unless the name says otherwise.
SIGNALS: dict[str, str] = {
    "checkout_rps": "sum(rate(payment_checkout_requests_total[2m]))",
    "error_ratio_5m": 'max(slo:sli_error:ratio_rate5m{slo="availability"})',
    "slow_ratio_5m": 'max(slo:sli_error:ratio_rate5m{slo="latency"})',
    "http_503_rps": 'sum(rate(payment_checkout_requests_total{outcome="server_error"}[2m]))',
    "checkout_p99_s": "histogram_quantile(0.99, sum by (le) (rate(payment_checkout_duration_seconds_bucket[2m])))",
    "ledger_wait_p99_s": "histogram_quantile(0.99, sum by (le) (rate(payment_ledger_acquire_seconds_bucket[2m])))",
    "ledger_write_p99_s": "histogram_quantile(0.99, sum by (le) (rate(payment_ledger_write_seconds_bucket[2m])))",
    "ledger_conns_in_use": "sum(payment_ledger_connections_in_use)",
    "ledger_pool_total": "sum(payment_ledger_pool_size)",
    "pods": "count(payment_build_info)",
    "postgres_up": 'count(up{job="payments/ledger"} == 1)',
}


@dataclass
class Incident:
    firing_alerts: list[str]
    signals: dict[str, float | None]
    runtime_config: dict[str, Any]
    baseline_config: dict[str, Any]
    config_drift: dict[str, tuple[Any, Any]] = field(default_factory=dict)

    def to_prompt_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["config_drift"] = {k: {"live": v[0], "baseline": v[1]} for k, v in self.config_drift.items()}
        return d


class Prometheus:
    def __init__(self, url: str) -> None:
        self.url = url.rstrip("/")

    def value(self, promql: str) -> float | None:
        r = httpx.get(f"{self.url}/api/v1/query", params={"query": promql}, timeout=10)
        r.raise_for_status()
        result = r.json()["data"]["result"]
        if not result:
            return None
        v = float(result[0]["value"][1])
        return None if math.isnan(v) else round(v, 5)

    def firing_alerts(self, prefix: str = "Payment") -> list[str]:
        r = httpx.get(f"{self.url}/api/v1/alerts", timeout=10)
        r.raise_for_status()
        return sorted(
            {
                a["labels"]["alertname"]
                for a in r.json()["data"]["alerts"]
                if a["state"] == "firing" and a["labels"].get("alertname", "").startswith(prefix)
            }
        )


def runtime_config(namespace: str = "payments", configmap: str = "payments-config") -> dict[str, Any]:
    cm = k8s.get_json("configmap", configmap, "-n", namespace)
    return yaml.safe_load(cm["data"]["config.yaml"]) or {}


def baseline_config(values_file: pathlib.Path = CHART_VALUES) -> dict[str, Any]:
    return yaml.safe_load(values_file.read_text(encoding="utf-8"))["config"]


def collect(prom: Prometheus, namespace: str = "payments") -> Incident:
    live = runtime_config(namespace)
    base = baseline_config()
    return Incident(
        firing_alerts=prom.firing_alerts(),
        signals={name: prom.value(q) for name, q in SIGNALS.items()},
        runtime_config=live,
        baseline_config=base,
        config_drift=drift(live, base),
    )
