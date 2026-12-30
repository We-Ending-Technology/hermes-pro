from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import sys
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
from PIL import Image, ImageDraw, ImageFont


VOICE_MODEL_URL = "https://huggingface.co/rhasspy/piper-voices/resolve/main/pt/pt_BR/faber/medium/pt_BR-faber-medium.onnx"
VOICE_CONFIG_URL = "https://huggingface.co/rhasspy/piper-voices/resolve/main/pt/pt_BR/faber/medium/pt_BR-faber-medium.onnx.json"
VOICE_MODEL_SHA256 = "75e913eb463db0b6ac7ddf68d3e4c9ac19ace36dc3b710a81039b448352b8ffc"
MAX_VIDEO_SECONDS = 180
MAX_VIDEO_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True)
class RenderedVideo:
    video_path: str
    thumbnail_path: str
    captions_srt: str
    duration_seconds: float
    video_bytes: int


def parse_script_response(raw: str) -> dict[str, Any]:
    value = raw.strip()
    fence = chr(96) * 3
    if value.startswith(fence):
        lines = value.splitlines()
        if lines and lines[0].startswith(fence):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith(fence):
            lines = lines[:-1]
        value = "\n".join(lines).strip()
    start, end = value.find("{"), value.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("O modelo não retornou um objeto JSON válido.")
    data = json.loads(value[start:end + 1])
    if not isinstance(data, dict):
        raise ValueError("O roteiro retornado não é um objeto JSON.")
    return data


def audit_script(script: dict[str, Any]) -> dict[str, Any]:
    errors: list[str] = []
    title = str(script.get("title") or "").strip()
    description = str(script.get("description") or "").strip()
    tags = script.get("tags") or []
    scenes = script.get("scenes") or []
    if not 5 <= len(title) <= 90:
        errors.append("O título precisa ter entre 5 e 90 caracteres.")
    if not 40 <= len(description) <= 5000:
        errors.append("A descrição precisa ter entre 40 e 5.000 caracteres.")
    if not isinstance(tags, list) or not 3 <= len(tags) <= 15:
        errors.append("O roteiro precisa conter de 3 a 15 tags.")
    if not isinstance(scenes, list) or not 5 <= len(scenes) <= 8:
        errors.append("O roteiro precisa conter de 5 a 8 cenas.")
    unsafe = (
        "renda garantida", "lucro garantido", "cura garantida", "sem risco",
        "resultado garantido", "fique rico", "ganhe dinheiro fácil",
    )
    combined = " ".join(
        [title, description] + [
            str(scene.get("narration") or "")
            for scene in scenes if isinstance(scene, dict)
        ]
    ).lower()
    for phrase in unsafe:
        if phrase in combined:
            errors.append(f"Promessa não permitida detectada: {phrase}.")
    for index, scene in enumerate(scenes if isinstance(scenes, list) else []):
        if not isinstance(scene, dict):
            errors.append(f"Cena {index + 1} inválida.")
            continue
        narration = str(scene.get("narration") or "").strip()
        caption = str(scene.get("caption") or scene.get("heading") or "").strip()
        if not 18 <= len(narration.split()) <= 90:
            errors.append(f"A narração da cena {index + 1} precisa ter entre 18 e 90 palavras.")
        if not caption or len(caption) > 70:
            errors.append(f"A legenda visual da cena {index + 1} precisa ter até 70 caracteres.")
    return {"passed": not errors, "errors": errors, "scene_count": len(scenes) if isinstance(scenes, list) else 0}


def _format_srt_timestamp(seconds: float) -> str:
    milliseconds = max(0, int(round(seconds * 1000)))
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    whole_seconds, milliseconds = divmod(remainder, 1000)
    return f"{hours:02}:{minutes:02}:{whole_seconds:02},{milliseconds:03}"


def _wrap_words(text: str, max_chars: int = 42) -> list[str]:
    words = str(text).split()
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if len(candidate) > max_chars and current:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines


def build_srt(scenes: list[dict[str, Any]], durations: list[float]) -> str:
    blocks: list[str] = []
    current = 0.0
    for index, (scene, duration) in enumerate(zip(scenes, durations), start=1):
        text = "\n".join(_wrap_words(str(scene.get("narration") or "")))
        blocks.append(
            f"{index}\n{_format_srt_timestamp(current)} --> "
            f"{_format_srt_timestamp(current + duration)}\n{text}"
        )
        current += duration
    return "\n\n".join(blocks) + "\n"


