"""CLI.

python -m sentinel_agent remediate --strategy rollback [--dry-run]
    Diagnose the current incident, verify a fix in a sandbox, promote it.
python -m sentinel_agent watch --strategy rollback
    Poll Prometheus; run remediate when a fast burn-rate alert fires.
python -m sentinel_agent evaluate --scenario pool-exhaustion --strategy rollback
    Inject a chaos scenario and measure detection, mitigation and recovery.
python -m sentinel_agent isolation-check
    Prove a sandbox can reach its own pods but not production or the internet.
"""

from __future__ import annotations

import argparse
import json
import logging
import pathlib
import sys
import time
from dataclasses import asdict

from sentinel_agent import evaluate
from sentinel_agent.context import Prometheus
from sentinel_agent.remediate import remediate
from sentinel_agent.sandbox import Sandbox
from sentinel_agent.strategies import get_strategy


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="sentinel_agent")
    ap.add_argument("command", choices=["remediate", "watch", "evaluate", "isolation-check"])
    ap.add_argument("--strategy", default="rollback", choices=["rollback", "gemini"])
    ap.add_argument("--prom", default="http://localhost:9090")
    ap.add_argument("--values-file", default="values-kind.yaml", help="chart values file for this environment")
    ap.add_argument("--scenario", help="evaluate: scenario id from chaos/scenarios.yaml")
    ap.add_argument("--out", default="eval-results", help="evaluate: output directory")
    ap.add_argument("--dry-run", action="store_true", help="remediate: verify but don't promote")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    prom = Prometheus(args.prom)

    if args.command == "isolation-check":
        # (target, url, should_be_reachable). The in-sandbox server is the positive control:
        # if it fails too, the probe is broken and "blocked" results mean nothing.
        with Sandbox(postgres=False) as sb:
            checks = [
                ("its own test server", sb.start_test_server(), True),
                ("production payment-service", "http://payments.payments.svc.cluster.local/readyz", False),
                ("internet (example.com)", "http://example.com/", False),
            ]
            failed = False
            for target, url, should in checks:
                reachable = sb.can_reach(url)
                ok = reachable == should
                failed |= not ok
                print(f"{'ok  ' if ok else 'FAIL'}: sandbox {'CAN' if reachable else 'cannot'} reach {target}")
        return 1 if failed else 0

    if args.command == "remediate":
        report = remediate(prom, get_strategy(args.strategy), sandbox_values=args.values_file, dry_run=args.dry_run)
        print(json.dumps(asdict(report), indent=2, default=str))
        return 0 if report.outcome in ("promoted", "verified (dry run)") else 1

    if args.command == "watch":
        while True:
            firing = [a for a in prom.firing_alerts() if a.endswith("BudgetBurnFast")]
            if firing:
                logging.info("fast burn firing: %s", firing)
                report = remediate(prom, get_strategy(args.strategy), sandbox_values=args.values_file)
                logging.info("remediation outcome: %s %s", report.outcome, report.promoted_patch)
                time.sleep(600)  # let the SLIs settle before reacting again
            time.sleep(30)

    if not args.scenario:
        ap.error("evaluate needs --scenario")
    result = evaluate.run(args.scenario, args.strategy, args.prom, args.values_file)
    path = evaluate.write(result, pathlib.Path(args.out))
    print(json.dumps(asdict(result), indent=2, default=str))
    print(f"wrote {path}", file=sys.stderr)
    return 0 if result.success else 1


if __name__ == "__main__":
    sys.exit(main())
