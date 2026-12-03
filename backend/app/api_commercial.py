from __future__ import annotations

import hmac
import json
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request
from redis.asyncio import Redis

from .core.config import get_settings
from .db.supabase import SupabaseREST, SupabaseError
from .services.hotmart import HotmartClient, HotmartError
from .services.kiwify import normalize_kiwify_event, sanitize_kiwify_payload, verify_kiwify_signature
from .services.shopify import normalize_shopify_domain, normalize_shopify_event, sanitize_shopify_payload, verify_shopify_signature
from .services.integrations import integration_service
from .services.persistence import PersistentStore
from .services.telegram import TelegramNotifier
from .services.ebook_delivery import sync_kiwify_ebook_access

router = APIRouter()
settings = get_settings()
db = SupabaseREST(settings)
store = PersistentStore(db)
hotmart = HotmartClient(settings)
telegram = TelegramNotifier(settings)


async def _persist_paid_service_order(payload: dict[str, Any], event: dict[str, Any], payment_event: dict[str, Any] | None) -> dict[str, Any] | None:
    """Create one fulfillment order only for a verified, persisted Kiwify payment."""
    if event.get("event_type") != "PURCHASE_APPROVED":
        return None

    product = payload.get("Product") or payload.get("product") or {}
    external_product_id = str(
        payload.get("product_id")
        or payload.get("product_ref")
        or (product.get("product_id") if isinstance(product, dict) else "")
        or (product.get("id") if isinstance(product, dict) else "")
    ).strip()
    order_id = str(payload.get("order_id") or payload.get("order_ref") or "").strip()
    if not external_product_id or not order_id:
        return None

    services = await db.select("hermes_services", params={"select": "*", "limit": "100"})
    service = next((
        item for item in services
        if str((item.get("metadata") or {}).get("external_product_id") or "") == external_product_id
        and item.get("status") == "available"
    ), None)
    if not service:
        return None

    customer = payload.get("Customer") or payload.get("customer") or {}
    customer_email = str(
        (customer.get("email") if isinstance(customer, dict) else "")
        or payload.get("customer_email")
        or ""
    ).strip().lower()[:320] or None

    values = {
        "provider": "kiwify",
        "external_order_id": order_id,
        "payment_event_id": (payment_event or {}).get("id"),
        "service_id": service["id"],
        "external_product_id": external_product_id,
        "customer_email": customer_email,
        "amount": event.get("amount"),
        "currency": event.get("currency") or "BRL",
        "status": "awaiting_brief",
        "deliverable": {},
    }
    try:
        row = await db.insert("hermes_service_orders", values)
        return {"created": True, "order": row}
    except SupabaseError as exc:
        message = str(exc).lower()
        if "duplicate" not in message and "unique" not in message and "23505" not in message:
            raise
        existing = await db.select(
            "hermes_service_orders",
            params={"select": "*", "provider": "eq.kiwify", "external_order_id": f"eq.{order_id}", "limit": "1"},
        )
        return {"created": False, "duplicate": True, "order": existing[0] if existing else None}


@router.get("/api/v1/service-orders")
async def list_service_orders() -> dict[str, Any]:
    rows = await db.select("hermes_service_orders", params={"select": "*,hermes_services(title,briefing)", "order": "created_at.desc", "limit": "100"})
    return {"items": rows}


@router.post("/api/v1/service-orders/{order_id}/transition")
async def transition_service_order(order_id: str, request: Request) -> dict[str, Any]:
    """Advance a paid service order through explicit, evidence-backed manual gates."""
    try:
        body = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="invalid JSON body") from exc
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="body must be an object")

    rows = await db.select("hermes_service_orders", params={"select": "*", "id": f"eq.{order_id}", "limit": "1"})
    if not rows:
        raise HTTPException(status_code=404, detail="service order not found")
    order = rows[0]
    current = str(order.get("status") or "")
    target = str(body.get("status") or "")
    transitions = {
        "awaiting_brief": {"ready_for_execution"},
        "ready_for_execution": {"in_progress"},
        "in_progress": {"validation_required"},
        "validation_required": {"completed"},
        "completed": {"delivered"},
    }
    if target not in transitions.get(current, set()):
        raise HTTPException(status_code=409, detail=f"invalid transition: {current} -> {target}")

    values: dict[str, Any] = {"status": target}
    if target == "ready_for_execution":
        briefing = str(body.get("briefing") or "").strip()
        if len(briefing) < 20:
            raise HTTPException(status_code=422, detail="briefing with at least 20 characters is required")
        values["briefing"] = briefing[:12000]
    elif target == "validation_required":
        notes = str(body.get("execution_notes") or "").strip()
        if len(notes) < 20:
            raise HTTPException(status_code=422, detail="execution notes are required before validation")
        values["execution_notes"] = notes[:12000]
    elif target == "completed":
        deliverable = body.get("deliverable")
        if body.get("validation_passed") is not True or not isinstance(deliverable, dict) or not deliverable:
            raise HTTPException(status_code=422, detail="explicit validation_passed=true and deliverable metadata are required")
        values["deliverable"] = deliverable
    elif target == "delivered":
        reference = str(body.get("delivery_reference") or "").strip()
        if len(reference) < 4:
            raise HTTPException(status_code=422, detail="delivery_reference is required after actual delivery")
        values["deliverable"] = {**(order.get("deliverable") or {}), "delivery_reference": reference, "delivered_at": datetime.now(timezone.utc).isoformat()}

    values["updated_at"] = datetime.now(timezone.utc).isoformat()
    updated = await db.update("hermes_service_orders", values, where={"id": f"eq.{order_id}"})
    return {"ok": True, "order": updated}



