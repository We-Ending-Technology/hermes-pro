from __future__ import annotations

import base64
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from fastapi.responses import RedirectResponse, Response
from pydantic import BaseModel, Field

from .core.config import get_settings
from .db.supabase import SupabaseREST
from .queue import JobQueue
from .services.storage import SupabaseStorage
from .services.youtube_upload import get_video_processing_status, set_video_privacy

logger = logging.getLogger("hermes.videos")
router = APIRouter(prefix="/api/v1/videos", tags=["videos"])
_db: SupabaseREST | None = None
_queue: JobQueue | None = None


def configure_video_api(db: SupabaseREST, queue: JobQueue) -> None:
    global _db, _queue
    _db = db
    _queue = queue


def _public_video(row: dict[str, Any]) -> dict[str, Any]:
    safe = dict(row)
    safe["has_captions"] = bool(safe.get("captions_srt"))
    has_video = int(safe.get("video_bytes") or 0) > 0
    safe["preview_url"] = "/api/hermes?path=" + quote("api/v1/videos/" + str(safe["id"]) + "/file", safe="") if has_video else None
    for key in (
        "video_path", "thumbnail_path", "youtube_upload_session_url",
        "script", "audit_report", "captions_srt",
    ):
        safe.pop(key, None)
    youtube_id = safe.get("youtube_video_id")
    safe["youtube_url"] = f"https://www.youtube.com/watch?v={youtube_id}" if youtube_id else None
    return safe


def _runtime() -> tuple[SupabaseREST, JobQueue]:
    if _db is None or _queue is None:
        raise HTTPException(status_code=503, detail="A fábrica audiovisual ainda não foi inicializada.")
    return _db, _queue


async def _refresh_processing(db: SupabaseREST, row: dict[str, Any]) -> dict[str, Any]:
    if row.get("status") != "processing" or not row.get("youtube_video_id"):
        return row
    try:
        updated = row.get("updated_at")
        last_update = datetime.fromisoformat(str(updated).replace("Z", "+00:00")) if updated else datetime.min.replace(tzinfo=timezone.utc)
        if last_update.tzinfo is None:
            last_update = last_update.replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) - last_update < timedelta(seconds=60):
            return row
        processing = await get_video_processing_status(str(row["youtube_video_id"]))
        status = str(processing.get("processing_status") or "unknown")
        values: dict[str, Any] = {
            "youtube_processing_status": status,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        if status == "succeeded":
            values.update({"status": "uploaded_private", "privacy_status": "private", "error_message": None})
        elif status in {"failed", "terminated"}:
            values.update({"status": "failed", "error_message": str(processing.get("failure_reason") or status)})
        return await db.update("hermes_video_assets", values, where={"id": f"eq.{row['id']}"})
    except Exception:
        logger.exception("could not refresh YouTube processing status video=%s", row.get("id"))
        return row


async def _get_video(video_id: str) -> dict[str, Any]:
    db, _ = _runtime()
    rows = await db.select(
        "hermes_video_assets",
        params={"select": "*", "id": f"eq.{video_id}", "limit": "1"},
    )
    if not rows:
        raise HTTPException(status_code=404, detail="Vídeo não encontrado.")
    row = await _refresh_processing(db, rows[0])
    youtube_id = row.get("youtube_video_id")
    row["youtube_url"] = f"https://www.youtube.com/watch?v={youtube_id}" if youtube_id else None
    row["preview_url"] = f"/api/v1/videos/{video_id}/file" if row.get("video_path") else None
    return row


def _new_job_values(*, job_idempotency_key: str, payload: dict[str, Any], now: str) -> dict[str, Any]:
    return {
        "job_type": "video_generation",
        "status": "pending",
        "attempts": 0,
        "max_attempts": 3,
        "payload": payload,
        "idempotency_key": job_idempotency_key,
        "created_at": now,
        "updated_at": now,
    }


class CreateVideoRequest(BaseModel):
    topic: str = Field(min_length=5, max_length=160)
    aspect_ratio: str = Field(default="16:9", pattern=r"^(16:9|9:16)$")
    target_duration_seconds: int = Field(default=90, ge=30, le=180)
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=120)


@router.get("")
async def list_videos() -> dict[str, Any]:
    db, _ = _runtime()
    rows = await db.select(
        "hermes_video_assets",
        params={
            "select": "id,job_id,topic,aspect_ratio,target_duration_seconds,title,description,tags,thumbnail_uploaded,duration_seconds,video_bytes,status,youtube_video_id,youtube_processing_status,privacy_status,approval_status,approved_at,error_message,created_at,updated_at,captions_srt",
            "order": "created_at.desc",
            "limit": "30",
        },
    )
    refreshed = 0
    for index, row in enumerate(rows):
        if row.get("status") == "processing" and refreshed < 3:
            row = await _refresh_processing(db, row)
            rows[index] = row
            refreshed += 1
    return {"items": [_public_video(row) for row in rows]}


