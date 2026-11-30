"""Settlement math for UPI and card payments."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Settlement:
    txn_id: str
    rail: str
    amount_inr: float
    fee_inr: float
    cashback_inr: float
    net_settlement_inr: float
    fee_coverage_ratio: float


def calculate_settlement(
    txn_id: str,
    amount_inr: float,
    rail: str,
    promo_applied: bool,
    rules: dict[str, Any],
) -> Settlement:
    """Computes merchant settlement, MDR fee and promotional cashback."""
    if amount_inr <= 0:
        raise ValueError("amount_inr must be positive")

    rail_norm = rail.strip().upper()
    if rail_norm == "UPI":
        fee_bps = float(rules.get("upi_mdr_bps", 0))
    elif rail_norm == "CARD":
        fee_bps = float(rules.get("card_mdr_bps", 30))
    else:
        raise ValueError(f"unsupported rail: {rail}")

    fee_inr = round(amount_inr * fee_bps / 10_000, 2)

    cashback_pct = float(rules.get("promo_cashback_pct", 0.0)) if promo_applied else 0.0
    if not 0 <= cashback_pct <= 100:
        raise ValueError(f"promo_cashback_pct out of range: {cashback_pct}")
    cashback_inr = round(amount_inr * cashback_pct / 100, 2)

    # UPI is zero-MDR, so fee_inr can legitimately be 0.
    fee_coverage_ratio = round(cashback_inr / fee_inr, 4) if fee_inr > 0 else 0.0

    return Settlement(
        txn_id=txn_id,
        rail=rail_norm,
        amount_inr=round(amount_inr, 2),
        fee_inr=fee_inr,
        cashback_inr=cashback_inr,
        net_settlement_inr=round(amount_inr - fee_inr, 2),
        fee_coverage_ratio=fee_coverage_ratio,
    )
