"""Runs one chaos scenario end to end against the live cluster and measures it.

bad-release scenarios:
  baseline -> background load -> inject (helm --set) -> wait for the expected burn-rate
  alert -> agent remediates (sandbox-verified) -> wait until the SLIs recover.
resilience scenarios (db-primary-failover):
  baseline -> background load -> delete the Postgres primary -> measure the error blip and
  how long until failover completes and the SLIs recover. No agent involved.

Recovery is judged on 2-minute SLIs, not on the alert clearing: the slow-burn half of the
fast alert (6h/30m windows) correctly stays firing for a while after a fix, because the
error budget really was spent.
"""

from __future__ import annotations

import json
import logging
import os
import pathlib
import subprocess
import time
from dataclasses import asdict, dataclass, field
from typing import Any

import yaml

from sentinel_agent import k8s
from sentinel_agent.context import REPO_ROOT, Prometheus
from sentinel_agent.remediate import remediate
from sentinel_agent.sandbox import CHART
from sentinel_agent.strategies import get_strategy

log = logging.getLogger("sentinel_agent")
SCENARIOS = REPO_ROOT / "chaos/scenarios.yaml"
NS = "payments"

ERROR_2M = (
    'sum(rate(payment_checkout_requests_total{outcome="server_error"}[2m]))'
    " / sum(rate(payment_checkout_requests_total[2m]))"
)
SLOW_2M = (
    'clamp_min(1 - sum(rate(payment_checkout_duration_seconds_bucket{le="0.15"}[2m]))'
    " / sum(rate(payment_checkout_duration_seconds_count[2m])), 0)"
)


@dataclass
class Result:
    scenario: str
    strategy: str
    kind: str
    success: bool = False
    detail: str = ""
    time_to_detect_s: float | None = None
    time_to_mitigate_s: float | None = None
    time_to_recover_s: float | None = None
    peak_error_ratio_2m: float = 0.0
    peak_slow_ratio_2m: float = 0.0
    remediation: dict[str, Any] = field(default_factory=dict)


def load_scenario(scenario_id: str) -> dict[str, Any]:
    for s in yaml.safe_load(SCENARIOS.read_text(encoding="utf-8"))["scenarios"]:
        if s["id"] == scenario_id:
            return s
    raise SystemExit(f"unknown scenario {scenario_id}")


def reset_to_baseline(values_file: str) -> None:
    """Re-applies the reviewed config (chart defaults + environment values) to production."""
    image = k8s.get_json("deployment", NS, "-n", NS)["spec"]["template"]["spec"]["containers"][0]["image"]
    repo, tag = image.rsplit(":", 1)
    k8s.helm(
        "upgrade", NS, str(CHART), "-n", NS, "-f", str(CHART / values_file),
        "--set", f"image.repository={repo}", "--set", f"image.tag={tag}", "--wait", "--timeout", "5m",
    )  # fmt: skip


def start_background_load(rps: int, duration: str = "40m") -> None:
    subprocess.run(
        ["bash", "scripts/run-k6-in-cluster.sh", NS, NS, str(rps), duration],
        cwd=REPO_ROOT,
        env={**os.environ, "JOB_NAME": "background-load", "NO_WAIT": "1"},
        check=True,
        capture_output=True,
        text=True,
    )


def stop_background_load() -> None:
    k8s.kubectl("-n", NS, "delete", "job", "background-load", "--ignore-not-found", "--wait=false", check=False)


def inject(scenario: dict[str, Any]) -> str | None:
    """Applies the fault. For delete-primary, returns the deleted primary's pod name."""
    if scenario.get("action") == "delete-primary":
        primary = k8s.get_json("cluster", "ledger", "-n", NS)["status"]["currentPrimary"]
        log.info("deleting Postgres primary %s", primary)
        k8s.kubectl("-n", NS, "delete", "pod", primary, "--wait=false")
        return primary
    sets: list[str] = []
    for key, value in scenario["set"].items():
        sets += ["--set", f"{key}={value}"]
    k8s.helm("upgrade", NS, str(CHART), "-n", NS, "--reuse-values", *sets, "--wait", "--timeout", "5m")
    return None


