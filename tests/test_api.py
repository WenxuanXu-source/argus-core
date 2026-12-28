from fastapi.testclient import TestClient

from argus.api.main import app

client = TestClient(app)


def test_health():
    r = client.get("/api/v1/health")
    assert r.status_code == 200
    body = r.json()
    assert body["system"] == "ARGUS Core"
    assert body["database"]["connected"] is True
    assert body["live_trading_enabled"] is False
    assert "data_volume" in body