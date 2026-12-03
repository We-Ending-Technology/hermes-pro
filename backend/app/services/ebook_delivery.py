from __future__ import annotations

import hashlib
import hmac
import html
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qs

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ..core.config import get_settings
from ..db.supabase import SupabaseREST, SupabaseError
from .storage import SupabaseStorage, StorageError

settings = get_settings()
db = SupabaseREST(settings)
router = APIRouter(tags=["ebook-delivery"])
_kiwify_webhook_ready = False


def set_kiwify_webhook_ready(ready: bool) -> None:
    global _kiwify_webhook_ready
    _kiwify_webhook_ready = bool(ready)


# Small in-process abuse guard for the single-instance free Render deployment.
# It never stores raw email addresses.
_attempts: dict[str, list[float]] = {}
_ATTEMPT_WINDOW_SECONDS = 900
_MAX_ATTEMPTS = 6
_TOKEN_TTL_SECONDS = 180
_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


def _order_id(payload: dict[str, Any]) -> str:
    return str(payload.get("order_id") or payload.get("order_ref") or "").strip()


def _product_id(payload: dict[str, Any]) -> str:
    product = payload.get("Product") or payload.get("product") or {}
    if not isinstance(product, dict):
        product = {}
    return str(
        payload.get("product_id")
        or payload.get("product_ref")
        or product.get("product_id")
        or product.get("id")
        or ""
    ).strip()


def _email_hash(email: str, secret: str) -> str:
    normalized = email.strip().lower()
    return hmac.new(secret.encode("utf-8"), normalized.encode("utf-8"), hashlib.sha256).hexdigest()


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


