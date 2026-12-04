"""Builds a Markdown results table from chaos-eval JSON results.

    python3 scripts/eval-report.py eval-results/
"""

import json
import pathlib
import sys


def fmt_s(v):
    return "–" if v is None else f"{v:.0f}s"


def main(directory: str) -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    rows = []
    for path in sorted(pathlib.Path(directory).glob("*.json")):
        r = json.loads(path.read_text(encoding="utf-8"))
        rem = r.get("remediation") or {}
        attempts = rem.get("attempts") or []
        patch = rem.get("promoted_patch") or {}
        rows.append(
            "| {scenario} | {strategy} | {ok} | {detect} | {mitigate} | {recover} | {reproduced} | {attempts} | "
            "{patch} | {peak_err:.1%} / {peak_slow:.1%} |".format(
                scenario=r["scenario"],
                strategy=r["strategy"] if r["kind"] != "resilience" else "– (resilience)",
                ok="✅" if r["success"] else f"❌ {r['detail']}",
                detect=fmt_s(r["time_to_detect_s"]),
                mitigate=fmt_s(r["time_to_mitigate_s"]),
                recover=fmt_s(r["time_to_recover_s"]),
                reproduced={True: "yes", False: "NO", None: "–"}[rem.get("reproduced")],
                attempts=len(attempts) if rem else "–",
                patch=", ".join(f"`{k}={v}`" for k, v in patch.items()) or "–",
                peak_err=r["peak_error_ratio_2m"],
                peak_slow=r["peak_slow_ratio_2m"],
            )
        )
    print("## Chaos eval results\n")
    if not rows:
        print("No results.")
        return
    print(
        "Times are from fault injection. *Mitigate* = verified fix promoted (or failover complete). "
        "*Recover* = 2-minute SLIs back within SLO. *Reproduced* = the live config failed in the sandbox "
        "before the fix was tried.\n"
    )
    print("| Scenario | Strategy | Result | Detect | Mitigate | Recover | Reproduced | Attempts | Fix | Peak 5xx / slow |")
    print("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    print("\n".join(rows))
    for path in sorted(pathlib.Path(directory).glob("*.json")):
        r = json.loads(path.read_text(encoding="utf-8"))
        diag = (r.get("remediation") or {}).get("diagnosis")
        if diag:
            print(f"\n**{r['scenario']} / {r['strategy']} diagnosis:** {diag}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "eval-results")
