import asyncio
import os
import uuid

import pytest

from app.engine import calculate_settlement
from app.ledger import LedgerUnavailable, PostgresLedger, SimulatedLedger

RULES = {"upi_mdr_bps": 0, "card_mdr_bps": 30, "promo_cashback_pct": 1.5}


def _settlement():
    return calculate_settlement(f"T-{uuid.uuid4().hex[:10]}", 500.0, "UPI", True, RULES)


def test_simulated_pool_exhaustion_raises_ledger_unavailable():
    """With a pool of 1 and a slow write, a second concurrent write must time out
    instead of queueing forever."""
    cfg = {"pool_size": 1, "write_latency_ms": 300, "acquire_timeout_ms": 50}

    async def scenario():
        ledger = SimulatedLedger()
        await ledger.start(cfg)
        first = asyncio.create_task(ledger.write(_settlement(), "M1", cfg))
        await asyncio.sleep(0.01)
        with pytest.raises(LedgerUnavailable):
            await ledger.write(_settlement(), "M1", cfg)
        await first

    asyncio.run(scenario())


# ---------------------------------------------------------------- real Postgres
# CI runs these against a Postgres service container (DATABASE_URL is set there).

requires_db = pytest.mark.skipif(not os.getenv("DATABASE_URL"), reason="DATABASE_URL not set")


@requires_db
def test_postgres_write_persists_entry():
    async def scenario():
        import asyncpg

        ledger = PostgresLedger(os.environ["DATABASE_URL"])
        await ledger.start({"pool_size": 2})
        s = _settlement()
        await ledger.write(s, "M-INT", {"acquire_timeout_ms": 1000})
        await ledger.close()

        conn = await asyncpg.connect(os.environ["DATABASE_URL"])
        row = await conn.fetchrow(
            "SELECT rail, merchant_id, amount_inr FROM ledger_entries WHERE txn_id = $1",
            s.txn_id,
        )
        await conn.close()
        assert row["rail"] == "UPI"
        assert row["merchant_id"] == "M-INT"
        assert float(row["amount_inr"]) == 500.0

    asyncio.run(scenario())


@requires_db
def test_postgres_pool_exhaustion_raises_ledger_unavailable():
    """A slow query (injected pg_sleep) holds the only connection; the next write
    must give up after acquire_timeout_ms and surface as LedgerUnavailable (HTTP 503)."""

    async def scenario():
        ledger = PostgresLedger(os.environ["DATABASE_URL"])
        await ledger.start({"pool_size": 1})
        slow = asyncio.create_task(ledger.write(_settlement(), "M1", {"write_latency_ms": 500}))
        await asyncio.sleep(0.1)
        with pytest.raises(LedgerUnavailable):
            await ledger.write(_settlement(), "M1", {"acquire_timeout_ms": 50})
        await slow
        await ledger.close()

    asyncio.run(scenario())


@requires_db
def test_two_replicas_starting_together_create_schema_once():
    """Both replicas run CREATE TABLE at startup; the advisory lock prevents a race."""

    async def scenario():
        a = PostgresLedger(os.environ["DATABASE_URL"])
        b = PostgresLedger(os.environ["DATABASE_URL"])
        await asyncio.gather(a.start({"pool_size": 1}), b.start({"pool_size": 1}))
        await asyncio.gather(a.close(), b.close())

    asyncio.run(scenario())
