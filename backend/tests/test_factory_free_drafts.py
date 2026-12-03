from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from backend.app import main


@pytest.fixture
def private_client(monkeypatch):
    monkeypatch.setattr(main.settings, "hermes_api_key", "test-factory-key")
    monkeypatch.setattr(main.settings, "sentinel_enabled", False)
    with TestClient(main.app) as client:
        yield client


def test_manual_product_draft_does_not_require_ai_budget(monkeypatch, private_client):
    now = datetime.now(timezone.utc).isoformat()
    row = {
        "id": "product-draft-1",
        "topic": "Gestão de estoque",
        "title": None,
        "status": "draft",
        "current_stage": "brief",
        "metadata": {"factory": {"mode": "manual_free_draft"}},
        "created_at": now,
    }
    monkeypatch.setattr(main.db, "insert", AsyncMock(return_value=row))
    monkeypatch.setattr(main, "_require_ai_budget", AsyncMock(side_effect=AssertionError("AI budget must not be checked")))

    response = private_client.post(
        "/api/v1/factory/products/draft",
        headers={"X-Hermes-API-Key": "test-factory-key"},
        json={"topic": "Gestão de estoque"},
    )

    assert response.status_code == 201
    assert response.json()["status"] == "draft"
    assert response.json()["metadata"]["factory"]["mode"] == "manual_free_draft"


def test_manual_service_draft_calculates_estimated_profit(monkeypatch, private_client):
    now = datetime.now(timezone.utc).isoformat()
    row = {
        "id": "service-draft-1",
        "title": "Configuração de automação",
        "briefing": "Configurar fluxo de atendimento.",
        "status": "candidate",
        "estimated_hours": 4,
        "estimated_value": 250,
        "estimated_cost": 30,
        "estimated_profit": 220,
        "metadata": {"factory": {"mode": "manual_free_draft"}},
        "created_at": now,
        "updated_at": now,
    }
    insert = AsyncMock(return_value=row)
    monkeypatch.setattr(main.db, "insert", insert)
    monkeypatch.setattr(main, "_require_ai_budget", AsyncMock(side_effect=AssertionError("AI budget must not be checked")))

    response = private_client.post(
        "/api/v1/factory/services/draft",
        headers={"X-Hermes-API-Key": "test-factory-key"},
        json={
            "title": "Configuração de automação",
            "briefing": "Configurar fluxo de atendimento.",
            "estimated_hours": 4,
            "estimated_value": 250,
            "estimated_cost": 30,
        },
    )

    assert response.status_code == 201
    assert response.json()["estimated_profit"] == 220
    inserted = insert.await_args.args[1]
    assert inserted["status"] == "candidate"
    assert inserted["metadata"]["factory"]["ai_generation"] == "not_requested"


def test_manual_service_draft_rejects_invalid_title(monkeypatch, private_client):
    insert = AsyncMock()
    monkeypatch.setattr(main.db, "insert", insert)

    response = private_client.post(
        "/api/v1/factory/services/draft",
        headers={"X-Hermes-API-Key": "test-factory-key"},
        json={"title": "x"},
    )

    assert response.status_code == 422
    insert.assert_not_awaited()
