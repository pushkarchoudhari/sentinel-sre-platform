import pytest

from app.engine import calculate_settlement

RULES = {"upi_mdr_bps": 0, "card_mdr_bps": 30, "promo_cashback_pct": 1.5}


def test_card_with_promo():
    s = calculate_settlement("T1", 2000.0, "card", True, RULES)
    assert (s.fee_inr, s.cashback_inr, s.net_settlement_inr) == (6.0, 30.0, 1994.0)


def test_upi_zero_mdr_with_promo_does_not_divide_by_zero():
    s = calculate_settlement("T2", 1500.0, "UPI", True, RULES)
    assert s.fee_inr == 0.0
    assert s.fee_coverage_ratio == 0.0


@pytest.mark.parametrize("amount", [0, -5])
def test_rejects_non_positive_amount(amount):
    with pytest.raises(ValueError):
        calculate_settlement("T3", amount, "UPI", False, RULES)


def test_rejects_out_of_range_cashback():
    with pytest.raises(ValueError):
        calculate_settlement("T4", 100.0, "CARD", True, {**RULES, "promo_cashback_pct": 150})