def _ai_provider_key_configured(provider: str, settings: Any) -> bool:
    """Check only whether a provider credential exists; never expose the secret."""
    provider = (provider or "").strip().lower()
    if provider == "gemini":
        return bool(settings.gemini_api_key or settings.ai_api_key)
    if provider == "openai":
        return bool(settings.openai_api_key)
    if provider == "groq":
        return bool(settings.groq_api_key)
    return False


@router.get("/ready")
async def ready() -> dict[str, Any]:
    """Check live dependencies; never expose secret values."""
    supabase_ok = await db.health()
    redis_ok = False
    if settings.redis_url:
        client = Redis.from_url(
            settings.redis_url,
            decode_responses=True,
            socket_connect_timeout=3,
            socket_timeout=3,
        )
        try:
            redis_ok = bool(await client.ping())
        except Exception:
            redis_ok = False
        finally:
            await client.aclose()

    provider = settings.ai_provider.strip().lower()
    primary_ai_ok = _ai_provider_key_configured(provider, settings)
    fallback_provider = (settings.ai_fallback_provider or "").strip().lower()
    fallback_ai_ok = _ai_provider_key_configured(fallback_provider, settings)
    ai_ok = primary_ai_ok or fallback_ai_ok
    ai_message = "Primary configured: " + str(primary_ai_ok) + "; fallback " + fallback_provider + " configured: " + str(fallback_ai_ok)

    configured = {x["name"].lower(): x for x in integration_service.status()}
    checks: list[dict[str, Any]] = [
        {
            "name": "Supabase",
            "status": "ready" if supabase_ok else "error",
            "configured": supabase_ok,
            "message": "Conexão REST validada" if supabase_ok else "Banco inacessível ou credencial de servidor inválida.",
            "required": True,
        },
        {
            "name": "Redis",
            "status": "ready" if redis_ok else "error",
            "configured": redis_ok,
            "message": "PING confirmado" if redis_ok else "Fila indisponível; verifique REDIS_URL e o serviço Key Value.",
            "required": True,
        },
        {
            "name": "AI",
            "status": "ready" if ai_ok else "error",
            "configured": ai_ok,
            "message": ai_message if ai_ok else "Nenhum provedor de IA real está configurado.",
            "required": True,
        },
    ]

    for name in ("Hotmart", "Kiwify", "Shopify", "Telegram"):
        item = configured[name.lower()]
        if name == "Kiwify":
            # Kiwify's integration registry uses "configured" when the API
            # credentials exist, not "connected". Do not misreport configured
            # credentials as missing; the authenticated status endpoint performs
            # the real OAuth + products request before declaring it connected.
            api_configured = item["status"] in {"configured", "connected"}
            webhook_only = item["status"] == "webhook_configured"
            missing_kiwify_credentials = [
                env_name for env_name, value in (
                    ("KIWIFY_API_CLIENT_ID", settings.kiwify_api_client_id),
                    ("KIWIFY_API_CLIENT_SECRET", settings.kiwify_api_client_secret),
                    ("KIWIFY_ACCOUNT_ID", settings.kiwify_account_id),
                ) if not str(value or "").strip()
            ]
            kiwify_message = item["message"]
            if missing_kiwify_credentials:
                kiwify_message += " Variáveis ausentes no backend: " + ", ".join(missing_kiwify_credentials) + "."
            elif api_configured:
                kiwify_message += " A identidade da conta foi validada em /api/v1/kiwify/status; confirme que é a mesma loja do Dashboard antes de publicar."
            checks.append({
                "name": name,
                "status": "configured" if api_configured else ("webhook_only" if webhook_only else "optional_missing"),
                "configured": api_configured or webhook_only,
                "message": kiwify_message,
                "required": False,
            })
        elif name == "Shopify":
            webhook_configured = item["status"] == "configured"
            checks.append({
                "name": name,
                "status": "configured" if webhook_configured else "optional_missing",
                "configured": webhook_configured,
                "message": item["message"],
                "required": False,
            })
        else:
            checks.append({
                "name": name,
                "status": "ready" if item["status"] == "connected" else "optional_missing",
                "configured": item["status"] == "connected",
                "message": item["message"],
                "required": False,
            })

    image_provider = (settings.ai_image_provider or "").strip().lower()
    image_configured = image_provider == "ovhcloud" or (image_provider == "aihorde" and bool(settings.ai_horde_api_key))
    checks.append({
        "name": "AI Cover Generator",
        "status": "ready" if image_configured else "optional_missing",
        "configured": image_configured,
        "message": (
            (f"OVHcloud SDXL configured with {settings.ovhcloud_image_model}; anonymous limit is 2 requests/minute/IP." if image_provider == "ovhcloud" else f"AI Horde configured with {settings.ai_horde_model}; live worker availability is verified during generation.")
            if image_configured
            else "Configure AI_IMAGE_PROVIDER=ovhcloud for free anonymous SDXL covers, or a supported alternate provider."
        ),
        "required": False,
    })

    critical_ready = all(item["configured"] for item in checks if item["required"])
    return {
        "status": "ready" if critical_ready else "degraded",
        "service": "hermes-pro-api",
        "checks": checks,
    }


