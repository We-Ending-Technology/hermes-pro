from __future__ import annotations

import asyncio
import json
import os
import socket
import ipaddress
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx


class VideoProviderUnavailable(RuntimeError):
    """Raised when no verified zero-cost animation provider is configured."""


@dataclass(frozen=True)
class ProviderVideo:
    video_path: str
    thumbnail_path: str
    captions_srt: str
    duration_seconds: float
    video_bytes: int


def _private_comfy_url() -> str:
    if os.getenv("HERMES_VIDEO_PROVIDER", "").strip().lower() != "comfyui":
        raise VideoProviderUnavailable(
            "Fábrica pausada: nenhum provedor de animação gratuito está configurado. "
            "O renderizador antigo de slides foi bloqueado para vídeos infantis."
        )
    if os.getenv("HERMES_VIDEO_ZERO_COST", "").strip().lower() != "true":
        raise VideoProviderUnavailable(
            "Fábrica pausada: HERMES_VIDEO_ZERO_COST precisa estar explicitamente habilitado."
        )
    raw = os.getenv("HERMES_COMFYUI_URL", "").strip().rstrip("/")
    if not raw:
        raise VideoProviderUnavailable("Falta configurar o endpoint privado do ComfyUI.")
    parsed = urlparse(raw)
    if parsed.scheme != "http" or not parsed.hostname:
        raise VideoProviderUnavailable("O ComfyUI deve usar endpoint HTTP privado; endpoint público/HTTPS não é aceito nesta modalidade zero custo.")
    host = parsed.hostname.lower()
    try:
        address = ipaddress.ip_address(host)
        allowed = address.is_private or address.is_loopback or address.is_link_local
    except ValueError:
        try:
            resolved = socket.getaddrinfo(host, parsed.port or 80, type=socket.SOCK_STREAM)
            allowed = bool(resolved) and all(
                ipaddress.ip_address(item[4][0]).is_private
                or ipaddress.ip_address(item[4][0]).is_loopback
                or ipaddress.ip_address(item[4][0]).is_link_local
                for item in resolved
            )
        except (OSError, ValueError):
            allowed = False
    if not allowed:
        raise VideoProviderUnavailable("Endpoint público bloqueado: o modo de custo zero aceita apenas ComfyUI em rede privada.")
    return raw


def _workflow_path() -> Path:
    raw = os.getenv("HERMES_COMFYUI_WORKFLOW", "").strip()
    if not raw:
        raise VideoProviderUnavailable("Falta o workflow ComfyUI exportado em formato API.")
    path = Path(raw)
    if not path.is_file():
        raise VideoProviderUnavailable("O arquivo de workflow ComfyUI não foi encontrado no worker.")
    return path


def _replace_tokens(value: Any, prompt: str, negative: str, seed: int) -> Any:
    if isinstance(value, dict):
        return {key: _replace_tokens(item, prompt, negative, seed) for key, item in value.items()}
    if isinstance(value, list):
        return [_replace_tokens(item, prompt, negative, seed) for item in value]
    if isinstance(value, str):
        return value.replace("__HERMES_PROMPT__", prompt).replace(
            "__HERMES_NEGATIVE_PROMPT__", negative
        ).replace("__HERMES_SEED__", str(seed))
    return value


def _extract_video_output(history: dict[str, Any]) -> dict[str, str] | None:
    outputs = history.get("outputs") or {}
    for node in outputs.values():
        for key in ("videos", "gifs"):
            items = node.get(key) or []
            if items:
                item = items[0]
                if item.get("filename"):
                    return {
                        "filename": str(item["filename"]),
                        "subfolder": str(item.get("subfolder") or ""),
                        "type": str(item.get("type") or "output"),
                    }
    return None


