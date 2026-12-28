from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx
from fastapi import HTTPException


YOUTUBE_UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
YOUTUBE_VIDEOS_URL = "https://www.googleapis.com/youtube/v3/videos"
YOUTUBE_THUMBNAILS_URL = "https://www.googleapis.com/upload/youtube/v3/thumbnails/set"
CHUNK_BYTES = 8 * 1024 * 1024
MAX_UPLOAD_BYTES = 128 * 1024 * 1024
logger = logging.getLogger("hermes.youtube.upload")


async def _access_token() -> str:
    from ..api_youtube import get_youtube_access_token
    return await get_youtube_access_token()


async def upload_video_private(
    video_path: str,
    *,
    title: str,
    description: str,
    tags: list[str],
    thumbnail_path: str | None = None,
    upload_session_url: str | None = None,
    on_session_created: Callable[[str], Awaitable[None]] | None = None,
) -> dict[str, Any]:
    path = Path(video_path)
    if not path.is_file():
        raise FileNotFoundError("O arquivo MP4 não existe no worker.")
    size = path.stat().st_size
    if size <= 0 or size > MAX_UPLOAD_BYTES:
        raise ValueError("O arquivo MP4 excede o limite de upload configurado.")
    access_token = await _access_token()
    metadata = {
        "snippet": {
            "title": title[:100],
            "description": description[:5000],
            "tags": [str(tag)[:30] for tag in tags[:15]],
            "categoryId": "27",
            "defaultLanguage": "pt-BR",
            "defaultAudioLanguage": "pt-BR",
        },
        "status": {
            "privacyStatus": "private",
            "selfDeclaredMadeForKids": False,
        },
    }
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json; charset=UTF-8",
        "X-Upload-Content-Type": "video/mp4",
        "X-Upload-Content-Length": str(size),
    }
    async with httpx.AsyncClient(timeout=httpx.Timeout(180.0, connect=20.0), follow_redirects=True) as client:
        init = await client.post(
            YOUTUBE_UPLOAD_URL,
            params={"uploadType": "resumable", "part": "snippet,status", "notifySubscribers": "false"},
            headers=headers,
            json=metadata,
        )
        if init.is_error:
            raise RuntimeError(f"YouTube recusou iniciar o upload privado: HTTP {init.status_code} {init.text[:400]}")
        upload_url = upload_session_url
        video_data: dict[str, Any] | None = None
        start = 0
        if upload_url:
            probe = await client.put(
                upload_url,
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Length": "0",
                    "Content-Range": f"bytes */{size}",
                },
                content=b"",
            )
            if probe.status_code in {200, 201}:
                video_data = probe.json()
            elif probe.status_code == 308:
                received_range = probe.headers.get("Range") or ""
                if "-" in received_range:
                    try:
                        start = int(received_range.rsplit("-", 1)[1]) + 1
                    except ValueError:
                        start = 0
            elif probe.status_code in {404, 410}:
                upload_url = None
            else:
                raise RuntimeError(
                    f"Falha ao retomar upload do YouTube: HTTP {probe.status_code} {probe.text[:400]}"
                )

        if not upload_url:
            init = await client.post(
                YOUTUBE_UPLOAD_URL,
                params={"uploadType": "resumable", "part": "snippet,status", "notifySubscribers": "false"},
                headers=headers,
                json=metadata,
            )
            if init.is_error:
                raise RuntimeError(f"YouTube recusou iniciar o upload privado: HTTP {init.status_code} {init.text[:400]}")
            upload_url = init.headers.get("Location") or init.headers.get("location")
            if not upload_url:
                raise RuntimeError("YouTube não retornou a URL da sessão de upload.")
            if on_session_created:
                await on_session_created(upload_url)

        if video_data is None:
            with path.open("rb") as source:
                source.seek(start)
                while start < size:
                    chunk = source.read(min(CHUNK_BYTES, size - start))
                    if not chunk:
                        break
                    end = start + len(chunk) - 1
                    response = await client.put(
                        upload_url,
                        headers={
                            "Authorization": f"Bearer {access_token}",
                            "Content-Type": "video/mp4",
                            "Content-Length": str(len(chunk)),
                            "Content-Range": f"bytes {start}-{end}/{size}",
                        },
                        content=chunk,
                    )
                    if response.status_code in {200, 201}:
                        video_data = response.json()
                        start = size
                        break
                    if response.status_code == 308:
                        start = end + 1
                        continue
                    raise RuntimeError(
                        f"Falha no upload do YouTube: HTTP {response.status_code} {response.text[:400]}"
                    )
        if not video_data or not video_data.get("id"):
            raise RuntimeError("YouTube concluiu o upload sem retornar o identificador do vídeo.")
        video_id = str(video_data["id"])
        thumbnail_uploaded = False
        if thumbnail_path and Path(thumbnail_path).is_file():
            try:
                thumbnail = Path(thumbnail_path).read_bytes()
                thumb_response = await client.post(
                    YOUTUBE_THUMBNAILS_URL,
                    params={"videoId": video_id, "uploadType": "media"},
                    headers={"Authorization": f"Bearer {access_token}", "Content-Type": "image/jpeg"},
                    content=thumbnail,
                )
                thumbnail_uploaded = not thumb_response.is_error
                if thumb_response.is_error:
                    logger.warning("YouTube thumbnail upload failed video_id=%s status=%s", video_id, thumb_response.status_code)
            except Exception:
                logger.exception("YouTube thumbnail upload failed video_id=%s", video_id)
    return {
        "video_id": video_id,
        "privacy_status": "private",
        "youtube_url": f"https://www.youtube.com/watch?v={video_id}",
        "thumbnail_uploaded": thumbnail_uploaded,
    }


