from fastapi.testclient import TestClient

from backend.app.main import app, settings


def test_private_api_rejects_missing_session(monkeypatch):
    monkeypatch.setattr(settings, "hermes_admin_password", "test-admin-password")
    monkeypatch.setattr(settings, "hermes_session_secret", "test-session-secret")
    with TestClient(app, base_url="https://testserver") as client:
        response = client.get("/api/v1/auth/verify")
    assert response.status_code == 401


def test_private_api_accepts_password_login_and_session(monkeypatch):
    monkeypatch.setattr(settings, "hermes_admin_password", "test-admin-password")
    monkeypatch.setattr(settings, "hermes_session_secret", "test-session-secret")
    with TestClient(app, base_url="https://testserver") as client:
        login = client.post("/api/v1/auth/login", json={"password": "test-admin-password"})
        verify = client.get("/api/v1/auth/verify")
    assert login.status_code == 200
    assert login.json()["authenticated"] is True
    assert verify.status_code == 200
    assert verify.json() == {"authenticated": True}


def test_private_api_rejects_wrong_password(monkeypatch):
    monkeypatch.setattr(settings, "hermes_admin_password", "test-admin-password")
    monkeypatch.setattr(settings, "hermes_session_secret", "test-session-secret")
    with TestClient(app, base_url="https://testserver") as client:
        response = client.post("/api/v1/auth/login", json={"password": "wrong-password"})
    assert response.status_code == 401


def test_private_api_fails_closed_without_session_configuration(monkeypatch):
    monkeypatch.setattr(settings, "hermes_admin_password", None)
    monkeypatch.setattr(settings, "hermes_session_secret", None)
    with TestClient(app, base_url="https://testserver") as client:
        response = client.get("/api/v1/auth/verify")
    assert response.status_code == 503


def test_liveness_endpoint_remains_public(monkeypatch):
    monkeypatch.setattr(settings, "hermes_admin_password", "test-admin-password")
    monkeypatch.setattr(settings, "hermes_session_secret", "test-session-secret")
    with TestClient(app, base_url="https://testserver") as client:
        response = client.get("/health")
    assert response.status_code == 200
