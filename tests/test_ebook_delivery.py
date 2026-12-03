from __future__ import annotations

import hashlib
import hmac
from types import SimpleNamespace

import pytest

from backend.app.services import ebook_delivery


class FakeDB:
    def __init__(self):
        self.access = []
        self.tokens = []
        self.inserts = []

    async def select(self, table, *, params=None):
        params = params or {}
        if table == "hermes_ebook_delivery_products":
            return [{
                "id": "delivery-product-1",
                "external_product_id": "kiwify-product-1",
                "slug": "ebook-teste",
                "title": "E-book de teste",
                "storage_bucket": "ebooks",
                "storage_path": "test/file.pdf",
                "enabled": True,
            }]
        if table == "hermes_ebook_access":
            order_id = str(params.get("external_order_id", "")).removeprefix("eq.")
            email_hash = str(params.get("customer_email_hash", "")).removeprefix("eq.")
            status = str(params.get("status", "")).removeprefix("eq.")
            rows = self.access
            if order_id:
                rows = [row for row in rows if row["external_order_id"] == order_id]
            if email_hash:
                rows = [row for row in rows if row.get("customer_email_hash") == email_hash]
            if status:
                rows = [row for row in rows if row["status"] == status]
            return rows[:1]
        if table == "hermes_ebook_download_tokens":
            return []
        raise AssertionError(f"unexpected table: {table}")

    async def insert(self, table, values):
        self.inserts.append((table, values))
        row = {"id": f"row-{len(self.inserts)}", **values}
        if table == "hermes_ebook_access":
            self.access.append(row)
        elif table == "hermes_ebook_download_tokens":
            self.tokens.append(row)
        return row

    async def update(self, table, values, *, where):
        if table == "hermes_ebook_access":
            for row in self.access:
                if row["external_order_id"] == where["external_order_id"].removeprefix("eq."):
                    row.update(values)
                    return row
        raise AssertionError(f"unexpected update: {table}")


@pytest.mark.asyncio
async def test_approved_purchase_creates_hmac_entitlement_without_plain_email():
    fake = FakeDB()
    config = SimpleNamespace(kiwify_webhook_token="test-webhook-secret")
    result = await ebook_delivery.sync_kiwify_ebook_access(
        fake,
        config,
        {
            "order_id": "order-123",
            "product_id": "kiwify-product-1",
            "Customer": {"email": "Buyer@Example.com"},
        },
        {"event_type": "PURCHASE_APPROVED"},
    )
    expected = hmac.new(b"test-webhook-secret", b"buyer@example.com", hashlib.sha256).hexdigest()
    assert result == {"created": True, "status": "active"}
    assert fake.access[0]["customer_email_hash"] == expected
    assert "customer_email" not in fake.access[0]


@pytest.mark.asyncio
async def test_refund_before_approval_creates_tombstone_and_late_approval_cannot_reactivate():
    fake = FakeDB()
    config = SimpleNamespace(kiwify_webhook_token="test-webhook-secret")
    payload = {
        "order_id": "order-456",
        "product_id": "kiwify-product-1",
        "Customer": {"email": "buyer@example.com"},
    }
    refunded = await ebook_delivery.sync_kiwify_ebook_access(
        fake, config, payload, {"event_type": "PURCHASE_REFUNDED"}
    )
    approved = await ebook_delivery.sync_kiwify_ebook_access(
        fake, config, payload, {"event_type": "PURCHASE_APPROVED"}
    )
    assert refunded["status"] == "refunded"
    assert approved["status"] == "refunded"
    assert fake.access[0]["status"] == "refunded"


@pytest.mark.asyncio
async def test_pending_payment_never_creates_ebook_access():
    fake = FakeDB()
    config = SimpleNamespace(kiwify_webhook_token="test-webhook-secret")
    result = await ebook_delivery.sync_kiwify_ebook_access(
        fake,
        config,
        {"order_id": "order-789", "product_id": "kiwify-product-1", "Customer": {"email": "buyer@example.com"}},
        {"event_type": "PAYMENT_PENDING"},
    )
    assert result is None
    assert fake.access == []


def test_public_delivery_page_does_not_unlock_without_a_webhook_entitlement(monkeypatch):
    from fastapi.testclient import TestClient
    from backend.app.main import app
    from backend.app import main as main_module

    class FakeKiwifyClient:
        configured = True
        webhook_token = "test-webhook-secret"

        async def ensure_sales_webhook(self, callback_url):
            assert callback_url.endswith("/api/v1/webhooks/kiwify")
            return {"created": False, "webhook": {"triggers": ["compra_aprovada", "compra_reembolsada", "chargeback"]}}

    fake = FakeDB()
    monkeypatch.setattr(main_module, "kiwify_api_client", FakeKiwifyClient())
    monkeypatch.setattr(ebook_delivery, "db", fake)
    monkeypatch.setattr(ebook_delivery.settings, "kiwify_webhook_token", "test-webhook-secret")

    with TestClient(app, base_url="https://testserver") as client:
        page = client.get("/entrega/ebook-teste")
        denied = client.post("/entrega/ebook-teste", data={"email": "buyer@example.com"})

    assert page.status_code == 200
    assert "E-book de teste" in page.text
    assert denied.status_code == 200
    assert "Não encontramos uma compra aprovada" in denied.text
    assert "location" not in denied.headers
    assert fake.tokens == []


def test_delivery_page_stays_closed_until_webhook_triggers_are_confirmed(monkeypatch):
    from fastapi.testclient import TestClient
    from backend.app.main import app
    from backend.app import main as main_module

    class MissingKiwifyClient:
        configured = False
        webhook_token = ""

    monkeypatch.setattr(main_module, "kiwify_api_client", MissingKiwifyClient())
    monkeypatch.setattr(ebook_delivery, "_kiwify_webhook_ready", False)
    with TestClient(app, base_url="https://testserver") as client:
        response = client.get("/entrega/ebook-teste")
    assert response.status_code == 503