async def get_video_processing_status(video_id: str) -> dict[str, Any]:
    access_token = await _access_token()
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.get(
            YOUTUBE_VIDEOS_URL,
            params={"part": "processingDetails,status", "id": video_id},
            headers={"Authorization": f"Bearer {access_token}"},
        )
    if response.is_error:
        raise RuntimeError(f"Não foi possível consultar o processamento YouTube: HTTP {response.status_code}")
    items = response.json().get("items") or []
    if not items:
        raise RuntimeError("O vídeo não foi encontrado na conta YouTube conectada.")
    item = items[0]
    return {
        "processing_status": (item.get("processingDetails") or {}).get("processingStatus", "unknown"),
        "privacy_status": (item.get("status") or {}).get("privacyStatus", "private"),
        "failure_reason": (item.get("processingDetails") or {}).get("processingFailureReason"),
    }


async def set_video_privacy(video_id: str, privacy_status: str) -> dict[str, Any]:
    if privacy_status not in {"private", "unlisted", "public"}:
        raise ValueError("Estado de privacidade inválido.")
    access_token = await _access_token()
    headers = {"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"}
    async with httpx.AsyncClient(timeout=30) as client:
        current = await client.get(
            YOUTUBE_VIDEOS_URL,
            params={"part": "status", "id": video_id},
            headers=headers,
        )
        if current.is_error:
            raise RuntimeError(f"Não foi possível ler o estado do vídeo: HTTP {current.status_code}")
        items = current.json().get("items") or []
        if not items:
            raise RuntimeError("Vídeo não encontrado no canal conectado.")
        status = dict(items[0].get("status") or {})
        status["privacyStatus"] = privacy_status
        updated = await client.put(
            YOUTUBE_VIDEOS_URL,
            params={"part": "status"},
            headers=headers,
            json={"id": video_id, "status": status},
        )
        if updated.is_error:
            raise RuntimeError(f"YouTube recusou a mudança de privacidade: HTTP {updated.status_code} {updated.text[:300]}")
        return {
            "video_id": video_id,
            "privacy_status": privacy_status,
            "youtube_url": f"https://www.youtube.com/watch?v={video_id}",
        }
