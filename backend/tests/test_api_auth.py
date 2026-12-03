from fastapi.testclient import TestClient

from app.main import app, settings


def test_private_api_rejects_missing_key(monkeypatch):
    monkeypatch.setattr(settings, "hermes_api_key", "test-hermes-key")
    with TestClient(app) as client:
        response = client.get("/api/v1/auth/verify")
    assert response.status_code == 401


def test_private_api_accepts_valid_key(monkeypatch):
    monkeypatch.setattr(settings, "hermes_api_key", "test-hermes-key")
    with TestClient(app) as client:
        response = client.get(
            "/api/v1/auth/verify",
            headers={"X-Hermes-API-Key": "test-hermes-key"},
        )
    assert response.status_code == 200
    assert response.json() == {"authenticated": True}


def test_liveness_endpoint_remains_public(monkeypatch):
    monkeypatch.setattr(settings, "hermes_api_key", "test-hermes-key")
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 200
