from __future__ import annotations

import pytest

from backend.app import api_commercial
from backend.app.db.supabase import SupabaseError


class FakeDB:
    def __init__(self, *, existing=None, insert_error=None):
        self.existing = existing or []
        self.insert_error = insert_error
        self.inserted = []

    async def select(self, table, *, params=None):
        if table == "hermes_services":
            return [{
                "id": "service-1",
                "status": "available",
                "metadata": {"external_product_id": "kiwify-product-1"},
            }]
        if table == "hermes_service_orders":
            return self.existing
        raise AssertionError(f"unexpected select: {table}")

    async def insert(self, table, values):
        assert table == "hermes_service_orders"
        self.inserted.append(values)
        if self.insert_error:
            raise self.insert_error
        return {"id": "order-1", **values}


@pytest.mark.asyncio
async def test_paid_service_order_created_only_for_approved_payment(monkeypatch):
    fake = FakeDB()
    monkeypatch.setattr(api_commercial, "db", fake)
    event = {"event_type": "PURCHASE_APPROVED", "amount": 49.9, "currency": "BRL"}
    payload = {
        "order_id": "order-123",
        "product_id": "kiwify-product-1",
        "Customer": {"email": "buyer@example.com"},
    }

    result = await api_commercial._persist_paid_service_order(payload, event, {"id": "event-1"})

    assert result["created"] is True
    assert result["order"]["status"] == "awaiting_brief"
    assert fake.inserted[0]["payment_event_id"] == "event-1"
    assert fake.inserted[0]["customer_email"] == "buyer@example.com"


@pytest.mark.asyncio
async def test_non_approved_event_never_creates_service_order(monkeypatch):
    fake = FakeDB()
    monkeypatch.setattr(api_commercial, "db", fake)

    result = await api_commercial._persist_paid_service_order(
        {"order_id": "order-123", "product_id": "kiwify-product-1"},
        {"event_type": "PAYMENT_PENDING", "amount": 49.9, "currency": "BRL"},
        None,
    )

    assert result is None
    assert fake.inserted == []


@pytest.mark.asyncio
async def test_duplicate_provider_order_returns_existing_order(monkeypatch):
    existing = [{
        "id": "order-existing",
        "provider": "kiwify",
        "external_order_id": "order-123",
        "status": "awaiting_brief",
    }]
    fake = FakeDB(existing=existing, insert_error=SupabaseError("duplicate key value violates unique constraint"))
    monkeypatch.setattr(api_commercial, "db", fake)

    result = await api_commercial._persist_paid_service_order(
        {"order_id": "order-123", "product_id": "kiwify-product-1"},
        {"event_type": "PURCHASE_APPROVED", "amount": 49.9, "currency": "BRL"},
        {"id": "event-1"},
    )

    assert result["created"] is False
    assert result["duplicate"] is True
    assert result["order"]["id"] == "order-existing"