@router.get("/api/v1/hotmart/products")
async def hotmart_products() -> dict[str, Any]:
    try:
        return {"items": await hotmart.list_products()}
    except HotmartError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/api/v1/hotmart/products/{ucode}/offers")
async def hotmart_offers(ucode: str) -> dict[str, Any]:
    try:
        return {"items": await hotmart.list_offers(ucode)}
    except HotmartError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/api/v1/webhooks/hotmart")
async def hotmart_webhook(request: Request, x_hotmart_hottok: str | None = Header(default=None)) -> dict[str, Any]:
    expected = settings.hotmart_webhook_token
    if not expected:
        raise HTTPException(status_code=503, detail="Hotmart webhook token is not configured")
    if not hmac.compare_digest(x_hotmart_hottok or "", expected):
        raise HTTPException(status_code=401, detail="invalid Hotmart webhook token")
    payload = await request.json()
    event_type = str(payload.get("event") or payload.get("event_type") or "UNKNOWN")
    event_id = payload.get("id")
    data = payload.get("data") or {}
    purchase = data.get("purchase") or {}
    price = purchase.get("price") or data.get("price") or {}
    amount = price.get("value") if isinstance(price, dict) else None
    currency = price.get("currency_code") if isinstance(price, dict) else None
    try:
        await store.append_event("hotmart", event_type, payload, external_id=str(event_id) if event_id else None, amount=float(amount) if amount is not None else None, currency=currency)
    except SupabaseError as exc:
        if "duplicate" not in str(exc).lower() and "unique" not in str(exc).lower():
            raise HTTPException(status_code=503, detail=str(exc)) from exc
    await telegram.send(f"Hermes Pro / Hotmart\nEvento: {event_type}\nValor: {amount} {currency or ''}".strip())
    return {"ok": True, "event": event_type}



@router.post("/api/v1/webhooks/kiwify/test")
async def kiwify_webhook_test(request: Request) -> dict[str, Any]:
    """Validate Kiwify's signed test delivery without recording a sale or touching buyer data."""
    secret = settings.kiwify_webhook_token or ""
    if not secret:
        raise HTTPException(status_code=503, detail="Kiwify webhook signing token is not configured")

    raw_body = await request.body()
    signature = request.query_params.get("signature", "")
    if not verify_kiwify_signature(raw_body, secret, signature):
        raise HTTPException(status_code=401, detail="invalid Kiwify webhook signature")

    try:
        payload = json.loads(raw_body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail="invalid JSON payload") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="webhook payload must be a JSON object")

    event_name = str(payload.get("webhook_event_type") or payload.get("event") or "unknown").strip()[:80]
    return {
        "ok": True,
        "test": True,
        "persisted": False,
        "event": event_name,
        "message": "Assinatura e formato do webhook validados; nenhum evento comercial foi registrado.",
    }


