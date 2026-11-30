from fastapi.testclient import TestClient

from app.main import app


def _client():
    return TestClient(app)


def test_health_and_ready():
    with _client() as c:
        assert c.get("/healthz").json() == {"status": "ok"}
        assert c.get("/readyz").status_code == 200


def test_checkout_success_is_recorded_in_metrics():
    with _client() as c:
        r = c.post("/api/checkout", json={"amount_inr": 500, "rail": "upi", "promo_applied": True, "merchant_id": "M1"})
        assert r.status_code == 200
        assert r.json()["rail"] == "UPI"
        body = c.get("/metrics").text
        assert 'payment_checkout_requests_total{outcome="success",rail="UPI"}' in body
        assert "payment_checkout_duration_seconds_bucket" in body


def test_invalid_rail_is_rejected():
    with _client() as c:
        r = c.post("/api/checkout", json={"amount_inr": 10, "rail": "crypto", "merchant_id": "M1"})
        assert r.status_code == 422