async def sync_kiwify_ebook_access(
    database: Any,
    config: Any,
    payload: dict[str, Any],
    event: dict[str, Any],
) -> dict[str, Any] | None:
    """Persist a minimal purchase entitlement from a signed Kiwify webhook.

    Only the email HMAC is kept; raw buyer PII is not stored. A revoked order
    is a tombstone: a late/duplicate approval can never reactivate it.
    """
    event_type = str(event.get("event_type") or "")
    if event_type not in {"PURCHASE_APPROVED", "PURCHASE_REFUNDED", "PURCHASE_CHARGEBACK"}:
        return None

    order_id = _order_id(payload)
    product_id = _product_id(payload)
    if not order_id:
        return None

    mapped = []
    if product_id:
        mapped = await database.select(
            "hermes_ebook_delivery_products",
            params={
                "select": "*",
                "provider": "eq.kiwify",
                "external_product_id": f"eq.{product_id}",
                "limit": "1",
            },
        )

    if event_type == "PURCHASE_APPROVED":
        if not mapped:
            return None
        customer = payload.get("Customer") or payload.get("customer") or {}
        if not isinstance(customer, dict):
            customer = {}
        email = str(customer.get("email") or payload.get("customer_email") or "").strip().lower()
        secret = str(config.kiwify_webhook_token or "")
        if not email or not secret:
            return None
        existing = await database.select(
            "hermes_ebook_access",
            params={
                "select": "id,status",
                "provider": "eq.kiwify",
                "external_order_id": f"eq.{order_id}",
                "limit": "1",
            },
        )
        if existing:
            return {"created": False, "duplicate": True, "status": existing[0].get("status")}
        values = {
            "provider": "kiwify",
            "external_order_id": order_id,
            "external_product_id": product_id,
            "customer_email_hash": _email_hash(email, secret),
            "status": "active",
            "last_event_type": event_type,
            "approved_at": datetime.now(timezone.utc).isoformat(),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        try:
            row = await database.insert("hermes_ebook_access", values)
            return {"created": True, "status": row.get("status", "active")}
        except SupabaseError as exc:
            message = str(exc).lower()
            if "duplicate" not in message and "unique" not in message and "23505" not in message:
                raise
            rows = await database.select(
                "hermes_ebook_access",
                params={
                    "select": "status",
                    "provider": "eq.kiwify",
                    "external_order_id": f"eq.{order_id}",
                    "limit": "1",
                },
            )
            return {"created": False, "duplicate": True, "status": rows[0].get("status") if rows else None}

    revoked_status = "refunded" if event_type == "PURCHASE_REFUNDED" else "chargeback"
    existing = await database.select(
        "hermes_ebook_access",
        params={
            "select": "id",
            "provider": "eq.kiwify",
            "external_order_id": f"eq.{order_id}",
            "limit": "1",
        },
    )
    now = datetime.now(timezone.utc).isoformat()
    if existing:
        await database.update(
            "hermes_ebook_access",
            {"status": revoked_status, "last_event_type": event_type, "revoked_at": now, "updated_at": now},
            where={"provider": "eq.kiwify", "external_order_id": f"eq.{order_id}"},
        )
        return {"created": False, "revoked": True, "status": revoked_status}

    # Insert a revocation tombstone if the refund/chargeback arrives before
    # the approval event. This prevents an out-of-order approval from granting access.
    if mapped:
        try:
            await database.insert("hermes_ebook_access", {
                "provider": "kiwify",
                "external_order_id": order_id,
                "external_product_id": product_id,
                "customer_email_hash": None,
                "status": revoked_status,
                "last_event_type": event_type,
                "revoked_at": now,
                "updated_at": now,
            })
            return {"created": False, "revoked": True, "status": revoked_status}
        except SupabaseError as exc:
            message = str(exc).lower()
            if "duplicate" not in message and "unique" not in message and "23505" not in message:
                raise
            # Resolve the race where approval inserted the entitlement between
            # our initial lookup and this refund tombstone insert.
            raced = await database.select(
                "hermes_ebook_access",
                params={
                    "select": "id",
                    "provider": "eq.kiwify",
                    "external_order_id": f"eq.{order_id}",
                    "limit": "1",
                },
            )
            if raced:
                await database.update(
                    "hermes_ebook_access",
                    {"status": revoked_status, "last_event_type": event_type, "revoked_at": now, "updated_at": now},
                    where={"provider": "eq.kiwify", "external_order_id": f"eq.{order_id}"},
                )
                return {"created": False, "revoked": True, "status": revoked_status}
    return None


async def _delivery_product(slug: str) -> dict[str, Any] | None:
    rows = await db.select(
        "hermes_ebook_delivery_products",
        params={"select": "*", "slug": f"eq.{slug}", "enabled": "eq.true", "limit": "1"},
    )
    return rows[0] if rows else None


def _page(title: str, message: str | None = None, *, success: bool = False) -> HTMLResponse:
    safe_title = html.escape(title)
    safe_message = html.escape(message or "")
    feedback = (
        f'<p class="feedback {"ok" if success else "error"}">{safe_message}</p>'
        if safe_message else ""
    )
    body = f"""<!doctype html>
<html lang="pt-BR">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<title>Entrega protegida | Hermes</title>
<style>
:root{{color-scheme:dark;font-family:Inter,system-ui,Arial,sans-serif;background:#090b12;color:#f4f6fb}}
*{{box-sizing:border-box}}body{{margin:0;min-height:100vh;display:grid;place-items:center;padding:24px}}
main{{width:min(100%,520px);border:1px solid #293247;border-radius:22px;padding:30px;background:linear-gradient(145deg,#151b2b,#0e111a);box-shadow:0 20px 70px #0008}}
small{{color:#8da5d6;letter-spacing:.18em;text-transform:uppercase}}h1{{font-size:26px;margin:12px 0}}p{{color:#b8c2d8;line-height:1.6}}
label{{display:block;margin:22px 0 8px;color:#e9eefb}}input{{width:100%;padding:15px;border:1px solid #3b4967;border-radius:12px;background:#080c15;color:#fff;font-size:16px}}
button{{width:100%;margin-top:16px;padding:15px;border:0;border-radius:12px;background:#4d86ff;color:#fff;font-weight:700;font-size:16px}}
.feedback{{padding:12px;border-radius:10px}}.error{{background:#38202b;color:#ffd3dc}}.ok{{background:#192a42;color:#dce8ff}}
footer{{margin-top:22px;color:#8490a7;font-size:12px}}
</style></head>
<body><main><small>Hermes · Biblioteca Digital</small><h1>{safe_title}</h1>
<p>Informe o mesmo e-mail utilizado na compra pela Kiwify. O Hermes consulta a confirmação de pagamento antes de liberar o arquivo.</p>
{feedback}
<form method="post">
<label for="email">E-mail da compra</label>
<input id="email" name="email" type="email" autocomplete="email" maxlength="320" required placeholder="voce@exemplo.com">
<button type="submit">Verificar minha compra</button>
</form>
<footer>O acesso é individual. A confirmação pode levar alguns instantes após o pagamento. Seu direito de solicitar reembolso permanece conforme as condições legais e da plataforma.</footer>
</main></body></html>"""
    response = HTMLResponse(body, headers={"Cache-Control": "no-store, max-age=0", "Pragma": "no-cache"})
    return response


def _allow_attempt(request: Request, email_hash: str) -> bool:
    now = time.monotonic()
    address = request.client.host if request.client else "unknown"
    keys = (
        hashlib.sha256(f"ip:{address}".encode("utf-8")).hexdigest(),
        hashlib.sha256(f"ip-email:{address}:{email_hash}".encode("utf-8")).hexdigest(),
    )
    pending: dict[str, list[float]] = {}
    for key in keys:
        recent = [stamp for stamp in _attempts.get(key, []) if now - stamp < _ATTEMPT_WINDOW_SECONDS]
        if len(recent) >= _MAX_ATTEMPTS:
            _attempts[key] = recent
            return False
        pending[key] = recent
    for key, recent in pending.items():
        recent.append(now)
        _attempts[key] = recent
    if len(_attempts) > 5000:
        for old_key, stamps in list(_attempts.items()):
            if not stamps or now - max(stamps) >= _ATTEMPT_WINDOW_SECONDS:
                _attempts.pop(old_key, None)
    return True


@router.get("/entrega/{slug}", response_class=HTMLResponse)
async def ebook_delivery_page(slug: str) -> HTMLResponse:
    if not _kiwify_webhook_ready:
        raise HTTPException(status_code=503, detail="Entrega temporariamente indisponível: confirmação Kiwify ainda não validada.")
    product = await _delivery_product(slug)
    if not product:
        raise HTTPException(status_code=404, detail="Página de entrega não encontrada.")
    return _page(str(product.get("title") or "Seu e-book"))


@router.post("/entrega/{slug}")
async def request_ebook_download(slug: str, request: Request):
    if not _kiwify_webhook_ready:
        raise HTTPException(status_code=503, detail="Entrega temporariamente indisponível: confirmação Kiwify ainda não validada.")
    product = await _delivery_product(slug)
    if not product:
        raise HTTPException(status_code=404, detail="Página de entrega não encontrada.")
    secret = str(settings.kiwify_webhook_token or "")
    if not secret:
        raise HTTPException(status_code=503, detail="Entrega protegida temporariamente indisponível.")

    raw = await request.body()
    if len(raw) > 4096:
        return _page(str(product.get("title") or "Seu e-book"), "Não foi possível validar os dados. Confira e tente novamente.")
    fields = parse_qs(raw.decode("utf-8", errors="ignore"), keep_blank_values=True)
    email = str((fields.get("email") or [""])[0]).strip().lower()
    if len(email) > 320 or not _EMAIL_RE.fullmatch(email):
        return _page(str(product.get("title") or "Seu e-book"), "Não encontramos uma compra aprovada para esse e-mail. Confira o e-mail usado no checkout e tente novamente.")
    fingerprint = _email_hash(email, secret)
    if not _allow_attempt(request, fingerprint):
        return _page(str(product.get("title") or "Seu e-book"), "Muitas tentativas. Aguarde alguns minutos e tente novamente.")

    purchases = await db.select(
        "hermes_ebook_access",
        params={
            "select": "id",
            "provider": "eq.kiwify",
            "external_product_id": f"eq.{product['external_product_id']}",
            "customer_email_hash": f"eq.{fingerprint}",
            "status": "eq.active",
            "limit": "1",
        },
    )
    if not purchases:
        return _page(str(product.get("title") or "Seu e-book"), "Não encontramos uma compra aprovada para esse e-mail. Confira o e-mail usado no checkout e tente novamente.")

    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    expires_at = (now + timedelta(seconds=_TOKEN_TTL_SECONDS)).isoformat()
    await db.insert("hermes_ebook_download_tokens", {
        "purchase_id": purchases[0]["id"],
        "token_hash": _token_hash(token),
        "expires_at": expires_at,
        "created_at": now.isoformat(),
    })
    return RedirectResponse(url=f"/entrega/{slug}/download?token={token}", status_code=303, headers={"Cache-Control": "no-store"})


@router.get("/entrega/{slug}/download")
async def download_ebook(slug: str, token: str):
    if not _kiwify_webhook_ready:
        raise HTTPException(status_code=503, detail="Entrega temporariamente indisponível: confirmação Kiwify ainda não validada.")
    product = await _delivery_product(slug)
    if not product:
        raise HTTPException(status_code=404, detail="Página de entrega não encontrada.")
    if not token or len(token) > 200:
        raise HTTPException(status_code=404, detail="Link de download inválido ou expirado.")

    now = datetime.now(timezone.utc).isoformat()
    token_rows = await db.select(
        "hermes_ebook_download_tokens",
        params={
            "select": "*",
            "token_hash": f"eq.{_token_hash(token)}",
            "used_at": "is.null",
            "expires_at": f"gt.{now}",
            "limit": "1",
        },
    )
    if not token_rows:
        raise HTTPException(status_code=410, detail="Link de download inválido ou expirado. Solicite um novo acesso.")
    token_row = token_rows[0]

    purchases = await db.select(
        "hermes_ebook_access",
        params={
            "select": "id,status,external_product_id",
            "id": f"eq.{token_row['purchase_id']}",
            "status": "eq.active",
            "external_product_id": f"eq.{product['external_product_id']}",
            "limit": "1",
        },
    )
    if not purchases:
        raise HTTPException(status_code=403, detail="A compra não está ativa para este produto.")

    try:
        await db.update(
            "hermes_ebook_download_tokens",
            {"used_at": now},
            where={"id": f"eq.{token_row['id']}", "used_at": "is.null", "expires_at": f"gt.{now}"},
        )
    except SupabaseError as exc:
        raise HTTPException(status_code=410, detail="Este link já foi utilizado ou expirou. Solicite um novo acesso.") from exc

    try:
        storage = SupabaseStorage(settings, bucket=str(product["storage_bucket"]))
        signed_url = await storage.create_signed_url(str(product["storage_path"]), expires_in=120)
    except (StorageError, KeyError) as exc:
        raise HTTPException(status_code=503, detail="Arquivo protegido temporariamente indisponível.") from exc
    return RedirectResponse(url=signed_url, status_code=303, headers={"Cache-Control": "no-store"})


__all__ = ["router", "sync_kiwify_ebook_access"]