@router.post("/api/v1/webhooks/kiwify")
async def kiwify_webhook(request: Request) -> dict[str, Any]:
    """Receive Kiwify JSON events signed with HMAC-SHA1 over the raw body."""
    secret = settings.kiwify_webhook_token or ""
    if not secret:
        raise HTTPException(status_code=503, detail="Kiwify webhook signing token is not configured")

    raw_body = await request.body()
    signature = request.query_params.get("signature", "")
    if not verify_kiwify_signature(raw_body, secret, signature):
        raise HTTPException(status_code=401, detail="invalid Kiwify webhook signature")

    try:
        payload = json.loads(raw_body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail="invalid JSON payload") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="webhook payload must be a JSON object")

    try:
        event = normalize_kiwify_event(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    event_duplicate = False
    try:
        payment_event = await store.append_event(
            "kiwify",
            event["event_type"],
            sanitize_kiwify_payload(payload),
            external_id=event["external_id"],
            amount=event["amount"],
            currency=event["currency"],
        )
    except SupabaseError as exc:
        message = str(exc).lower()
        if "duplicate" not in message and "unique" not in message and "23505" not in message:
            raise HTTPException(status_code=503, detail="could not persist Kiwify event; webhook may be retried") from exc
        event_duplicate = True
        existing_events = await db.select(
            "hermes_sales_events",
            params={"select": "*", "provider": "eq.kiwify", "external_id": f"eq.{event['external_id']}", "limit": "1"},
        )
        payment_event = existing_events[0] if existing_events else None

    service_order = None
    ebook_access = None
    try:
        ebook_access = await sync_kiwify_ebook_access(db, settings, payload, event)
        service_order = await _persist_paid_service_order(payload, event, payment_event)
        if event["event_type"] in {"PURCHASE_REFUNDED", "PURCHASE_CHARGEBACK"}:
            order_id = str(payload.get("order_id") or payload.get("order_ref") or "").strip()
            if order_id:
                await db.update(
                    "hermes_service_orders",
                    {"status": "payment_reversed", "updated_at": datetime.now(timezone.utc).isoformat()},
                    where={"provider": "eq.kiwify", "external_order_id": f"eq.{order_id}"},
                )
    except SupabaseError as exc:
        # Return 503 so Kiwify retries; event persistence is idempotent and order creation is unique.
        raise HTTPException(status_code=503, detail="payment event persisted but fulfillment order processing failed; webhook may be retried") from exc

    return {
        "ok": True,
        "duplicate": event_duplicate,
        "event": event["event_type"],
        "ebook_access": ebook_access,
        "service_order": (
            {"created": service_order.get("created"), "duplicate": service_order.get("duplicate", False),
             "id": (service_order.get("order") or {}).get("id"), "status": (service_order.get("order") or {}).get("status")}
            if service_order else None
        ),
    }

@router.post("/api/v1/webhooks/shopify")
async def shopify_webhook(
    request: Request,
    x_shopify_hmac_sha256: str | None = Header(default=None),
    x_shopify_topic: str | None = Header(default=None),
    x_shopify_webhook_id: str | None = Header(default=None),
    x_shopify_shop_domain: str | None = Header(default=None),
) -> dict[str, Any]:
    """Accept only signed Shopify paid-order/refund events; buyer PII is discarded."""
    secret = settings.shopify_webhook_secret or ""
    expected_domain = normalize_shopify_domain(settings.shopify_store_domain)
    if not secret or not expected_domain:
        raise HTTPException(status_code=503, detail="Shopify webhook credentials are not configured")

    raw_body = await request.body()
    if not verify_shopify_signature(raw_body, secret, x_shopify_hmac_sha256 or ""):
        raise HTTPException(status_code=401, detail="invalid Shopify webhook signature")

    received_domain = normalize_shopify_domain(x_shopify_shop_domain)
    if not received_domain or not hmac.compare_digest(received_domain, expected_domain):
        raise HTTPException(status_code=403, detail="Shopify store domain does not match configured store")

    try:
        payload = json.loads(raw_body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail="invalid JSON payload") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="webhook payload must be a JSON object")

    topic = str(x_shopify_topic or "").strip().lower()
    if not topic:
        raise HTTPException(status_code=400, detail="missing Shopify webhook topic")
    try:
        event = normalize_shopify_event(topic, payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if event is None:
        return {"ok": True, "ignored": True, "topic": topic}

    safe_payload = sanitize_shopify_payload(topic, payload, event, x_shopify_webhook_id)
    try:
        await store.append_event(
            "shopify",
            event["event_type"],
            safe_payload,
            external_id=event["external_id"],
            amount=event["amount"],
            currency=event["currency"],
        )
    except SupabaseError as exc:
        message = str(exc).lower()
        if "duplicate" in message or "unique" in message or "23505" in message:
            return {"ok": True, "duplicate": True, "event": event["event_type"]}
        raise HTTPException(status_code=503, detail="could not persist Shopify event; webhook may be retried") from exc

    return {"ok": True, "duplicate": False, "event": event["event_type"]}

