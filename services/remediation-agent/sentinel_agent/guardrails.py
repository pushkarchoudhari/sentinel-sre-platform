"""What the agent is allowed to change, and how far.

Every candidate fix is a patch to the service's runtime config. Anything outside this
allowlist, or outside the bounds, is rejected before it gets anywhere near a cluster.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Knob:
    path: tuple[str, ...]
    minimum: int
    maximum: int
    description: str


KNOBS: dict[str, Knob] = {
    "ledger.pool_size": Knob(("ledger", "pool_size"), 1, 50, "DB connections per pod"),
    "ledger.acquire_timeout_ms": Knob(
        ("ledger", "acquire_timeout_ms"), 100, 5000, "How long a request waits for a DB connection before 503"
    ),
    "ledger.write_latency_ms": Knob(("ledger", "write_latency_ms"), 0, 1000, "Injected per-write DB delay (0 = none)"),
}


class PatchRejected(ValueError):
    pass


def flatten(patch: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in patch.items():
        dotted = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            out.update(flatten(value, dotted))
        else:
            out[dotted] = value
    return out


def validate_patch(patch: dict[str, Any]) -> dict[str, int]:
    """Returns the patch as {dotted.key: int} or raises PatchRejected."""
    flat = flatten(patch)
    if not flat:
        raise PatchRejected("empty patch")
    clean: dict[str, int] = {}
    for key, value in flat.items():
        knob = KNOBS.get(key)
        if knob is None:
            raise PatchRejected(f"{key} is not an allowed knob (allowed: {', '.join(sorted(KNOBS))})")
        if isinstance(value, bool) or not isinstance(value, int | float) or int(value) != value:
            raise PatchRejected(f"{key} must be an integer, got {value!r}")
        if not knob.minimum <= int(value) <= knob.maximum:
            raise PatchRejected(f"{key}={value} outside [{knob.minimum}, {knob.maximum}]")
        clean[key] = int(value)
    return clean


def apply_patch(config: dict[str, Any], patch: dict[str, int]) -> dict[str, Any]:
    """Returns a copy of config with the dotted patch applied."""
    import copy

    out = copy.deepcopy(config)
    for dotted, value in patch.items():
        node = out
        *parents, leaf = KNOBS[dotted].path
        for part in parents:
            node = node.setdefault(part, {})
        node[leaf] = value
    return out


def drift(runtime: dict[str, Any], baseline: dict[str, Any]) -> dict[str, tuple[Any, Any]]:
    """Allowlisted knobs whose live value differs from the reviewed baseline: {key: (live, baseline)}."""
    result: dict[str, tuple[Any, Any]] = {}
    for key, knob in KNOBS.items():
        live, base = runtime, baseline
        for part in knob.path:
            live = live.get(part, {}) if isinstance(live, dict) else None
            base = base.get(part, {}) if isinstance(base, dict) else None
        live = None if live == {} else live
        base = None if base == {} else base
        if live != base:
            result[key] = (live, base)
    return result
