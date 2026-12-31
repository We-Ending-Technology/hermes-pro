from __future__ import annotations

import base64
import hmac
import hashlib
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from .core.config import get_settings
from .db.supabase import SupabaseREST

logger = logging.getLogger("hermes.kaggle")
router = APIRouter(prefix="/api/v1/kaggle", tags=["kaggle-worker"])
_db: SupabaseREST | None = None
MAX_VIDEO_BYTES = 120 * 1024 * 1024
MAX_THUMBNAIL_BYTES = 8 * 1024 * 1024


def configure_kaggle_api(db: SupabaseREST) -> None:
    global _db
    _db = db


def _database() -> SupabaseREST:
    if _db is None:
        raise HTTPException(status_code=503, detail="Kaggle bridge not initialized.")
    return _db


def _authorize(token: str | None) -> None:
    settings = get_settings()
    root_secret = settings.kaggle_worker_token or settings.hermes_api_proxy_secret or ""
    expected = hmac.new(
        root_secret.encode("utf-8"),
        b"hermes-kaggle-video-worker-v1",
        hashlib.sha256,
    ).hexdigest() if root_secret else ""
    if not expected or not token or not hmac.compare_digest(token, expected):
        raise HTTPException(status_code=401, detail="Kaggle worker authentication failed.")


class KaggleResult(BaseModel):
    mp4_base64: str = Field(min_length=100)
    thumbnail_base64: str = Field(min_length=100)
    duration_seconds: float = Field(gt=0, le=600)
    captions_srt: str = Field(default="", max_length=100000)


@router.get("/next")
async def next_video(x_hermes_kaggle_token: str | None = Header(default=None)) -> dict[str, Any]:
    _authorize(x_hermes_kaggle_token)
    db = _database()
    now = datetime.now(timezone.utc)
    stale = (now - timedelta(minutes=20)).isoformat()
    await db.update(
        "hermes_video_assets",
        {"status": "awaiting_gpu", "error_message": "Executor Kaggle reconectado; aguardando retirada do trabalho.", "updated_at": now.isoformat()},
        where={"status": "eq.gpu_claimed", "updated_at": f"lt.{stale}"},
    )
    rows = await db.select(
        "hermes_video_assets",
        params={"select": "id,job_id,topic,aspect_ratio,target_duration_seconds,script,status,updated_at", "status": "eq.awaiting_gpu", "order": "created_at.asc", "limit": "1"},
    )
    if not rows:
        return {"status": "idle", "job": None}
    row = rows[0]
    claimed = await db.update(
        "hermes_video_assets",
        {"status": "gpu_claimed", "error_message": None, "updated_at": now.isoformat()},
        where={"id": f"eq.{row['id']}", "status": "eq.awaiting_gpu"},
    )
    if not claimed or claimed.get("status") != "gpu_claimed":
        return {"status": "idle", "job": None}
    return {
        "status": "claimed",
        "job": {
            "video_id": row["id"],
            "job_id": row.get("job_id"),
            "topic": row.get("topic") or "",
            "aspect_ratio": row.get("aspect_ratio") or "16:9",
            "target_duration_seconds": int(row.get("target_duration_seconds") or 60),
            "script": row.get("script") or {},
        },
    }


@router.post("/{video_id}/complete")
async def complete_video(
    video_id: str,
    result: KaggleResult,
    x_hermes_kaggle_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _authorize(x_hermes_kaggle_token)
    db = _database()
    try:
        video = base64.b64decode(result.mp4_base64, validate=True)
        thumbnail = base64.b64decode(result.thumbnail_base64, validate=True)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail="Invalid base64 media payload.") from exc
    if len(video) > MAX_VIDEO_BYTES or len(video) < 50000:
        raise HTTPException(status_code=413, detail="MP4 size outside accepted limits.")
    if len(thumbnail) > MAX_THUMBNAIL_BYTES or not thumbnail.startswith(b"\xff\xd8"):
        raise HTTPException(status_code=422, detail="Thumbnail must be a valid JPEG.")
    if b"ftyp" not in video[:32]:
        raise HTTPException(status_code=422, detail="Returned file is not a valid MP4 container.")
    rows = await db.select(
        "hermes_video_assets",
        params={"select": "id,job_id,script,audit_report,status", "id": f"eq.{video_id}", "limit": "1"},
    )
    if not rows:
        raise HTTPException(status_code=404, detail="Video job not found.")
    asset = rows[0]
    if asset.get("status") != "gpu_claimed":
        raise HTTPException(status_code=409, detail="Video job is not currently claimed by Kaggle.")
    now = datetime.now(timezone.utc).isoformat()
    report = dict(asset.get("audit_report") or {})
    report["render"] = {
        "passed": True,
        "provider": "kaggle",
        "video_bytes": len(video),
        "thumbnail_bytes": len(thumbnail),
        "duration_seconds": result.duration_seconds,
        "container_check": "passed",
        "thumbnail_check": "passed",
        "captions_generated": bool(result.captions_srt),
    }
    report["publication_gate"] = {
        "approved": False,
        "human_approved": False,
        "reason": "awaiting_human_quality_review",
        "automatic_publication_blocked": True,
    }
    updated = await db.update(
        "hermes_video_assets",
        {
            "video_path": "dbdata://video/mp4;base64," + base64.b64encode(video).decode("ascii"),
            "thumbnail_path": "dbdata://image/jpeg;base64," + base64.b64encode(thumbnail).decode("ascii"),
            "video_bytes": len(video),
            "duration_seconds": result.duration_seconds,
            "captions_srt": result.captions_srt,
            "audit_report": report,
            "status": "ready_for_review",
            "privacy_status": "private",
            "error_message": None,
            "updated_at": now,
        },
        where={"id": f"eq.{video_id}", "status": "eq.gpu_claimed"},
    )
    if not updated or updated.get("status") != "ready_for_review":
        raise HTTPException(status_code=409, detail="Could not finalize the claimed video.")
    if asset.get("job_id"):
        await db.update(
            "hermes_jobs",
            {"status": "completed", "error_message": None, "updated_at": now},
            where={"id": f"eq.{asset['job_id']}"},
        )
    logger.info("Kaggle video received video=%s bytes=%s duration=%s", video_id, len(video), result.duration_seconds)
    return {"status": "ready_for_review", "video_id": video_id, "video_bytes": len(video)}
