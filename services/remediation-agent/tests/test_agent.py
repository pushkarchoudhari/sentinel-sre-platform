import pytest

from sentinel_agent.context import Incident, baseline_config
from sentinel_agent.guardrails import PatchRejected, apply_patch, drift, validate_patch
from sentinel_agent.sandbox import _k6_metric, _k6_rate
from sentinel_agent.strategies import Attempt, GeminiStrategy, RollbackStrategy, parse_json_reply

BASE = {
    "payment_rules": {"upi_mdr_bps": 0},
    "ledger": {"pool_size": 10, "acquire_timeout_ms": 1000, "write_latency_ms": 0},
}


def incident(live):
    return Incident(firing_alerts=["PaymentLatencyBudgetBurnFast"], signals={"checkout_rps": 60.0},
                    runtime_config=live, baseline_config=BASE, config_drift=drift(live, BASE))  # fmt: skip


# ---------------------------------------------------------------- guardrails


def test_validate_accepts_nested_and_dotted():
    assert validate_patch({"ledger": {"pool_size": 12}}) == {"ledger.pool_size": 12}
    assert validate_patch({"ledger.acquire_timeout_ms": 800.0}) == {"ledger.acquire_timeout_ms": 800}


@pytest.mark.parametrize(
    "patch",
    [
        {},
        {"ledger": {"pool_size": 0}},  # below bound
        {"ledger": {"pool_size": 500}},  # above bound
        {"ledger": {"pool_size": 2.5}},  # not an integer
        {"ledger": {"pool_size": True}},  # bool is not a number here
        {"payment_rules": {"card_mdr_bps": 0}},  # business rules are off limits
        {"replicaCount": 50},  # not a config knob
    ],
)
def test_validate_rejects(patch):
    with pytest.raises(PatchRejected):
        validate_patch(patch)


def test_apply_patch_does_not_mutate_input():
    out = apply_patch(BASE, {"ledger.pool_size": 20})
    assert out["ledger"]["pool_size"] == 20
    assert BASE["ledger"]["pool_size"] == 10


def test_drift_lists_only_changed_allowlisted_knobs():
    live = {**BASE, "payment_rules": {"upi_mdr_bps": 99}, "ledger": {**BASE["ledger"], "pool_size": 1}}
    assert drift(live, BASE) == {"ledger.pool_size": (1, 10)}


def test_chart_baseline_has_every_knob():
    """The real chart values must define every knob, or drift detection is blind."""
    base = baseline_config()
    assert drift(base, base) == {}
    for key in ("pool_size", "acquire_timeout_ms", "write_latency_ms"):
        assert key in base["ledger"]


# ---------------------------------------------------------------- strategies


def test_rollback_reverts_drift_once():
    live = {**BASE, "ledger": {"pool_size": 1, "acquire_timeout_ms": 1000, "write_latency_ms": 40}}
    s = RollbackStrategy()
    p = s.propose(incident(live), [])
    assert p is not None
    assert validate_patch(p.patch) == {"ledger.pool_size": 10, "ledger.write_latency_ms": 0}
    assert s.propose(incident(live), [Attempt(patch=p.patch, outcome="sandbox failed")]) is None


def test_rollback_has_nothing_to_offer_without_drift():
    assert RollbackStrategy().propose(incident(BASE), []) is None


def test_gemini_prompt_contains_evidence_bounds_and_history():
    g = GeminiStrategy(model="test-model", api_key="test-key")
    live = {**BASE, "ledger": {**BASE["ledger"], "pool_size": 1}}
    prompt = g.build_prompt(incident(live), [Attempt(patch={"ledger.pool_size": 2}, outcome="sandbox failed")])
    assert "ledger.pool_size: [1, 50]" in prompt
    assert '"checkout_rps": 60.0' in prompt
    assert '{"ledger.pool_size": 2} -> sandbox failed' in prompt
    assert "test-key" not in prompt


@pytest.mark.parametrize(
    "text",
    ['{"diagnosis": "d", "patch": {"ledger.pool_size": 10}}', '```json\n{"diagnosis": "d", "patch": {}}\n```'],
)
def test_parse_json_reply(text):
    assert parse_json_reply(text)["diagnosis"] == "d"


def test_parse_json_reply_rejects_non_object():
    with pytest.raises(ValueError):
        parse_json_reply("[1, 2]")


# ---------------------------------------------------------------- k6 output parsing

K6_FAIL = """
  █ THRESHOLDS
    http_req_duration{type:checkout}
    ✗ 'p(99)<150' p(99)=1.2s
    http_req_failed{type:checkout}
    ✗ 'rate<0.005' rate=12.50%
"""


def test_k6_parsing_converts_units():
    assert _k6_metric(K6_FAIL, r"p\(99\)=([\d.]+)(ms|s|µs)") == 1200.0
    assert _k6_rate(K6_FAIL) == 0.125
    assert _k6_metric("p(99)=5.72ms", r"p\(99\)=([\d.]+)(ms|s|µs)") == 5.72
