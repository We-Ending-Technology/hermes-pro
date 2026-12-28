from __future__ import annotations

import base64
import hashlib
import html
import hmac
import logging
import secrets
import time
from typing import Any
from urllib.parse import urlencode

import httpx
from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from .core.config import get_settings
from .db.supabase import SupabaseREST

logger = logging.getLogger("hermes.youtube")
router = APIRouter(prefix="/api/youtube", tags=["youtube"])
settings = get_settings()
db = SupabaseREST(settings)

GOOGLE_AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
YOUTUBE_CHANNELS_URL = "https://www.googleapis.com/youtube/v3/channels"
STATE_COOKIE = "hermes_youtube_oauth_state"
STATE_TTL_SECONDS = 600
YOUTUBE_SCOPES = (
    "openid",
    "email",
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
)


def _require_oauth_config() -> tuple[str, str, str]:
    client_id = (settings.youtube_client_id or "").strip()
    client_secret = (settings.youtube_client_secret or "").strip()
    redirect_uri = (settings.youtube_redirect_uri or "").strip()
    if not client_id or not client_secret or not redirect_uri:
        raise HTTPException(status_code=503, detail="YouTube OAuth ainda não foi configurado no servidor.")
    if not redirect_uri.startswith("https://"):
        raise HTTPException(status_code=503, detail="YOUTUBE_REDIRECT_URI deve usar HTTPS.")
    return client_id, client_secret, redirect_uri


def _derive_fernet(client_secret: str) -> Fernet:
    # Derive a dedicated encryption key with domain separation.
    key_material = hmac.new(
        client_secret.encode("utf-8"),
        b"hermes-pro/youtube/refresh-token-encryption/v1",
        hashlib.sha256,
    ).digest()
    return Fernet(base64.urlsafe_b64encode(key_material))


def _state_signature(client_secret: str, message: str) -> str:
    key = hmac.new(
        client_secret.encode("utf-8"),
        b"hermes-pro/youtube/oauth-state/v1",
        hashlib.sha256,
    ).digest()
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).hexdigest()


def _create_state(client_secret: str, now: int | None = None) -> str:
    issued_at = int(time.time() if now is None else now)
    nonce = secrets.token_urlsafe(32)
    message = f"{nonce}.{issued_at}"
    return f"{message}.{_state_signature(client_secret, message)}"


def _validate_state(
    client_secret: str,
    returned_state: str | None,
    cookie_state: str | None,
    now: int | None = None,
) -> bool:
    if not returned_state or not cookie_state or not hmac.compare_digest(returned_state, cookie_state):
        return False
    try:
        nonce, issued_at_raw, supplied_signature = returned_state.rsplit(".", 2)
        issued_at = int(issued_at_raw)
    except (ValueError, TypeError):
        return False
    current = int(time.time() if now is None else now)
    if issued_at > current + 30 or current - issued_at > STATE_TTL_SECONDS:
        return False
    message = f"{nonce}.{issued_at}"
    expected = _state_signature(client_secret, message)
    return hmac.compare_digest(supplied_signature, expected)


def _page(title: str, message: str, status_code: int = 200) -> HTMLResponse:
    safe_title = html.escape(title)
    safe_message = html.escape(message)
    body = f"""<!doctype html>
<html lang="pt-BR">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{safe_title} · Hermes WET</title>
<style>
body{{margin:0;background:#090d18;color:#eef4ff;font:16px system-ui,sans-serif;display:grid;min-height:100vh;place-items:center}}
main{{max-width:560px;margin:24px;padding:32px;border:1px solid #34435f;border-radius:18px;background:#111a2b}}
h1{{font-size:24px;margin:0 0 14px}}p{{line-height:1.6;color:#c7d2e5}}
</style></head>
<body><main><h1>{safe_title}</h1><p>{safe_message}</p><p>Você pode fechar esta aba e voltar ao Hermes.</p></main></body></html>"""
    return HTMLResponse(content=body, status_code=status_code)


def _finish_oauth_page(title: str, message: str, status_code: int = 200) -> HTMLResponse:
    response = _page(title, message, status_code)
    response.delete_cookie(STATE_COOKIE, path="/api/youtube/oauth")
    return response