def failover_done(old_primary: str) -> bool:
    status = k8s.get_json("cluster", "ledger", "-n", NS)["status"]
    return status.get("currentPrimary") != old_primary and status.get("phase") == "Cluster in healthy state"


class Tracker:
    """Polls the 2-minute SLIs and remembers the peaks."""

    def __init__(self, prom: Prometheus) -> None:
        self.prom = prom
        self.peak_error = 0.0
        self.peak_slow = 0.0

    def sample(self) -> tuple[float, float]:
        err = self.prom.value(ERROR_2M) or 0.0
        slow = self.prom.value(SLOW_2M) or 0.0
        self.peak_error = max(self.peak_error, err)
        self.peak_slow = max(self.peak_slow, slow)
        return err, slow

    def healthy(self) -> bool:
        err, slow = self.sample()
        return err < 0.005 and slow < 0.01


def wait_until(predicate, timeout_s: float, every_s: float = 10) -> float | None:
    start = time.monotonic()
    while time.monotonic() - start < timeout_s:
        if predicate():
            return round(time.monotonic() - start, 1)
        time.sleep(every_s)
    return None


def run(scenario_id: str, strategy_name: str, prom_url: str, values_file: str) -> Result:
    sc = load_scenario(scenario_id)
    res = Result(scenario=scenario_id, strategy=strategy_name, kind=sc["kind"])
    prom = Prometheus(prom_url)
    tracker = Tracker(prom)

    reset_to_baseline(values_file)
    start_background_load(sc["load_rps"])
    if wait_until(tracker.healthy, 300) is None:
        res.detail = "service not healthy at baseline"
        return res
    time.sleep(30)  # let the 5m SLO windows fill with healthy traffic

    t0 = time.monotonic()
    old_primary = inject(sc)
    log.info("injected %s", scenario_id)

    if sc["kind"] == "resilience":
        assert old_primary is not None
        failover = wait_until(lambda: (tracker.sample(), failover_done(old_primary))[1], 600, 5)
        res.time_to_mitigate_s = failover  # seconds until a new primary was promoted and healthy
        recovered = wait_until(tracker.healthy, 600)
        res.time_to_recover_s = None if recovered is None else round(time.monotonic() - t0, 1)
        res.success = recovered is not None
        res.detail = "failover completed and SLIs recovered" if res.success else "did not recover in 10 min"
    else:
        expected = set(sc["expected_alerts"])
        # Sample the SLIs on every poll so the peaks are recorded while waiting.
        detect = wait_until(lambda: (tracker.sample(), bool(expected & set(prom.firing_alerts())))[1], 900, 15)
        if detect is None:
            res.detail = f"expected alert {sorted(expected)} never fired"
            return res
        res.time_to_detect_s = round(time.monotonic() - t0, 1)
        log.info("detected after %.0fs: %s", res.time_to_detect_s, prom.firing_alerts())

        report = remediate(prom, get_strategy(strategy_name), sandbox_values=values_file)
        res.remediation = asdict(report)
        if report.outcome != "promoted":
            res.detail = f"agent outcome: {report.outcome}"
            return res
        res.time_to_mitigate_s = round(time.monotonic() - t0, 1)
        recovered = wait_until(tracker.healthy, 600)
        res.success = recovered is not None
        res.time_to_recover_s = None if recovered is None else round(time.monotonic() - t0, 1)
        res.detail = "fix promoted and SLIs recovered" if res.success else "fix promoted but SLIs did not recover"

    res.peak_error_ratio_2m = round(tracker.peak_error, 4)
    res.peak_slow_ratio_2m = round(tracker.peak_slow, 4)
    stop_background_load()
    return res


def write(result: Result, out_dir: pathlib.Path) -> pathlib.Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{result.scenario}--{result.strategy}.json"
    path.write_text(json.dumps(asdict(result), indent=2, default=str), encoding="utf-8")
    return path
