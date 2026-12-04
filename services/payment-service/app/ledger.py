"""Ledger: every successful checkout is written as a ledger entry.

Two backends:
- PostgresLedger (when DATABASE_URL is set): real asyncpg connection pool. Pool size,
  acquire timeout and an optional injected query delay come from the config, so pool
  exhaustion and slow queries are real failure modes, not simulations.
- SimulatedLedger (no DATABASE_URL): a bounded semaphore with a configurable delay.
  Used by unit tests and quick local runs.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Protocol

from app.engine import Settlement
from app.metrics import LEDGER_ACQUIRE, LEDGER_IN_USE, LEDGER_POOL_SIZE, LEDGER_WRITE

log = logging.getLogger("payment-service.ledger")

SCHEMA = """
CREATE TABLE IF NOT EXISTS ledger_entries (
    id                 BIGSERIAL PRIMARY KEY,
    txn_id             TEXT UNIQUE NOT NULL,
    rail               TEXT NOT NULL,
    merchant_id        TEXT NOT NULL,
    amount_inr         NUMERIC(14, 2) NOT NULL,
    fee_inr            NUMERIC(14, 2) NOT NULL,
    cashback_inr       NUMERIC(14, 2) NOT NULL,
    net_settlement_inr NUMERIC(14, 2) NOT NULL,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""
SCHEMA_LOCK_ID = 7_310_001  # pg_advisory_lock key so replicas don't race on CREATE TABLE


class LedgerUnavailable(Exception):
    """No connection could be acquired in time (pool exhausted or database down)."""


class Ledger(Protocol):
    backend: str

    async def start(self, ledger_cfg: dict[str, Any]) -> None: ...
    async def write(self, s: Settlement, merchant_id: str, ledger_cfg: dict[str, Any]) -> None: ...
    async def close(self) -> None: ...


class SimulatedLedger:
    backend = "simulated"

    def __init__(self) -> None:
        self._pool_size = 0
        self._pool: asyncio.Semaphore | None = None

    async def start(self, ledger_cfg: dict[str, Any]) -> None:
        self._ensure_pool(int(ledger_cfg.get("pool_size", 32)))

    def _ensure_pool(self, size: int) -> asyncio.Semaphore:
        size = max(1, size)
        if self._pool is None or size != self._pool_size:
            self._pool = asyncio.Semaphore(size)
            self._pool_size = size
            LEDGER_POOL_SIZE.labels(backend=self.backend).set(size)
        return self._pool

    async def write(self, s: Settlement, merchant_id: str, ledger_cfg: dict[str, Any]) -> None:
        pool = self._ensure_pool(int(ledger_cfg.get("pool_size", 32)))
        timeout = float(ledger_cfg.get("acquire_timeout_ms", 1000)) / 1000
        start = time.perf_counter()
        try:
            await asyncio.wait_for(pool.acquire(), timeout)
        except TimeoutError as exc:
            raise LedgerUnavailable("ledger pool exhausted") from exc
        LEDGER_ACQUIRE.labels(backend=self.backend).observe(time.perf_counter() - start)
        LEDGER_IN_USE.labels(backend=self.backend).inc()
        try:
            write_start = time.perf_counter()
            await asyncio.sleep(float(ledger_cfg.get("write_latency_ms", 10)) / 1000)
            LEDGER_WRITE.labels(backend=self.backend).observe(time.perf_counter() - write_start)
        finally:
            LEDGER_IN_USE.labels(backend=self.backend).dec()
            pool.release()

    async def close(self) -> None:
        return None


class PostgresLedger:
    backend = "postgres"

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn
        self._pool: Any = None

    async def start(self, ledger_cfg: dict[str, Any], attempts: int = 30, delay_s: float = 2.0) -> None:
        import asyncpg

        size = max(1, int(ledger_cfg.get("pool_size", 10)))
        for attempt in range(1, attempts + 1):
            try:
                # The pool size is fixed for the pod's lifetime. A config change rolls
                # the pods (Helm checksum annotation), which recreates the pool.
                self._pool = await asyncpg.create_pool(self._dsn, min_size=1, max_size=size, command_timeout=5)
                break
            except (OSError, asyncpg.PostgresError) as exc:
                if attempt == attempts:
                    raise
                log.warning("ledger_connect_retry", extra={"attempt": attempt, "error": str(exc)})
                await asyncio.sleep(delay_s)
        async with self._pool.acquire() as conn:
            await conn.execute("SELECT pg_advisory_lock($1)", SCHEMA_LOCK_ID)
            try:
                await conn.execute(SCHEMA)
            finally:
                await conn.execute("SELECT pg_advisory_unlock($1)", SCHEMA_LOCK_ID)
        LEDGER_POOL_SIZE.labels(backend=self.backend).set(size)
        log.info("ledger_ready", extra={"backend": self.backend, "pool_size": size})

    async def write(self, s: Settlement, merchant_id: str, ledger_cfg: dict[str, Any]) -> None:
        timeout = float(ledger_cfg.get("acquire_timeout_ms", 1000)) / 1000
        start = time.perf_counter()
        try:
            conn = await self._pool.acquire(timeout=timeout)
        except (TimeoutError, OSError) as exc:
            raise LedgerUnavailable(f"could not get a ledger connection: {type(exc).__name__}") from exc
        LEDGER_ACQUIRE.labels(backend=self.backend).observe(time.perf_counter() - start)
        LEDGER_IN_USE.labels(backend=self.backend).inc()
        try:
            write_start = time.perf_counter()
            async with conn.transaction():
                # Chaos knob: an injected slow query that really holds the connection.
                delay_ms = float(ledger_cfg.get("write_latency_ms", 0))
                if delay_ms > 0:
                    await conn.execute("SELECT pg_sleep($1)", delay_ms / 1000)
                await conn.execute(
                    "INSERT INTO ledger_entries (txn_id, rail, merchant_id, amount_inr, fee_inr, cashback_inr,"
                    " net_settlement_inr) VALUES ($1, $2, $3, $4, $5, $6, $7)",
                    s.txn_id,
                    s.rail,
                    merchant_id,
                    s.amount_inr,
                    s.fee_inr,
                    s.cashback_inr,
                    s.net_settlement_inr,
                )
            LEDGER_WRITE.labels(backend=self.backend).observe(time.perf_counter() - write_start)
        finally:
            LEDGER_IN_USE.labels(backend=self.backend).dec()
            await self._pool.release(conn)

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