async def _google_channel(access_token: str) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=25) as client:
        response = await client.get(
            YOUTUBE_CHANNELS_URL,
            params={"part": "id,snippet", "mine": "true"},
            headers={"Authorization": f"Bearer {access_token}"},
        )
    if response.is_error:
        logger.warning("YouTube channel lookup failed status=%s", response.status_code)
        raise HTTPException(
            status_code=502,
            detail="O Google autorizou a conta, mas a API do YouTube não localizou o canal. Confira se YouTube Data API v3 está ativada.",
        )
    items = response.json().get("items") or []
    if not items:
        raise HTTPException(status_code=404, detail="A conta Google autorizada não possui um canal do YouTube disponível.")
    return items[0]


@router.get("/oauth/start")
async def youtube_oauth_start() -> RedirectResponse:
    client_id, client_secret, redirect_uri = _require_oauth_config()
    state = _create_state(client_secret)
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(YOUTUBE_SCOPES),
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "login_hint": settings.youtube_expected_email,
        "state": state,
    }
    response = RedirectResponse(f"{GOOGLE_AUTHORIZE_URL}?{urlencode(params)}", status_code=302)
    response.set_cookie(
        key=STATE_COOKIE,
        value=state,
        max_age=STATE_TTL_SECONDS,
        httponly=True,
        secure=True,
        samesite="lax",
        path="/api/youtube/oauth",
    )
    return response


@router.get("/oauth/callback")
async def youtube_oauth_callback(request: Request) -> HTMLResponse:
    cookie_state = request.cookies.get(STATE_COOKIE)
    try:
        client_id, client_secret, redirect_uri = _require_oauth_config()
    except HTTPException as exc:
        return _finish_oauth_page("Configuração pendente", str(exc.detail), exc.status_code)

    provider_error = request.query_params.get("error")
    if provider_error:
        return _finish_oauth_page("Autorização cancelada", "A autorização do Google foi recusada ou cancelada.", 400)

    code = request.query_params.get("code")
    returned_state = request.query_params.get("state")
    if not code or not _validate_state(client_secret, returned_state, cookie_state):
        return _finish_oauth_page("Conexão não concluída", "A validação de segurança expirou ou não corresponde à solicitação. Inicie a conexão novamente.", 400)

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            token_response = await client.post(
                GOOGLE_TOKEN_URL,
                data={
                    "code": code,
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "redirect_uri": redirect_uri,
                    "grant_type": "authorization_code",
                },
                headers={"Accept": "application/json"},
            )
            if token_response.is_error:
                logger.warning("Google OAuth token exchange failed status=%s", token_response.status_code)
                return _finish_oauth_page("Falha na autorização", "O Google não aceitou o retorno OAuth. Confira o Client ID, Client Secret e URI de redirecionamento.", 502)
            token_data = token_response.json()
            access_token = str(token_data.get("access_token") or "")
            if not access_token:
                return _finish_oauth_page("Falha na autorização", "O Google não retornou um token de acesso.", 502)

            identity_response = await client.get(
                GOOGLE_USERINFO_URL,
                headers={"Authorization": f"Bearer {access_token}"},
            )
            if identity_response.is_error:
                return _finish_oauth_page("Falha na identificação", "Não foi possível confirmar a conta Google autorizada.", 502)
            identity = identity_response.json()

        google_email = str(identity.get("email") or "").strip().lower()
        expected_email = str(settings.youtube_expected_email or "").strip().lower()
        if not identity.get("email_verified") or not google_email or google_email != expected_email:
            return _finish_oauth_page(
                "Conta Google diferente",
                f"Entre com a conta {expected_email} e autorize novamente. Nenhum token foi armazenado.",
                403,
            )

        channel = await _google_channel(access_token)
        channel_id = str(channel.get("id") or "")
        channel_title = str((channel.get("snippet") or {}).get("title") or "")
        if not channel_id:
            return _finish_oauth_page("Canal não localizado", "A API do YouTube não retornou um identificador de canal.", 502)

        existing = await db.select(
            "hermes_youtube_connections",
            params={
                "select": "google_email,refresh_token_encrypted",
                "google_email": f"eq.{google_email}",
                "limit": "1",
            },
        )
        refresh_token = str(token_data.get("refresh_token") or "")
        if not refresh_token and existing:
            encrypted_refresh_token = str(existing[0].get("refresh_token_encrypted") or "")
        elif refresh_token:
            encrypted_refresh_token = _derive_fernet(client_secret).encrypt(
                refresh_token.encode("utf-8")
            ).decode("ascii")
        else:
            return _finish_oauth_page(
                "Permissão incompleta",
                "O Google não retornou a autorização offline necessária. Revise o consentimento e tente novamente.",
                409,
            )

        scopes = str(token_data.get("scope") or "").split()
        await db.upsert(
            "hermes_youtube_connections",
            {
                "google_email": google_email,
                "channel_id": channel_id,
                "channel_title": channel_title,
                "refresh_token_encrypted": encrypted_refresh_token,
                "granted_scopes": scopes or list(YOUTUBE_SCOPES),
                "status": "connected",
                "connected_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(),
                "updated_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(),
            },
            conflict="google_email",
        )
        return _finish_oauth_page(
            "YouTube conectado ao Hermes",
            f"Conta confirmada: {google_email}. Canal conectado: {channel_title}. A conexão foi registrada; o Hermes manterá os vídeos privados até sua aprovação.",
            200,
        )
    except HTTPException as exc:
        return _finish_oauth_page("Não foi possível conectar", str(exc.detail), exc.status_code)
    except (httpx.HTTPError, ValueError, InvalidToken):
        logger.exception("YouTube OAuth callback failed")
        return _finish_oauth_page("Erro de conexão", "Ocorreu uma falha durante a autorização. Consulte o registro técnico do Hermes, sem compartilhar tokens.", 502)
    except Exception:
        logger.exception("YouTube OAuth persistence failed")
        return _finish_oauth_page("Banco de dados indisponível", "A autorização chegou ao Hermes, mas não foi possível guardar a conexão no banco. Nenhum vídeo foi enviado.", 503)


