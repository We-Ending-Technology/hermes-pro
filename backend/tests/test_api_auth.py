from fastapi.testclient import TestClient

from backend.app.main import app


def test_command_center_api_is_available_without_login():
    with TestClient(app, base_url="https://testserver") as client:
        response = client.get("/api/v1/agents")
    assert response.status_code == 200
    assert "agents" in response.json()


def test_password_login_routes_are_not_registered():
    with TestClient(app, base_url="https://testserver") as client:
        login = client.post("/api/v1/auth/login", json={"password": "not-used"})
        verify = client.get("/api/v1/auth/verify")
    assert login.status_code == 404
    assert verify.status_code == 404


def test_health_remains_available_without_login():
    with TestClient(app, base_url="https://testserver") as client:
        response = client.get("/health")
    assert response.status_code == 200