@router.post("", status_code=202)
async def create_video(request: CreateVideoRequest) -> dict[str, Any]:
    db, queue = _runtime()
    topic = request.topic.strip()
    if len(topic) < 5:
        raise HTTPException(status_code=422, detail="Informe um tema com pelo menos cinco caracteres.")
    idempotency_key = request.idempotency_key or str(uuid4())
    asset_key = f"video:{idempotency_key}"
    existing = await db.select(
        "hermes_video_assets",
        params={"select": "*", "idempotency_key": f"eq.{asset_key}", "limit": "1"},
    )
    if existing:
        row = existing[0]
        return {"status": row.get("status"), "video": _public_video(row), "reused": True}

    now = datetime.now(timezone.utc).isoformat()
    video_id = str(uuid4())
    job = await db.insert(
        "hermes_jobs",
        _new_job_values(
            job_idempotency_key=asset_key,
            payload={
                "video_id": video_id,
                "topic": topic,
                "aspect_ratio": request.aspect_ratio,
                "target_duration_seconds": request.target_duration_seconds,
                "action": "generate_and_upload_private",
                "content_mode": "kids",
            },
            now=now,
        ),
    )
    try:
        asset = await db.insert(
            "hermes_video_assets",
            {
                "id": video_id,
                "job_id": job["id"],
                "topic": topic,
                "idempotency_key": asset_key,
                "aspect_ratio": request.aspect_ratio,
                "target_duration_seconds": request.target_duration_seconds,
                "status": "queued",
                "privacy_status": "private",
                "approval_status": "pending",
                "script": {},
                "audit_report": {},
                "created_at": now,
                "updated_at": now,
            },
        )
    except Exception:
        await db.update(
            "hermes_jobs",
            {"status": "failed", "error_message": "Não foi possível criar o registro do vídeo.", "updated_at": now},
            where={"id": f"eq.{job['id']}"},
        )
        raise
    try:
        await queue.enqueue_video(str(job["id"]))
    except Exception:
        # The durable job row remains pending and the worker's recovery scan will enqueue it.
        logger.exception("video job persisted but immediate queue notification failed job=%s", job["id"])
    return {"status": "queued", "video": _public_video(asset), "job_id": job["id"], "reused": False}


@router.get("/{video_id}")
async def get_video(video_id: str) -> dict[str, Any]:
    return _public_video(await _get_video(video_id))


@router.get("/{video_id}/file")
async def download_video_file(video_id: str) -> Response:
    row = await _get_video(video_id)
    object_path = str(row.get("video_path") or "")
    if not object_path:
        raise HTTPException(status_code=404, detail="O arquivo MP4 ainda não foi armazenado.")
    if object_path.startswith("dbdata://"):
        try:
            payload = base64.b64decode(object_path.split(",", 1)[1], validate=True)
        except (IndexError, ValueError) as exc:
            logger.exception("invalid PostgreSQL MP4 payload video=%s", video_id)
            raise HTTPException(status_code=500, detail="O MP4 persistente está inválido.") from exc
        return Response(
            content=payload,
            media_type="video/mp4",
            headers={
                "Content-Length": str(len(payload)),
                "Content-Disposition": f'inline; filename="{video_id}.mp4"',
                "Cache-Control": "private, max-age=300",
                "Accept-Ranges": "none",
            },
        )
    if object_path.startswith("db://"):
        db, _ = _runtime()
        blobs = await db.select(
            "hermes_video_blobs",
            params={"select": "mp4", "video_id": f"eq.{video_id}", "limit": "1"},
        )
        if not blobs:
            raise HTTPException(status_code=404, detail="O MP4 persistente não foi encontrado no banco.")
        payload = bytes(blobs[0]["mp4"])
        return Response(
            content=payload,
            media_type="video/mp4",
            headers={
                "Content-Length": str(len(payload)),
                "Content-Disposition": f'inline; filename="{video_id}.mp4"',
                "Cache-Control": "private, max-age=300",
                "Accept-Ranges": "none",
            },
        )
    storage = SupabaseStorage(get_settings(), bucket="hermes-videos")
    try:
        signed_url = await storage.create_signed_url(object_path, expires_in=3600)
    except Exception as exc:
        logger.exception("private MP4 link unavailable video=%s", video_id)
        raise HTTPException(status_code=503, detail="O MP4 está salvo, mas o link temporário não pôde ser criado.") from exc
    return RedirectResponse(url=signed_url, status_code=307)