@router.get("/connection/status")
async def youtube_connection_status() -> dict[str, Any]:
    try:
        rows = await db.select(
            "hermes_youtube_connections",
            params={
                "select": "google_email,channel_id,channel_title,granted_scopes,status,connected_at,updated_at",
                "status": "eq.connected",
                "limit": "1",
            },
        )
    except Exception:
        logger.exception("YouTube connection status could not be read")
        raise HTTPException(status_code=503, detail="Banco de dados indisponível para consultar a conexão YouTube.")
    if not rows:
        return {"connected": False}
    row = rows[0]
    return {
        "connected": True,
        "google_email": row.get("google_email"),
        "channel_id": row.get("channel_id"),
        "channel_title": row.get("channel_title"),
        "granted_scopes": row.get("granted_scopes") or [],
        "connected_at": row.get("connected_at"),
        "updated_at": row.get("updated_at"),
    }


async def get_youtube_access_token() -> str:
    """Refresh a short-lived Google access token using the encrypted server-side refresh token."""
    client_id, client_secret, _ = _require_oauth_config()
    rows = await db.select(
        "hermes_youtube_connections",
        params={
            "select": "refresh_token_encrypted,status",
            "status": "eq.connected",
            "limit": "1",
        },
    )
    if not rows:
        raise HTTPException(status_code=409, detail="Nenhuma conta YouTube está conectada.")
    try:
        refresh_token = _derive_fernet(client_secret).decrypt(
            str(rows[0]["refresh_token_encrypted"]).encode("ascii")
        ).decode("utf-8")
    except (KeyError, ValueError, InvalidToken):
        logger.exception("Stored YouTube refresh token could not be decrypted")
        raise HTTPException(status_code=500, detail="A credencial YouTube armazenada não pôde ser lida.")
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(
            GOOGLE_TOKEN_URL,
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
        )
    if response.is_error:
        logger.warning("Google access token refresh failed status=%s", response.status_code)
        raise HTTPException(status_code=502, detail="O Google recusou a renovação da autorização YouTube.")
    token = str(response.json().get("access_token") or "")
    if not token:
        raise HTTPException(status_code=502, detail="O Google não retornou um token de acesso renovado.")
    return token
