"""Prometheus metrics. Percentiles are computed by Prometheus from the histogram,
not inside the app, so they aggregate correctly across replicas."""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

CHECKOUT_REQUESTS = Counter(
    "payment_checkout_requests_total",
    "Checkout requests by rail and outcome",
    ["rail", "outcome"],  # outcome: success | client_error | server_error
)

CHECKOUT_DURATION = Histogram(
    "payment_checkout_duration_seconds",
    "End-to-end checkout latency",
    ["rail"],
    # Bucket boundary at 0.15s so the 150ms p99 SLO can be measured exactly.
    buckets=(0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.15, 0.2, 0.3, 0.5, 1.0, 2.5),
)

CHECKOUT_AMOUNT = Counter(
    "payment_checkout_amount_inr_total",
    "Checkout volume in INR by outcome",
    ["rail", "outcome"],
)

BUILD_INFO = Gauge(
    "payment_build_info",
    "Build metadata; value is always 1",
    ["version", "git_sha"],
)

LEDGER_POOL_SIZE = Gauge("payment_ledger_pool_size", "Configured ledger connection pool size", ["backend"])

LEDGER_IN_USE = Gauge("payment_ledger_connections_in_use", "Ledger connections currently checked out", ["backend"])

LEDGER_ACQUIRE = Histogram(
    "payment_ledger_acquire_seconds",
    "Time waiting for a ledger connection (queueing when the pool is exhausted)",
    ["backend"],
    buckets=(0.0005, 0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0),
)

LEDGER_WRITE = Histogram(
    "payment_ledger_write_seconds",
    "Time to write a ledger entry once a connection is held",
    ["backend"],
    buckets=(0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0),
)