@router.post("/auto-upload-ready", status_code=202)
async def auto_upload_ready_videos() -> dict[str, Any]:
    db, _ = _runtime()
    connections = await db.select(
        "hermes_youtube_connections",
        params={"select": "google_email", "status": "eq.connected", "limit": "1"},
    )
    if not connections:
        return {"status": "waiting_for_youtube_connection", "enqueued": 0}
    ready = await db.select(
        "hermes_video_assets",
        params={
            "select": "id,status,youtube_video_id,script",
            "status": "eq.ready_for_review",
            "order": "created_at.asc",
            "limit": "20",
        },
    )
    enqueued = 0
    for row in ready:
        if row.get("youtube_video_id") or not row.get("script"):
            continue
        result = await upload_video_private(str(row["id"]))
        if result.get("status") == "queued":
            enqueued += 1
    return {"status": "queued" if enqueued else "idle", "enqueued": enqueued}


@router.post("/{video_id}/upload", status_code=202)
async def upload_video_private(video_id: str) -> dict[str, Any]:
    db, queue = _runtime()
    row = await _get_video(video_id)
    if row.get("youtube_video_id"):
        return {"status": row.get("status"), "youtube_url": row.get("youtube_url"), "already_uploaded": True}
    if not row.get("script"):
        raise HTTPException(status_code=409, detail="O roteiro ainda não foi produzido.")
    now = datetime.now(timezone.utc).isoformat()
    job_key = f"video-upload:{video_id}"
    existing = await db.select(
        "hermes_jobs",
        params={"select": "*", "idempotency_key": f"eq.{job_key}", "limit": "1"},
    )
    if existing and existing[0].get("status") in {"pending", "running", "retrying"}:
        return {"status": existing[0]["status"], "job_id": existing[0]["id"]}
    upload_payload = {
        "video_id": video_id,
        "action": "upload_private",
        "aspect_ratio": row.get("aspect_ratio") or "16:9",
    }
    if existing:
        job = await db.update(
            "hermes_jobs",
            {
                "status": "pending",
                "attempts": 0,
                "error_message": None,
                "payload": upload_payload,
                "updated_at": now,
            },
            where={"id": f"eq.{existing[0]['id']}"},
        )
    else:
        job = await db.insert(
            "hermes_jobs",
            _new_job_values(
                job_idempotency_key=job_key,
                payload=upload_payload,
                now=now,
            ),
        )
    await db.update(
        "hermes_video_assets",
        {"status": "queued", "error_message": None, "updated_at": now},
        where={"id": f"eq.{video_id}"},
    )
    try:
        await queue.enqueue_video(str(job["id"]))
    except Exception:
        logger.exception("private upload job persisted; recovery will enqueue it job=%s", job["id"])
    return {"status": "queued", "job_id": job["id"]}


@router.get("/{video_id}/captions")
async def download_video_captions(video_id: str) -> Response:
    row = await _get_video(video_id)
    captions = str(row.get("captions_srt") or "")
    if not captions.strip():
        raise HTTPException(status_code=404, detail="As legendas ainda não foram geradas.")
    return Response(
        content=captions,
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="hermes-{video_id}.srt"'},
    )


@router.post("/{video_id}/publish")
async def publish_video(video_id: str) -> dict[str, Any]:
    db, _ = _runtime()
    row = await _get_video(video_id)
    youtube_id = str(row.get("youtube_video_id") or "")
    if not youtube_id or row.get("status") != "uploaded_private":
        raise HTTPException(status_code=409, detail="Somente vídeos enviados e processados como privados podem ser publicados.")
    if row.get("privacy_status") != "private":
        raise HTTPException(status_code=409, detail="O vídeo não está em estado privado para aprovação.")
    try:
        processing = await get_video_processing_status(youtube_id)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Não foi possível validar o processamento do YouTube: {str(exc)[:200]}")
    if processing.get("processing_status") != "succeeded":
        raise HTTPException(status_code=409, detail="O YouTube ainda não concluiu o processamento do vídeo.")
    try:
        result = await set_video_privacy(youtube_id, "public")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"O YouTube não confirmou a publicação: {str(exc)[:200]}")
    now = datetime.now(timezone.utc).isoformat()
    updated = await db.update(
        "hermes_video_assets",
        {
            "status": "published",
            "privacy_status": "public",
            "approval_status": "approved",
            "approved_at": now,
            "updated_at": now,
            "error_message": None,
        },
        where={"id": f"eq.{video_id}"},
    )
    return {"status": "published", "video": _public_video(updated), "youtube_url": result["youtube_url"]}