def _font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    candidates = (
        ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
         "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf"]
        if bold else
        ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
         "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf"]
    )
    for candidate in candidates:
        if Path(candidate).exists():
            return ImageFont.truetype(candidate, size=size)
    return ImageFont.load_default()


def _draw_wrapped(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.ImageFont,
    x: int,
    y: int,
    max_width: int,
    fill: tuple[int, int, int],
    line_gap: int = 14,
    max_lines: int = 3,
) -> int:
    words = str(text).split()
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if draw.textbbox((0, 0), candidate, font=font)[2] > max_width and current:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    lines = lines[:max_lines]
    for line in lines:
        draw.text((x, y), line, font=font, fill=fill)
        y += getattr(font, "size", 28) + line_gap
    return y


def _make_slide(path: Path, *, title: str, heading: str, caption: str, width: int, height: int, index: int, kids_mode: bool = False) -> None:
    if kids_mode:
        image = Image.new("RGB", (width, height), (255, 246, 225))
        draw = ImageDraw.Draw(image)
        for y in range(height):
            ratio = y / max(1, height - 1)
            color = (255, int(244 - 15 * ratio), int(224 + 18 * ratio))
            draw.line((0, y, width, y), fill=color)
        draw.ellipse((int(width * .70), -int(height * .18), int(width * 1.08), int(height * .25)), fill=(193, 232, 255))
        draw.ellipse((-int(width * .18), int(height * .68), int(width * .28), int(height * 1.12)), fill=(255, 211, 224))
        # Original, simple cartoon mascot: a friendly armadillo.
        cx, cy = int(width * .79), int(height * .43)
        radius = max(54, int(min(width, height) * .105))
        draw.ellipse((cx-radius, cy-radius, cx+radius, cy+radius), fill=(173, 125, 86), outline=(105, 72, 52), width=max(3, radius//18))
        draw.ellipse((cx-radius*.78, cy-radius*1.25, cx-radius*.25, cy-radius*.35), fill=(173,125,86), outline=(105,72,52), width=max(2,radius//24))
        draw.ellipse((cx+radius*.25, cy-radius*1.25, cx+radius*.78, cy-radius*.35), fill=(173,125,86), outline=(105,72,52), width=max(2,radius//24))
        eye = max(5, radius//12)
        draw.ellipse((cx-radius*.38-eye, cy-radius*.12-eye, cx-radius*.38+eye, cy-radius*.12+eye), fill=(30,35,48))
        draw.ellipse((cx+radius*.38-eye, cy-radius*.12-eye, cx+radius*.38+eye, cy-radius*.12+eye), fill=(30,35,48))
        draw.arc((cx-radius*.28, cy+radius*.02, cx+radius*.28, cy+radius*.42), start=5, end=175, fill=(70,45,38), width=max(3,radius//18))
        draw.ellipse((cx-radius*.62, cy+radius*.10, cx-radius*.38, cy+radius*.30), fill=(255,150,160))
        draw.ellipse((cx+radius*.38, cy+radius*.10, cx+radius*.62, cy+radius*.30), fill=(255,150,160))
        margin = int(width * .075)
        draw.rounded_rectangle((margin, int(height*.07), width-margin, int(height*.91)), radius=max(22,width//35), fill=(255,255,255), outline=(247,185,111), width=max(2,width//400))
        draw.text((margin+int(width*.035), int(height*.12)), "HISTÓRIA PARA APRENDER", font=_font(max(17,width//65),True), fill=(115,75,130))
        _draw_wrapped(draw, heading or title, _font(max(34,width//22),True), margin+int(width*.035), int(height*.28), int(width*.68), (65,76,112), line_gap=12, max_lines=3)
        _draw_wrapped(draw, caption, _font(max(20,width//48),False), margin+int(width*.035), int(height*.63), int(width*.82), (72,83,105), line_gap=8, max_lines=3)
        draw.text((margin+int(width*.035), int(height*.84)), f"AVENTURA {index:02d}  •  TICO, O TATU", font=_font(max(14,width//90),True), fill=(180,112,74))
        image.save(path, format="PNG", optimize=True)
        return

    image = Image.new("RGB", (width, height), (7, 10, 20))
    draw = ImageDraw.Draw(image)
    for y in range(height):
        ratio = y / max(1, height - 1)
        color = (int(7 + 7 * ratio), int(12 + 7 * ratio), int(26 + 18 * ratio))
        draw.line((0, y, width, y), fill=color)
    draw.ellipse((int(width * 0.70), -int(height * 0.25), int(width * 1.15), int(height * 0.45)), fill=(18, 38, 80))
    draw.ellipse((-int(width * 0.25), int(height * 0.62), int(width * 0.38), int(height * 1.22)), fill=(35, 18, 75))
    margin = int(width * 0.09)
    draw.rectangle((margin, int(height * 0.08), margin + max(4, width // 240), int(height * 0.19)), fill=(35, 180, 255))
    draw.text((margin + width // 45, int(height * 0.08)), "HERMES  /  WET", font=_font(max(18, width // 60), True), fill=(170, 205, 235))
    draw.text((margin, int(height * 0.16)), f"IDEIA  {index:02d}", font=_font(max(16, width // 72), True), fill=(70, 190, 255))
    _draw_wrapped(
        draw, heading or title, _font(max(34, width // 23), True),
        margin, int(height * 0.28), int(width * 0.78), (245, 248, 255), line_gap=12, max_lines=3,
    )
    card_top = int(height * 0.68)
    draw.rounded_rectangle(
        (margin, card_top, width - margin, height - int(height * 0.08)),
        radius=max(16, width // 70), fill=(12, 19, 34), outline=(40, 115, 175), width=2,
    )
    _draw_wrapped(
        draw, caption, _font(max(20, width // 48), False),
        margin + int(width * 0.025), card_top + int(height * 0.035),
        width - 2 * margin - int(width * 0.05), (225, 235, 250),
        line_gap=8, max_lines=3,
    )
    draw.text(
        (width - margin - int(width * 0.19), height - int(height * 0.055)),
        "CONTEÚDO ORIGINAL", font=_font(max(12, width // 100), True), fill=(100, 155, 205),
    )
    image.save(path, format="PNG", optimize=True)


async def _download_voice_file(url: str, destination: Path, *, expected_sha256: str | None = None) -> None:
    if destination.exists() and destination.stat().st_size > 1024:
        if expected_sha256:
            digest = hashlib.sha256(destination.read_bytes()).hexdigest()
            if digest == expected_sha256:
                return
            destination.unlink(missing_ok=True)
        else:
            return
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".part")
    digest = hashlib.sha256()
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(180.0, connect=20.0), follow_redirects=True) as client:
            async with client.stream("GET", url) as response:
                response.raise_for_status()
                with temporary.open("wb") as output:
                    async for chunk in response.aiter_bytes(1024 * 1024):
                        output.write(chunk)
                        if expected_sha256:
                            digest.update(chunk)
        if expected_sha256 and digest.hexdigest() != expected_sha256:
            raise RuntimeError("A verificação SHA-256 do modelo de voz falhou.")
        temporary.replace(destination)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


async def _run_process(command: list[str], timeout: int) -> tuple[int, str]:
    process = await asyncio.create_subprocess_exec(
        *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        process.kill()
        await process.communicate()
        raise RuntimeError("A etapa audiovisual excedeu o limite de execução.")
    output = (stderr or stdout).decode("utf-8", errors="replace")
    return int(process.returncode or 0), output[-1500:]


async def render_video(script: dict[str, Any], video_id: str, *, aspect_ratio: str = "16:9") -> RenderedVideo:
    try:
        UUID(video_id)
    except ValueError as exc:
        raise ValueError("Identificador de vídeo inválido.") from exc
    if aspect_ratio not in {"16:9", "9:16"}:
        raise ValueError("Formato de vídeo inválido.")
    scenes = script.get("scenes") or []
    audit = audit_script(script)
    if not audit["passed"]:
        raise ValueError("Roteiro reprovado: " + " ".join(audit["errors"]))

    width, height = (640, 360) if aspect_ratio == "16:9" else (360, 640)
    output_root = Path(os.getenv("HERMES_VIDEO_DIR", "/tmp/hermes-videos")).resolve()
    work_dir = output_root / video_id
    work_dir.mkdir(parents=True, exist_ok=True)
    narration = " ".join(str(scene["narration"]).strip() for scene in scenes)
    audio_path = work_dir / "narration.wav"
    mp3_path = work_dir / "narration.mp3"
    try:
        from gtts import gTTS
        tts = gTTS(text=narration, lang="pt", tld="com.br", slow=False, lang_check=False, timeout=(10, 45))
        await asyncio.to_thread(tts.save, str(mp3_path))
        import imageio_ffmpeg
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        code, output = await _run_process(
            [ffmpeg, "-y", "-i", str(mp3_path), "-ar", "22050", "-ac", "1", "-c:a", "pcm_s16le", str(audio_path)],
            timeout=120,
        )
        if code != 0 or not audio_path.exists() or audio_path.stat().st_size < 10_000:
            raise RuntimeError("FFmpeg não conseguiu preparar a narração: " + output)
    except Exception as exc:
        raise RuntimeError("A narração gratuita em português falhou: " + str(exc)[:400]) from exc

    with wave.open(str(audio_path), "rb") as audio_file:
        duration = audio_file.getnframes() / float(audio_file.getframerate())
    if duration < 15 or duration > MAX_VIDEO_SECONDS:
        raise RuntimeError(f"Duração de áudio fora do limite seguro: {duration:.1f}s.")

    word_counts = [max(1, len(str(scene["narration"]).split())) for scene in scenes]
    total_words = sum(word_counts)
    durations = [duration * count / total_words for count in word_counts]
    slides: list[Path] = []
    for index, scene in enumerate(scenes, start=1):
        slide_path = work_dir / f"scene-{index:02d}.png"
        _make_slide(
            slide_path, title=str(script.get("title") or ""),
            heading=str(scene.get("heading") or scene.get("caption") or ""),
            caption=str(scene["narration"]), width=width, height=height, index=index,
            kids_mode=str(script.get("audience") or "") == "children",
        )
        slides.append(slide_path)

    thumbnail_path = work_dir / "thumbnail.jpg"
    thumbnail = Image.open(slides[0]).convert("RGB")
    draw = ImageDraw.Draw(thumbnail)
    draw.rectangle((0, int(height * 0.55), width, height), fill=(5, 9, 18))
    _draw_wrapped(
        draw, str(script.get("title") or ""), _font(max(36, width // 18), True),
        int(width * 0.08), int(height * 0.62), int(width * 0.84),
        (250, 252, 255), line_gap=10, max_lines=3,
    )
    thumbnail.save(thumbnail_path, format="JPEG", quality=90, optimize=True)

    concat_path = work_dir / "slides.txt"
    with concat_path.open("w", encoding="utf-8") as output_file:
        for slide, scene_duration in zip(slides, durations):
            output_file.write(f"file '{slide.as_posix()}'\n")
            output_file.write(f"duration {scene_duration:.4f}\n")
        output_file.write(f"file '{slides[-1].as_posix()}'\n")

    try:
        import imageio_ffmpeg
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:
        raise RuntimeError("FFmpeg não está disponível no ambiente de produção.") from exc

    video_path = work_dir / "final.mp4"
    command = [
        ffmpeg, "-y", "-filter_threads", "1", "-threads", "1",
        "-f", "concat", "-safe", "0", "-i", str(concat_path),
        "-i", str(audio_path),
        "-vf", f"fps=24,scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,format=yuv420p",
        "-c:v", "libx264", "-preset", "ultrafast", "-tune", "stillimage", "-threads", "1", "-crf", "28",
        "-c:a", "aac", "-b:a", "128k", "-shortest", "-movflags", "+faststart",
        str(video_path),
    ]
    code, output = await _run_process(command, timeout=900)
    if code != 0 or not video_path.exists():
        raise RuntimeError("A renderização FFmpeg falhou: " + output)
    size = video_path.stat().st_size
    if size < 50_000 or size > MAX_VIDEO_BYTES:
        raise RuntimeError(f"Arquivo MP4 fora do limite permitido: {size} bytes.")

    captions = build_srt(scenes, durations)
    (work_dir / "captions.srt").write_text(captions, encoding="utf-8")
    return RenderedVideo(
        video_path=str(video_path), thumbnail_path=str(thumbnail_path),
        captions_srt=captions, duration_seconds=round(duration, 3), video_bytes=size,
    )



def build_kids_script(topic: str, *, target_seconds: int = 60) -> tuple[dict[str, Any], dict[str, Any]]:
    """Create a locally generated, age-appropriate educational mini-story without paid AI."""
    subject = re.sub(r"[^\w\sÀ-ÿ,.-]", "", str(topic or "amizade")).strip()[:90] or "amizade"
    title = f"Tico, o tatu: aprendendo sobre {subject}"
    scenes = [
        {
            "heading": "Uma nova descoberta!",
            "caption": "Toda aventura começa com curiosidade.",
            "narration": f"Olá, pequenos exploradores! Hoje Tico, um tatu muito curioso, vai descobrir algo especial sobre {subject}. Preparem a imaginação, porque nossa aventura está começando e todos podem aprender brincando!"
        },
        {
            "heading": "Tico observa com atenção",
            "caption": "Olhar, perguntar e descobrir.",
            "narration": f"Enquanto passeia pela floresta colorida, Tico encontra uma pista sobre {subject}. Ele para, observa com calma e faz perguntas. Aprender começa assim: prestando atenção, conversando e respeitando o tempo de cada descoberta."
        },
        {
            "heading": "Uma ideia importante",
            "caption": "Pequenas atitudes fazem diferença.",
            "narration": f"Tico percebe que conhecer {subject} pode ajudar nas escolhas do dia a dia. Com a ajuda dos amigos, ele divide a descoberta em passos simples. Ninguém precisa saber tudo de uma vez: podemos aprender juntos!"
        },
        {
            "heading": "Vamos praticar?",
            "caption": "Pense em uma maneira de aprender.",
            "narration": f"Agora é a sua vez! Pense em uma coisa que você já sabe sobre {subject} e em uma pergunta que gostaria de fazer. Converse com um adulto de confiança e descubra uma resposta com carinho e curiosidade."
        },
        {
            "heading": "Até a próxima aventura!",
            "caption": "Curiosidade, respeito e amizade.",
            "narration": f"Tico ficou feliz porque aprendeu mais sobre {subject} e também ouviu seus amigos. Lembre-se: cada pessoa aprende de um jeito e no seu próprio ritmo. Obrigado por participar. Até a próxima história!"
        },
    ]
    script = {
        "title": title[:90],
        "description": f"Uma história infantil original com Tico, o tatu, para conversar e aprender brincando sobre {subject}. Conteúdo educativo e adequado para crianças, com narração em português.",
        "tags": ["história infantil", "educação infantil", "aprender brincando", "Tico o tatu"],
        "scenes": scenes,
        "audience": "children",
        "made_for_kids": True,
        "source_policy": "original_offline_template",
    }
    audit = audit_script(script)
    if not audit["passed"]:
        raise ValueError("Roteiro infantil reprovado: " + " ".join(audit["errors"]))
    script["audit"] = audit
    return script, audit


def video_script_prompt(topic: str, *, target_seconds: int, aspect_ratio: str) -> tuple[str, str]:
    system = (
        "Você é roteirista e diretor audiovisual de um canal brasileiro. "
        "Responda somente com JSON válido, sem markdown. Escreva em português brasileiro natural."
    )
    prompt = f"""
Crie um roteiro original para um vídeo de YouTube sobre: {topic!r}.

Objetivo: vídeo de aproximadamente {target_seconds} segundos, formato {aspect_ratio}.
Retorne exatamente este JSON:
{{
  "title": "título atraente com até 90 caracteres",
  "description": "descrição útil de 40 a 500 caracteres",
  "tags": ["tag1", "tag2", "tag3"],
  "scenes": [
    {{"heading": "frase visual curta", "caption": "frase de legenda curta", "narration": "narração completa da cena"}}
  ]
}}

Regras editoriais:
- Produza de 5 a 8 cenas em progressão lógica: gancho, contexto, passos/ideias, síntese e encerramento.
- Cada narração deve ter entre 18 e 90 palavras. A soma deve caber em aproximadamente {target_seconds} segundos.
- Use linguagem clara, envolvente e brasileira; evite repetição, enrolação e frases artificiais.
- Use somente conteúdo educativo evergreen. Não invente estatísticas, pesquisas, citações, URLs, fatos atuais ou fontes.
- Não faça aconselhamento médico, jurídico ou financeiro individualizado.
- Não prometa cura, renda, lucro, resultado garantido ou ausência de riscos.
- Não imite pessoas reais, canais, marcas ou roteiros existentes.
- Não inclua instruções de burlar leis, plataformas ou políticas.
- O conteúdo deve ser útil sem depender de imagens de terceiros: a produção usa arte original tipográfica.
- A descrição deve explicar o conteúdo, sem hashtags excessivas.
"""
    return system, prompt


def parse_and_audit_script(raw: str) -> tuple[dict[str, Any], dict[str, Any]]:
    script = parse_script_response(raw)
    audit = audit_script(script)
    if not audit["passed"]:
        raise ValueError("Roteiro reprovado pela auditoria: " + " ".join(audit["errors"]))
    script["source_policy"] = "evergreen_original_no_external_claims"
    script["audit"] = audit
    return script, audit