async def generate_video_with_provider(
    script: dict[str, Any],
    video_id: str,
    *,
    aspect_ratio: str = "16:9",
) -> ProviderVideo:
    """Generate real motion through a self-hosted ComfyUI API; never falls back to still slides."""
    base_url = _private_comfy_url()
    workflow_file = _workflow_path()
    try:
        workflow = json.loads(workflow_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise VideoProviderUnavailable("Workflow ComfyUI inválido: " + str(exc)[:250]) from exc
    scenes = script.get("scenes") or []
    scene_text = " ".join(
        str(scene.get("narration") or scene.get("heading") or "") for scene in scenes
    )
    prompt = (
        "Original high-quality 2D/3D preschool musical cartoon animation. "
        "Consistent recurring original characters across shots, expressive faces, "
        "clear readable silhouettes, colorful storybook art direction, smooth full-body motion, "
        "gentle camera movement, child-safe joyful setting. "
        f"Story and action: {scene_text[:3500]}. "
        f"Aspect ratio {aspect_ratio}. No text, no logos, no copyrighted characters."
    )
    negative = (
        "still image, slideshow, static poster, captions, text, watermark, logo, "
        "flicker, deformed anatomy, extra limbs, scary imagery, violence"
    )
    import hashlib
    seed = int(hashlib.sha256(video_id.encode("utf-8")).hexdigest()[:8], 16)
    api_workflow = _replace_tokens(workflow, prompt, negative, seed)
    timeout = httpx.Timeout(900.0, connect=15.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        try:
            queued = await client.post(base_url + "/prompt", json={"prompt": api_workflow})
            queued.raise_for_status()
            prompt_id = str(queued.json().get("prompt_id") or "")
            if not prompt_id:
                raise RuntimeError("ComfyUI não retornou prompt_id.")
            deadline = asyncio.get_running_loop().time() + 900
            output = None
            while asyncio.get_running_loop().time() < deadline:
                await asyncio.sleep(5)
                response = await client.get(base_url + "/history/" + prompt_id)
                response.raise_for_status()
                history = response.json().get(prompt_id) or {}
                output = _extract_video_output(history)
                if output:
                    break
                status = history.get("status") or {}
                if status.get("status_str") == "error":
                    raise RuntimeError("Workflow ComfyUI terminou com erro.")
            if not output:
                raise RuntimeError("Tempo limite aguardando o vídeo do ComfyUI.")
            response = await client.get(
                base_url + "/view",
                params={
                    "filename": output["filename"],
                    "subfolder": output["subfolder"],
                    "type": output["type"],
                },
            )
            response.raise_for_status()
            video_bytes = response.content
        except (httpx.HTTPError, ValueError, RuntimeError) as exc:
            raise RuntimeError("Falha no provedor ComfyUI: " + str(exc)[:400]) from exc

    if len(video_bytes) < 50_000 or not video_bytes[:4] == b"\x00\x00\x00\x18" and b"ftyp" not in video_bytes[:32]:
        raise RuntimeError("ComfyUI retornou arquivo que não parece ser MP4 válido.")
    output_dir = Path(os.getenv("HERMES_VIDEO_DIR", "/tmp/hermes-videos")) / video_id
    output_dir.mkdir(parents=True, exist_ok=True)
    video_path = output_dir / "final.mp4"
    video_path.write_bytes(video_bytes)
    thumbnail_path = output_dir / "thumbnail.jpg"
    try:
        import imageio_ffmpeg
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        process = await asyncio.create_subprocess_exec(
            ffmpeg, "-y", "-i", str(video_path), "-frames:v", "1",
            "-q:v", "3", str(thumbnail_path),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await asyncio.wait_for(process.communicate(), timeout=120)
        if process.returncode != 0 or not thumbnail_path.is_file():
            raise RuntimeError(stderr.decode("utf-8", errors="replace")[-500:])
    except Exception as exc:
        video_path.unlink(missing_ok=True)
        raise RuntimeError("Não foi possível validar a miniatura do MP4: " + str(exc)[:300]) from exc
    duration = float(len(scenes) * 6)
    captions = ""
    return ProviderVideo(
        video_path=str(video_path),
        thumbnail_path=str(thumbnail_path),
        captions_srt=captions,
        duration_seconds=duration,
        video_bytes=len(video_bytes),
    )
