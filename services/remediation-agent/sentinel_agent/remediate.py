"""Incident -> proposal -> guardrails -> sandbox (reproduce, then fix) -> promote."""

from __future__ import annotations

import logging
import math
import time
from dataclasses import asdict, dataclass, field
from typing import Any

from sentinel_agent import k8s
from sentinel_agent.context import Incident, Prometheus, collect
from sentinel_agent.guardrails import PatchRejected, apply_patch, validate_patch
from sentinel_agent.sandbox import CHART, LoadResult, Sandbox, production_image
from sentinel_agent.strategies import Attempt, Strategy

log = logging.getLogger("sentinel_agent")


@dataclass
class Report:
    strategy: str
    outcome: str = "no-fix"  # promoted | no-fix | error
    reproduced: bool | None = None
    reproduce_result: dict[str, Any] | None = None
    attempts: list[dict[str, Any]] = field(default_factory=list)
    promoted_patch: dict[str, int] | None = None
    diagnosis: str = ""
    incident: dict[str, Any] = field(default_factory=dict)
    seconds: float = 0.0


def promote(patch: dict[str, int], namespace: str = "payments", release: str = "payments") -> None:
    sets: list[str] = []
    for key, value in patch.items():
        sets += ["--set", f"config.{key}={value}"]
    k8s.helm("upgrade", release, str(CHART), "-n", namespace, "--reuse-values", *sets, "--wait", "--timeout", "5m")


def remediate(
    prom: Prometheus,
    strategy: Strategy,
    max_attempts: int = 3,
    sandbox_values: str = "values-kind.yaml",
    namespace: str = "payments",
    dry_run: bool = False,
) -> Report:
    start = time.monotonic()
    report = Report(strategy=strategy.name)
    incident: Incident = collect(prom, namespace)
    report.incident = incident.to_prompt_dict()
    # Replay production's current request rate in the sandbox (at least 20 req/s).
    rps = max(20, math.ceil(incident.signals.get("checkout_rps") or 0))
    image = production_image(namespace)
    history: list[Attempt] = []

    with Sandbox(values_file=sandbox_values) as sandbox:
        # 1. Reproduce: the live config must FAIL in the sandbox, or the sandbox can't
        #    tell a fix from a non-fix.
        repro: LoadResult = sandbox.test(incident.runtime_config, image, rps)
        report.reproduced = not repro.passed
        report.reproduce_result = {k: v for k, v in asdict(repro).items() if k != "log_tail"}
        log.info("reproduce live config: %s", repro.summary())

        for n in range(1, max_attempts + 1):
            proposal = strategy.propose(incident, history)
            if proposal is None:
                log.info("strategy %s has no (further) proposal", strategy.name)
                break
            entry: dict[str, Any] = {"n": n, "diagnosis": proposal.diagnosis, "raw_patch": proposal.patch}
            try:
                patch = validate_patch(proposal.patch)
            except PatchRejected as exc:
                entry["result"] = f"rejected by guardrails: {exc}"
                report.attempts.append(entry)
                history.append(Attempt(patch={}, outcome=entry["result"]))
                continue
            entry["patch"] = patch
            result = sandbox.test(apply_patch(incident.runtime_config, patch), image, rps)
            entry["sandbox"] = {k: v for k, v in asdict(result).items() if k != "log_tail"}
            log.info("attempt %d %s: %s", n, patch, result.summary())
            if result.passed:
                entry["result"] = "verified"
                report.attempts.append(entry)
                report.diagnosis = proposal.diagnosis
                if not dry_run:
                    promote(patch, namespace)
                    report.promoted_patch = patch
                    report.outcome = "promoted"
                else:
                    report.outcome = "verified (dry run)"
                break
            entry["result"] = f"sandbox failed: {result.summary()}"
            report.attempts.append(entry)
            history.append(Attempt(patch=patch, outcome=entry["result"]))

    report.seconds = round(time.monotonic() - start, 1)
    return report
