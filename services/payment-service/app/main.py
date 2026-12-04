"""Payment service: UPI/card checkout API with Prometheus metrics and JSON logs."""

from __future__ import annotations

import logging
import os
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field

from app.config import ConfigStore, config_path_from_env
from app.engine import calculate_settlement
from app.ledger import Ledger, LedgerUnavailable, PostgresLedger, SimulatedLedger
from app.logging_setup import configure_logging
from app.metrics import BUILD_INFO, CHECKOUT_AMOUNT, CHECKOUT_DURATION, CHECKOUT_REQUESTS

VERSION = os.getenv("APP_VERSION", "dev")
GIT_SHA = os.getenv("GIT_SHA", "unknown")

log = logging.getLogger("payment-service")


class CheckoutRequest(BaseModel):
    amount_inr: float = Field(gt=0, le=1_000_000)
    rail: str = Field(pattern="^(?i)(upi|card)$")
    promo_applied: bool = False
    merchant_id: str = Field(min_length=1, max_length=64)


config_store = ConfigStore(config_path_from_env())
_dsn = os.getenv("DATABASE_URL", "")
ledger: Ledger = PostgresLedger(_dsn) if _dsn else SimulatedLedger()


@asynccontextmanager
async def lifespan(_: FastAPI):
    configure_logging(os.getenv("LOG_LEVEL", "INFO"))
    BUILD_INFO.labels(version=VERSION, git_sha=GIT_SHA).set(1)
    cfg = config_store.get()  # fail fast on a broken config
    await ledger.start(cfg.get("ledger", {}))
    log.info("startup", extra={"version": VERSION, "git_sha": GIT_SHA, "ledger": ledger.backend})
    yield
    await ledger.close()


app = FastAPI(title="payment-service", version=VERSION, lifespan=lifespan)


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    """Liveness: the process is up. Deliberately does NOT check SLOs or
    dependencies, otherwise Kubernetes would restart pods during an incident."""
    return {"status": "ok"}


@app.get("/readyz")
async def readyz() -> dict[str, str]:
    """Readiness: config can be loaded, so the pod can serve traffic.

    The database is deliberately not checked here: it is shared by every replica, so a
    DB outage would mark all pods unready at once and turn a degraded service into no
    service. Checkout returns 503 instead, which the availability SLO counts."""
    try:
        config_store.get()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"config not loadable: {exc}") from exc
    return {"status": "ready", "version": VERSION}


@app.get("/metrics")
async def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.post("/api/checkout")
async def checkout(req: CheckoutRequest) -> dict[str, Any]:
    rail = req.rail.upper()
    txn_id = f"TXN-{uuid.uuid4().hex[:12].upper()}"
    start = time.perf_counter()
    outcome = "server_error"
    try:
        cfg = config_store.get()
        result = calculate_settlement(
            txn_id=txn_id,
            amount_inr=req.amount_inr,
            rail=rail,
            promo_applied=req.promo_applied,
            rules=cfg.get("payment_rules", {}),
        )
        await ledger.write(result, req.merchant_id, cfg.get("ledger", {}))
        outcome = "success"
        return {"ok": True, **result.__dict__, "version": VERSION}
    except ValueError as exc:
        outcome = "client_error"
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except LedgerUnavailable as exc:
        log.warning("ledger_unavailable", extra={"txn_id": txn_id, "rail": rail, "error": str(exc)})
        raise HTTPException(status_code=503, detail={"txn_id": txn_id, "error": "ledger unavailable"}) from exc
    except Exception as exc:
        log.exception(
            "checkout_failed",
            extra={"txn_id": txn_id, "rail": rail, "merchant_id": req.merchant_id},
        )
        raise HTTPException(status_code=500, detail={"txn_id": txn_id, "error": type(exc).__name__}) from exc
    finally:
        elapsed = time.perf_counter() - start
        CHECKOUT_DURATION.labels(rail=rail).observe(elapsed)
        CHECKOUT_REQUESTS.labels(rail=rail, outcome=outcome).inc()
        CHECKOUT_AMOUNT.labels(rail=rail, outcome=outcome).inc(req.amount_inr)
        log.info(
            "checkout",
            extra={"txn_id": txn_id, "rail": rail, "outcome": outcome, "latency_ms": round(elapsed * 1000, 2)},
        )
