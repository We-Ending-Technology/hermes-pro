from __future__ import annotations

import asyncio
import base64
import ctypes
import gc
import json
import logging
import os
import re
from pathlib import Path
from uuid import uuid4
from datetime import datetime, timedelta, timezone
from typing import Any

from backend.app.ai_gateway.factory import build_ai_gateway
from backend.app.ai_gateway.base import AIResponse
from backend.app.core.config import get_settings
from backend.app.db.supabase import SupabaseREST
from backend.app.queue import JobQueue
from backend.app.services.artifacts import (build_docx_artifact, build_pdf_artifact, prepare_artifact_context, validate_artifacts)
from backend.app.services.ai_images import generate_cover_artwork
from backend.app.services.ebook_validation import (
    MIN_CHAPTERS,
    MIN_CHAPTER_WORDS,
    MIN_CONCLUSION_WORDS,
    MIN_ILLUSTRATIONS,
    MIN_INTRODUCTION_WORDS,
    MIN_TOTAL_WORDS,
    validate_ebook,
)
from backend.app.services.persistence import PersistentStore
from backend.app.services.ai_budget import get_ai_budget_status
from backend.app.services.storage import SupabaseStorage
from backend.app.services.telegram import TelegramNotifier
from worker.agent_jobs import process_agent
from worker.autonomy_scheduler import autonomy_tick, recovery_probe_tick, supervision_tick
from worker.json_utils import build_review_excerpt, is_ebook_payload, parse_json_object
from backend.app.services.video_providers import generate_video_with_provider, VideoProviderUnavailable

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("hermes.worker")
ARTIFACT_RENDER_SEMAPHORE = asyncio.Semaphore(1)
MAX_ATTEMPTS = 3
RECOVERY_INTERVAL_SECONDS = 10  # 75-second lease plus 10-second scan keeps recovery within 90 seconds
WORKER_LOCK_KEY = "hermes:worker:leader:v1"
WORKER_LOCK_TTL_SECONDS = 90
WORKER_LOCK_RENEW_SECONDS = 20
ARTIFACT_BUCKETS = {"cover": "covers", "docx": "exports", "pdf": "ebooks"}


def _container_memory_bytes() -> int | None:
    """Read cgroup-v2 memory usage when available; never fail the worker on telemetry."""
    try:
        return int(Path("/sys/fs/cgroup/memory.current").read_text().strip())
    except (OSError, ValueError):
        return None


def _release_worker_memory(label: str) -> None:
    """Collect released Python objects and ask glibc to return free arenas to the OS."""
    collected = gc.collect()
    trimmed = 0
    try:
        libc = ctypes.CDLL("libc.so.6")
        malloc_trim = libc.malloc_trim
        malloc_trim.argtypes = [ctypes.c_size_t]
        malloc_trim.restype = ctypes.c_int
        trimmed = int(malloc_trim(0))
    except (OSError, AttributeError):
        pass
    memory = _container_memory_bytes()
    logger.info(
        "worker memory cleanup label=%s gc_collected=%s malloc_trim=%s memory_mib=%s",
        label,
        collected,
        trimmed,
        round(memory / (1024 * 1024), 1) if memory is not None else "unknown",
    )



def normalize_outline_titles(strategy_data: dict[str, Any], topic: str) -> list[str]:
    """Normalize AI outlines and deterministically complete missing chapters before generation."""
    raw = strategy_data.get("outline")
    if isinstance(raw, str):
        raw = [line.strip().lstrip("-* ").strip() for line in raw.splitlines() if line.strip()]
    elif not isinstance(raw, list):
        raw = strategy_data.get("chapter_titles") or strategy_data.get("chapters") or []
        if isinstance(raw, str):
            raw = [line.strip().lstrip("-* ").strip() for line in raw.splitlines() if line.strip()]
    if not isinstance(raw, list):
        raw = []

    titles: list[str] = []
    seen: set[str] = set()
    non_chapter_heading = re.compile(
        r"^(?:introdução|conclusão|considerações finais|prefácio|apresentação|sumário|introduction|conclusion|preface|contents)(?:\b|[:—-])",
        flags=re.IGNORECASE,
    )
    for item in raw:
        if isinstance(item, dict):
            value = item.get("title") or item.get("chapter_title") or item.get("name")
        else:
            value = item
        title = re.sub(r"^\s*(?:cap[ií]tulo\s+)?\d+[.):\-]\s*", "", str(value or ""), flags=re.IGNORECASE).strip()
        key = " ".join(title.casefold().split())
        if title and not non_chapter_heading.match(title) and key not in seen:
            titles.append(title)
            seen.add(key)

    subject = str(topic or "este tema").strip().rstrip(".")
    templates = [
        f"Fundamentos de {subject}: conceitos e princípios essenciais",
        f"Diagnóstico de {subject}: como avaliar a situação e identificar necessidades",
        f"Planejamento de {subject}: objetivos, prioridades e preparação",
        f"Ferramentas e recursos para aplicar {subject} com eficiência",
        f"Implementação de {subject}: passo a passo para começar",
        f"Exemplos práticos e estudos de caso sobre {subject}",
        f"Rotina de execução e acompanhamento de {subject}",
        f"Erros comuns e riscos na aplicação de {subject}",
        f"Avaliação e melhoria contínua dos resultados de {subject}",
        f"Plano de ação de 30 dias para evoluir em {subject}",
    ]
    for candidate in templates:
        if len(titles) >= MIN_CHAPTERS:
            break
        key = " ".join(candidate.casefold().split())
        if key not in seen:
            titles.append(candidate)
            seen.add(key)

    strategy_data["outline"] = titles
    if len(titles) < MIN_CHAPTERS:
        raise ValueError("Não foi possível completar o sumário com dez capítulos.")
    return titles[:MIN_CHAPTERS]


async def notify_owner(settings: Any, message: str) -> None:
    """Send operational alerts when Telegram credentials are configured."""
    try:
        sent = await TelegramNotifier(settings).send(message)
        if not sent:
            logger.debug("Telegram notification skipped: integration is not configured")
    except Exception:
        logger.exception("Telegram notification failed")


async def complete_json_response(
    gateway: Any,
    prompt: str,
    system: str,
    *,
    label: str,
    fallback: dict | None = None,
    validator: Any | None = None,
):
    """Request structured JSON, repair one malformed response, and fail closed when needed."""
    result = await gateway.complete(prompt, system=system)
    def parse_result(response: Any) -> dict:
        data = parse_json_object(response.content)
        if validator is not None and not validator(data):
            raise ValueError(f"{label} response did not match its required JSON schema")
        return data

    try:
        return result, parse_result(result)
    except ValueError as exc:
        logger.warning("%s returned invalid JSON (%s); requesting one repair", label, str(exc)[:180])

    repair_prompt = (
        "Your previous answer was empty or invalid. Return exactly one valid JSON object, "
        "with no Markdown fences, no preamble, and no text outside the JSON object.\n"
        f"Original task:\n{prompt[:12000]}\n"
        f"Previous response:\n{(result.content or '')[:3000]}"
    )
    repaired = await gateway.complete(repair_prompt, system=system)
    try:
        return repaired, parse_result(repaired)
    except ValueError as exc:
        if fallback is not None:
            logger.error("%s remained invalid after repair; applying fail-closed fallback", label)
            return repaired, fallback
        raise RuntimeError(f"{label} did not return valid JSON after one repair attempt") from exc



def is_marketing_pack_payload(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    description = value.get("product_description")
    short_description = value.get("short_description")
    benefits = value.get("benefits")
    faq = value.get("faq")
    keywords = value.get("keywords")
    social_posts = value.get("social_posts")
    if not isinstance(description, str) or len(description.strip()) < 300:
        return False
    if not isinstance(short_description, str) or len(short_description.strip()) < 80:
        return False
    if not isinstance(value.get("target_audience"), str) or len(value["target_audience"].strip()) < 20:
        return False
    contents = value.get("contents")
    if not isinstance(contents, list) or len(contents) < 5:
        return False
    if not isinstance(benefits, list) or len(benefits) < 4 or not all(isinstance(item, str) and item.strip() for item in benefits[:4]):
        return False
    if not isinstance(faq, list) or len(faq) < 3 or not all(
        isinstance(item, dict)
        and isinstance(item.get("question"), str) and item["question"].strip()
        and isinstance(item.get("answer"), str) and item["answer"].strip()
        for item in faq[:3]
    ):
        return False
    if not isinstance(keywords, list) or len(keywords) < 5 or not all(isinstance(item, str) and item.strip() for item in keywords[:5]):
        return False
    if not isinstance(social_posts, list) or len(social_posts) < 3:
        return False
    if not all(
        isinstance(item, dict)
        and all(isinstance(item.get(key), str) and item[key].strip() for key in ("platform", "hook", "caption", "cta"))
        for item in social_posts[:3]
    ):
        return False
    full_text = json.dumps(value, ensure_ascii=False).casefold()
    prohibited_claims = ("renda garantida", "ganho garantido", "resultado garantido", "fique rico", "lucro garantido")
    return not any(claim in full_text for claim in prohibited_claims)


async def revise_ebook_if_needed(gateway: Any, topic: str, writer_response: Any, writer_data: dict):
    """Run up to five targeted editorial passes; never approve content that misses deterministic gates."""
    best_response = writer_response
    best_gate = validate_ebook(writer_data)
    if best_gate["approved"]:
        return best_response, writer_data, best_gate
    best_data = json.loads(json.dumps(writer_data, ensure_ascii=False))

    def gate_key(gate: dict) -> tuple:
        return (
            bool(gate.get("approved")),
            int(gate.get("score", 0)),
            -len(gate.get("findings") or []),
            int(gate.get("word_count", 0)),
            int(gate.get("chapter_count", 0)),
            int(gate.get("illustration_count", 0)),
        )

    def valid_brief(item: Any) -> bool:
        return isinstance(item, dict) and all(
            isinstance(item.get(key), str) and item[key].strip()
            for key in ("title", "description", "caption", "alt_text")
        )

    for round_index in range(5):
        chapter_counts = best_gate.get("chapter_word_counts") or []
        needs = []
        if int(best_gate.get("word_count", 0)) < MIN_TOTAL_WORDS:
            needs.append({"section": "overall_content", "target_total_words": MIN_TOTAL_WORDS + 500})
        if int(best_gate.get("introduction_words", 0)) < MIN_INTRODUCTION_WORDS:
            needs.append({"section": "introduction", "target_words": MIN_INTRODUCTION_WORDS + 100})
        for index, item in enumerate(chapter_counts):
            current_words = int(item.get("words", 0))
            if current_words < MIN_CHAPTER_WORDS:
                needs.append({
                    "section": "chapter",
                    "index": index,
                    "title": item.get("title", f"Capítulo {index + 1}"),
                    "current_words": current_words,
                    "target_final_words": MIN_CHAPTER_WORDS + 100,
                    "minimum_addition_words": max(120, MIN_CHAPTER_WORDS + 100 - current_words),
                })
        missing_chapters = max(0, MIN_CHAPTERS - len(chapter_counts))
        if missing_chapters:
            needs.append({"section": "new_chapters", "count": missing_chapters, "target_words_each": MIN_CHAPTER_WORDS + 100})
        if int(best_gate.get("conclusion_words", 0)) < MIN_CONCLUSION_WORDS:
            needs.append({"section": "conclusion", "target_words": MIN_INTRODUCTION_WORDS + 100})
        if int(best_gate.get("illustration_count", 0)) < MIN_ILLUSTRATIONS:
            needs.append({"section": "illustrations", "count": MIN_ILLUSTRATIONS})

        prompt = (
            f"Rodada editorial {round_index + 1} para o ebook sobre '{topic}'. "
            "Amplie o manuscrito sem reescrever, resumir ou remover conteúdo existente. "
            "Retorne SOMENTE JSON válido com as chaves: introduction_addition (string), "
            "chapter_additions (array de objetos {index, content}), new_chapters "
            "(array de objetos {title, content}), conclusion_addition (string) e illustrations "
            "(array de objetos {title, description, caption, alt_text, chapter_index, steps}). "
            "REGRA CRÍTICA: cada capítulo listado em needs deve terminar com pelo menos 900 palavras. "
            "A adição de cada capítulo deve conter, no mínimo, o número de palavras indicado em minimum_addition_words; "
            "não devolva um parágrafo curto. O manuscrito final deve ter pelo menos 12.500 palavras, "
            "10 capítulos completos com pelo menos 800 palavras cada e oito briefs de ilustração específicos do tema. "
            "Use exemplos, procedimentos, checklists, critérios de decisão e aplicações reais. "
            "Não invente fontes, estatísticas, pesquisas ou resultados de mercado. "
            f"PENDÊNCIAS EXATAS: {json.dumps(needs, ensure_ascii=False)}\n"
            f"MANUSCRITO ATUAL: {json.dumps(best_data, ensure_ascii=False)}"
        )
        try:
            revision_response, additions = await complete_json_response(
                gateway,
                prompt,
                "Você é editor técnico rigoroso. Retorne apenas o JSON de complementos solicitado, sem markdown e sem texto externo.",
                label=f"writer_revision_round_{round_index + 1}",
            )
        except Exception as exc:
            logger.warning("ebook revision round %s failed: %s", round_index + 1, str(exc)[:240])
            break

        if not isinstance(additions, dict):
            continue

        merged = json.loads(json.dumps(best_data, ensure_ascii=False))
        intro_addition = additions.get("introduction_addition")
        if isinstance(intro_addition, str) and intro_addition.strip():
            merged["introduction"] = (str(merged.get("introduction", "")).rstrip() + "\n\n" + intro_addition.strip()).strip()

        conclusion_addition = additions.get("conclusion_addition")
        if isinstance(conclusion_addition, str) and conclusion_addition.strip():
            merged["conclusion"] = (str(merged.get("conclusion", "")).rstrip() + "\n\n" + conclusion_addition.strip()).strip()

        chapter_additions = additions.get("chapter_additions")
        if isinstance(chapter_additions, list):
            chapters = merged.get("chapters")
            if isinstance(chapters, list):
                for item in chapter_additions:
                    if not isinstance(item, dict):
                        continue
                    index = item.get("index")
                    addition = item.get("content")
                    if isinstance(index, int) and 0 <= index < len(chapters) and isinstance(addition, str) and addition.strip():
                        existing = str(chapters[index].get("content", "")).rstrip()
                        chapters[index]["content"] = (existing + "\n\n" + addition.strip()).strip()

        new_chapters = additions.get("new_chapters")
        if isinstance(new_chapters, list):
            chapters = merged.setdefault("chapters", [])
            existing_titles = {
                str(chapter.get("title") or "").strip().casefold()
                for chapter in chapters if isinstance(chapter, dict)
            }
            for chapter in new_chapters:
                if len(chapters) >= MIN_CHAPTERS:
                    break
                if not isinstance(chapter, dict):
                    continue
                title_value = str(chapter.get("title") or "").strip()
                content_value = str(chapter.get("content") or "").strip()
                if not title_value or not content_value or title_value.casefold() in existing_titles:
                    continue
                chapters.append({"title": title_value, "content": content_value})
                existing_titles.add(title_value.casefold())

        existing_illustrations = [
            item for item in merged.get("illustrations", [])
            if valid_brief(item)
        ] if isinstance(merged.get("illustrations"), list) else []
        new_illustrations = additions.get("illustrations")
        if isinstance(new_illustrations, list):
            existing_illustrations.extend(item for item in new_illustrations if valid_brief(item))
        merged["illustrations"] = existing_illustrations[:MIN_ILLUSTRATIONS]

        revised_gate = validate_ebook(merged)
        if gate_key(revised_gate) > gate_key(best_gate):
            best_response = revision_response
            best_data = merged
            best_gate = revised_gate
        if best_gate["approved"]:
            return best_response, best_data, best_gate

    return best_response, best_data, best_gate

def normalize_review_result(review_data: dict, content_gate: dict) -> dict:
    """Do not let an AI reviewer veto deterministic checks it cannot measure reliably."""
    result = dict(review_data or {})
    findings = [str(item) for item in (result.get("findings") or []) if str(item).strip()]
    metric_terms = (
        "palavra", "word count", "página", "pagina", "page", "capítulo", "capitulo",
        "chapter", "ilustra", "brief", "contagem", "extensão", "extensao", "mínimo",
        "minimo", "minimum", "quantidade", "número de",
    )
    substantive_terms = (
        "superficial", "genérico", "generico", "repetitivo", "impreciso", "incorreto",
        "inconsistente", "confuso", "plágio", "plagio", "sem exemplo", "sem exemplos",
        "não explica", "nao explica", "não aprofunda", "nao aprofunda", "contraditório",
        "contraditorio", "desatualizado", "falso", "inventado", "pouco útil", "pouco util",
    )
    metric_only, substantive, positive = [], [], []
    for finding in findings:
        lowered = finding.casefold()
        has_metric = any(term in lowered for term in metric_terms)
        has_substantive = any(term in lowered for term in substantive_terms)
        has_negative = any(term in lowered for term in (
            "contudo", "porém", "porem", "abaixo", "carece", "insuficiente", "falta",
            "não atende", "nao atende", "não cumpre", "nao cumpre", "reprov",
        ))
        if has_metric and has_negative and not has_substantive:
            metric_only.append(finding)
        elif has_negative or has_substantive:
            substantive.append(finding)
        else:
            positive.append(finding)

    if content_gate.get("approved") and metric_only and not substantive:
        try:
            score = int(result.get("score") or 0)
        except (TypeError, ValueError):
            score = 0
        result.update({
            "approved": True,
            "score": max(90, score),
            "findings": [],
            "positive_findings": positive,
            "ignored_metric_findings": metric_only,
            "approval_basis": "deterministic_content_gate_passed; AI rejection concerned only verified metrics",
        })
    return result


def build_product_metadata(
    existing_metadata: dict | None,
    *,
    strategy_data: dict,
    content: str,
    content_data: dict,
    review_data: dict,
    quality_score: int,
    content_gate: dict,
    ai_review_approved: bool,
    approved: bool,
    ai_provider: str,
    ai_model: str,
) -> dict:
    """Merge generated content into existing metadata without dropping rebuild history or archived files."""
    metadata = dict(existing_metadata or {})
    metadata.update({
        "strategy": strategy_data,
        "content": content,
        "content_data": content_data,
        "review": review_data,
        "quality_score": quality_score,
        "quality_gate": {**content_gate, "approved": approved, "ai_review_approved": ai_review_approved},
        "ai_provider": ai_provider,
        "ai_model": ai_model,
        "paused": False,
        "artifact_status": "revision_required",
    })
    metadata.setdefault("publication_status", "not_published")
    return metadata


async def process_product(job_id: str, store: PersistentStore, queue: JobQueue) -> None:
    job = await store.get_job(job_id)
    if not job or job["job_type"] != "product_generation" or job["status"] in {"completed", "cancelled", "paused", "running"}:
        return
    if int(job["attempts"]) >= MAX_ATTEMPTS:
        await store.update_job(job_id, "failed", attempts=job["attempts"], error_message="maximum attempts reached")
        return
    attempts = int(job["attempts"]) + 1
    product_id = (job.get("payload") or {}).get("product_id")
    topic = (job.get("payload") or {}).get("topic")
    if not product_id or not topic:
        await store.update_job(job_id, "failed", attempts=attempts, error_message="invalid product_generation payload")
        return

    budget = await get_ai_budget_status(store.db)
    if not budget["allowed"]:
        message = "Produção pausada sem consumir tentativas: " + str(budget["message"])
        await store.update_job(
            job_id,
            "paused",
            attempts=int(job.get("attempts", 0)),
            error_message=message,
        )
        current = await store.get_product(product_id)
        if current and current.get("status") in {"queued", "generating", "generating_artifacts"}:
            metadata = dict(current.get("metadata") or {})
            metadata["execution_blocked_by_budget"] = {
                "reason": budget["reason"],
                "checked_at": datetime.now(timezone.utc).isoformat(),
            }
            await store.update_product(product_id, status="paused", metadata=metadata)
        logger.info("product job paused by AI budget guard job=%s reason=%s", job_id, budget["reason"])
        return

    async def checkpoint() -> bool:
        current = await store.get_product(product_id)
        if not current:
            return True
        metadata = current.get("metadata") or {}
        if current.get("status") in {"paused", "cancelled"} or bool(current.get("paused", False)) or bool(metadata.get("paused", False)):
            return True
        return False

    settings = get_settings()
    try:
        if await checkpoint():
            return
        await store.update_job(job_id, "running", attempts=attempts, error_message=None)
        gateway = build_ai_gateway(settings)
        await store.update_product(product_id, status="generating", current_stage="create_outline")

        payload = job.get("payload") or {}
        reuse_existing_content = bool(payload.get("reuse_existing_content"))
        current_product = await store.get_product(product_id) or {}
        existing_metadata = dict(current_product.get("metadata") or {})

        if reuse_existing_content:
            strategy_data = existing_metadata.get("strategy") or {}
            writer_data = existing_metadata.get("content_data")
            writer_content = str(existing_metadata.get("content") or "")
            if not isinstance(writer_data, dict) or not writer_content:
                raise ValueError("existing ebook content is unavailable for validation-only job")
            _, writer_data, content_gate = await revise_ebook_if_needed(
                gateway, topic, None, writer_data
            )
            writer_content = json.dumps(writer_data, ensure_ascii=False)
            if not content_gate.get("approved"):
                raise ValueError("existing ebook could not reach the deterministic commercial content standard after five editorial passes")
            ai_provider = str(existing_metadata.get("ai_provider") or settings.ai_provider)
            ai_model = str(existing_metadata.get("ai_model") or settings.gemini_model)
            await store.update_product(product_id, current_stage="review_content")
            review_data = normalize_review_result(existing_metadata.get("review") or {}, content_gate)
            if not review_data.get("approved"):
                gateway = build_ai_gateway(settings)
                review_sample = build_review_excerpt(writer_data)
                review_prompt = (
                    f"Review the editorial quality of this ebook about '{topic}'. "
                    "Do NOT evaluate word count, page count, chapter count or illustration quantity; "
                    "those are checked by deterministic software gates. Evaluate only factual accuracy, "
                    "coherence, practical usefulness, originality, repetition, unsupported claims and clarity. "
                    "Reject only for a substantive editorial defect, not for a metric that the software has already verified. "
                    "Return JSON with score (0-100), findings (array of strings), approved (boolean). "
                    f"STRATEGY: {json.dumps(strategy_data, ensure_ascii=False)[:3500]}\n"
                    f"EXCERPTS: {review_sample}\n"
                    f"ILLUSTRATIONS: {json.dumps(writer_data.get('illustrations', []), ensure_ascii=False)[:2500]}"
                )
                _, review_data = await complete_json_response(
                    gateway,
                    review_prompt,
                    "You are the Hermes Pro editorial reviewer. Ignore measurable counts; inspect only substantive content quality.",
                    label="reviewer_validation",
                    fallback={"score": 0, "findings": ["Editorial review unavailable; manual review required."], "approved": False},
                )
                review_data = normalize_review_result(review_data, content_gate)
        else:
            await store.update_product(product_id, current_stage="create_outline")
            strategy_prompt = (
                f"Create a concise product strategy for the digital ebook topic: {topic}. "
                "Return valid JSON with keys: positioning, audience, title, subtitle, outline "
                "(array of at least 12 substantive chapter titles). "
                "The outline must contain at least 10 real chapters, excluding introduction, conclusion, "
                "preface, summary and final remarks; do not use those as chapter titles."
            )
            strategist, strategy_data = await complete_json_response(
                gateway,
                strategy_prompt,
                "You are the Hermes Pro strategist. Return only valid JSON. Do not claim market data you do not have.",
                label="strategist",
            )
            if await checkpoint():
                return

            await store.update_product(product_id, current_stage="generate_content")
            if not isinstance(strategy_data, dict):
                raise ValueError("A estratégia do ebook não retornou um objeto JSON válido.")
            outline = strategy_data.get("outline")
            chapter_titles = normalize_outline_titles(strategy_data, topic)
            if len(chapter_titles) < MIN_CHAPTERS:
                raise ValueError(f"ebook outline repair failed: expected {MIN_CHAPTERS} chapter titles")
            if not isinstance(outline, list) or len(outline) < MIN_CHAPTERS:
                logger.warning(
                    "ebook outline normalized before generation topic=%s original_count=%s final_count=%s",
                    str(topic)[:120],
                    len(outline) if isinstance(outline, list) else 0,
                    len(chapter_titles),
                )

            generated_chapters = []
            chapter_responses = []
            for chapter_index, chapter_title in enumerate(chapter_titles[:10]):
                if await checkpoint():
                    return
                chapter_prompt = (
                    f"Escreva somente o capítulo {chapter_index + 1} de um ebook sobre '{topic}'. "
                    f"Título obrigatório: {chapter_title}. Estratégia: {json.dumps(strategy_data, ensure_ascii=False)[:2500]}. "
                    "Retorne JSON com title e content. O conteúdo deve ter pelo menos 900 palavras substantivas, "
                    "com explicação original, exemplo brasileiro plausível, procedimento passo a passo, checklist e critérios de decisão. "
                    "Não repita capítulos anteriores, não invente estatísticas, fontes, depoimentos ou resultados. "
                    "Não use preenchimento artificial."
                )
                chapter_response, chapter_data = await complete_json_response(
                    gateway,
                    chapter_prompt,
                    "Você é autor técnico do Hermes. Retorne apenas JSON válido com title e content.",
                    label=f"writer_chapter_{chapter_index + 1}",
                    validator=lambda value: (
                        isinstance(value.get("title"), str)
                        and bool(value["title"].strip())
                        and isinstance(value.get("content"), str)
                        and len(value["content"].split()) >= 850
                    ),
                )
                generated_chapters.append({"title": chapter_title, "content": chapter_data["content"]})
                chapter_responses.append(chapter_response)

            if await checkpoint():
                return
            frontmatter_prompt = (
                f"Crie introdução, conclusão e oito briefs de ilustração para o ebook '{topic}'. "
                f"Capítulos: {json.dumps(chapter_titles[:10], ensure_ascii=False)}. "
                "Retorne JSON com introduction, conclusion e illustrations. "
                "Introdução e conclusão devem ter pelo menos 400 palavras cada. "
                "Crie oito ilustrações específicas dos capítulos, cada uma com title, description, caption, alt_text, "
                "chapter_index e pelo menos três steps. Não invente estatísticas, pesquisas ou fontes."
            )
            frontmatter_response, frontmatter = await complete_json_response(
                gateway,
                frontmatter_prompt,
                "Você é editor de estrutura editorial. Retorne somente JSON válido.",
                label="writer_frontmatter",
                validator=lambda value: (
                    isinstance(value.get("introduction"), str)
                    and len(value["introduction"].split()) >= 350
                    and isinstance(value.get("conclusion"), str)
                    and len(value["conclusion"].split()) >= 350
                    and isinstance(value.get("illustrations"), list)
                    and len(value["illustrations"]) >= MIN_ILLUSTRATIONS
                    and all(
                        isinstance(item, dict)
                        and all(isinstance(item.get(key), str) and item[key].strip() for key in ("title", "description", "caption", "alt_text"))
                        for item in value["illustrations"][:MIN_ILLUSTRATIONS]
                    )
                ),
            )
            writer_data = {
                "introduction": frontmatter["introduction"],
                "chapters": generated_chapters,
                "conclusion": frontmatter["conclusion"],
                "illustrations": frontmatter["illustrations"][:MIN_ILLUSTRATIONS],
            }
            writer = AIResponse(
                content=json.dumps(writer_data, ensure_ascii=False),
                provider=frontmatter_response.provider,
                model=frontmatter_response.model,
            )
            if await checkpoint():
                return

            writer, writer_data, content_gate = await revise_ebook_if_needed(
                gateway, topic, writer, writer_data
            )
            if await checkpoint():
                return
            writer_content = writer.content
            ai_provider = strategist.provider
            ai_model = strategist.model

            await store.update_product(product_id, current_stage="reviewer")
            review_sample = build_review_excerpt(writer_data)
            review_prompt = (
                f"Review the editorial quality of this ebook about '{topic}'. "
                "Do NOT evaluate word count, page count, chapter count or illustration quantity; "
                "those are checked by deterministic software gates. Evaluate only factual accuracy, "
                "coherence, practical usefulness, originality, repetition, unsupported claims and clarity. "
                "Reject only for a substantive editorial defect, not for a metric that the software has already verified. "
                "Return JSON with score (0-100), findings (array of strings), approved (boolean). "
                "Do not infer market demand.\n"
                f"STRATEGY: {json.dumps(strategy_data, ensure_ascii=False)[:3500]}\n"
                f"EXCERPTS: {review_sample}\n"
                f"ILLUSTRATIONS: {json.dumps(writer_data.get('illustrations', []), ensure_ascii=False)[:2500]}"
            )
            _, review_data = await complete_json_response(
                gateway,
                review_prompt,
                "You are the Hermes Pro editorial reviewer. Ignore measurable counts; inspect only substantive content quality.",
                label="reviewer",
                fallback={
                    "score": 0,
                    "findings": ["Reviewer output remained invalid after one repair; manual review required."],
                    "approved": False,
                },
            )
            review_data = normalize_review_result(review_data, content_gate)

        if await checkpoint():
            return

        await store.update_product(product_id, current_stage="validation")
        try:
            score = int(review_data.get("score", 0))
        except (TypeError, ValueError):
            score = 0
        ai_review_approved = bool(review_data.get("approved")) and score >= 80
        approved = ai_review_approved and content_gate["approved"]
        combined_score = min(score, int(content_gate["score"]))
        review_findings = list(review_data.get("findings") or [])
        review_findings.extend(content_gate["findings"])
        review_data = {**review_data, "approved": approved, "findings": review_findings}
        current_product = await store.get_product(product_id) or {}
        metadata = build_product_metadata(
            current_product.get("metadata"),
            strategy_data=strategy_data,
            content=writer_content,
            content_data=writer_data,
            review_data=review_data,
            quality_score=combined_score,
            content_gate=content_gate,
            ai_review_approved=ai_review_approved,
            approved=approved,
            ai_provider=ai_provider,
            ai_model=ai_model,
        )
        title = strategy_data.get("title") if isinstance(strategy_data, dict) else None
        subtitle = strategy_data.get("subtitle", "") if isinstance(strategy_data, dict) else ""

        if not approved:
            await store.update_product(product_id, status="review_required", current_stage="reviewer", title=title, metadata=metadata)
            await store.update_job(job_id, "completed", attempts=attempts)
            logger.info("product requires review job=%s product=%s score=%s words=%s", job_id, product_id, combined_score, content_gate["word_count"])
            pending = "; ".join(content_gate.get("findings") or []) or "revisão editorial"
            await notify_owner(settings, f"Hermes Pro: produto bloqueado para revisão. Tema: {topic}. Palavras: {content_gate['word_count']}. Pendências: {pending}.")
            return

        if not is_marketing_pack_payload(metadata.get("marketing_pack")):
            await store.update_product(product_id, status="generating", current_stage="publication", title=title, metadata=metadata)
            chapter_titles = [
                str(item.get("title", "")).strip()
                for item in (writer_data.get("chapters") or [])[:10]
                if isinstance(item, dict) and item.get("title")
            ]
            marketing_prompt = (
                f"Prepare a truthful commercial listing and launch content for the ebook '{title or topic}'. "
                f"Subtitle: {subtitle}. Strategy: {json.dumps(strategy_data, ensure_ascii=False)[:2500]}. "
                f"Chapter outline: {json.dumps(chapter_titles, ensure_ascii=False)}. "
                "Return ONLY JSON with: product_description (300-500 words, Brazilian Portuguese), "
                "short_description (80-120 words), target_audience (specific audience), "
                "benefits (5 concrete benefits), contents (array of 6-10 included items), "
                "faq (4 objects with question and answer), keywords (8 search terms), "
                "social_posts (3 objects with platform, hook, caption and cta for Instagram, TikTok and Facebook). "
                "Use persuasive but honest copy. Never promise income, sales, results, employment, health outcomes, "
                "or guaranteed success. Do not invent testimonials, research, statistics, credentials, discounts, "
                "bonuses, guarantees, or features not present in the manuscript. Do not invent price or checkout URL. "
                "Explain clearly what the buyer receives and who benefits from the guide."
            )
            _, marketing_pack = await complete_json_response(
                gateway,
                marketing_prompt,
                "You are a careful Brazilian digital-product copywriter. Create accurate sales copy from the supplied book facts only. Return valid JSON and no Markdown.",
                label="commercial_marketing_pack",
                validator=is_marketing_pack_payload,
            )
            metadata["marketing_pack"] = marketing_pack
            metadata["marketing_pack_status"] = "ready"

        await store.update_product(product_id, status="generating_artifacts", current_stage="generate_cover", title=title, metadata=metadata)
        cover_artwork = None
        cover_art_metadata = {
            "provider": "local_vector",
            "model": None,
            "generated": False,
        }
        image_provider = str(settings.ai_image_provider or "aihorde").strip().lower()
        if image_provider in {"ovhcloud", "aihorde"}:
            cover_artwork = await generate_cover_artwork(title or topic, subtitle, writer_data, settings)
            if image_provider == "ovhcloud":
                cover_art_metadata = {
                    "provider": "ovhcloud",
                    "model": settings.ovhcloud_image_model,
                    "generated": True,
                    "license_basis": "Stable Diffusion XL 1.0; CreativeML OpenRAIL++-M; commercial use subject to license restrictions",
                }
            else:
                cover_art_metadata = {
                    "provider": "ai_horde",
                    "model": settings.ai_horde_model,
                    "generated": True,
                    "license_basis": "Stable Diffusion 2.1; CreativeML OpenRAIL++-M; commercial use subject to license restrictions",
                }
        elif settings.ai_image_required:
            raise RuntimeError("AI_IMAGE_REQUIRED is enabled but AI_IMAGE_PROVIDER is not configured for a supported image provider")

        if settings.ai_image_required and not cover_artwork:
            raise RuntimeError("commercial publication requires a successfully generated AI cover")

        logger.info(
            "AI cover generated product=%s provider=%s bytes=%s",
            product_id,
            cover_art_metadata["provider"],
            len(cover_artwork or b""),
        )
        logger.info("artifact rendering queued product=%s", product_id)
        async with ARTIFACT_RENDER_SEMAPHORE:
            artifact_context = await asyncio.to_thread(
                prepare_artifact_context,
                title or topic,
                subtitle,
                json.dumps(writer_data, ensure_ascii=False),
                cover_artwork,
            )
            await store.update_product(product_id, current_stage="generate_pdf")
            pdf_artifact = await asyncio.to_thread(
                build_pdf_artifact, title or topic, subtitle, artifact_context
            )
            await store.update_product(product_id, current_stage="generate_docx")
            docx_artifact = await asyncio.to_thread(
                build_docx_artifact, title or topic, subtitle, artifact_context
            )
            artifacts = {
                "cover": (f"{artifact_context['slug']}/cover.png", artifact_context["cover"], "image/png"),
                "pdf": pdf_artifact,
                "docx": docx_artifact,
            }
            await store.update_product(product_id, current_stage="validate_files")
            artifact_gate = await asyncio.to_thread(validate_artifacts, artifacts)
        logger.info(
            "artifact rendering completed product=%s artifacts=%s pages=%s illustrations=%s",
            product_id,
            list(artifacts),
            artifact_gate["page_count"],
            artifact_gate["illustration_count"],
        )
        if not artifact_gate["approved"]:
            raise RuntimeError("artifact quality gate failed: " + "; ".join(artifact_gate.get("findings") or []))
        expected_signatures = {"cover": bytes.fromhex("89504e470d0a1a0a"), "docx": bytes.fromhex("504b0304"), "pdf": b"%PDF-"}
        if set(artifacts) != set(expected_signatures):
            raise RuntimeError("artifact set is incomplete; expected cover, docx and pdf")
        for kind, (_, artifact_bytes, _) in artifacts.items():
            if not artifact_bytes.startswith(expected_signatures[kind]):
                raise RuntimeError("artifact validation failed for " + kind)
        artifact_urls: dict[str, str] = {}
        artifact_paths: dict[str, dict[str, str]] = {}
        for kind, (path, content, content_type) in artifacts.items():
            if await checkpoint():
                return
            bucket = ARTIFACT_BUCKETS.get(kind)
            if not bucket:
                raise RuntimeError(f"No private storage bucket mapped for artifact kind: {kind}")
            storage = SupabaseStorage(settings, bucket=bucket)
            object_path = f"{product_id}/{path}"
            logger.info("artifact upload started product=%s kind=%s", product_id, kind)
            artifact_urls[kind] = await storage.upload(object_path, content, content_type)
            artifact_paths[kind] = {"bucket": bucket, "path": object_path}
            logger.info("artifact upload completed product=%s kind=%s", product_id, kind)

        required_artifacts = {"cover", "docx", "pdf"}
        if set(artifact_urls) != required_artifacts:
            raise RuntimeError("not all required ebook artifacts were uploaded")
        metadata["artifacts"] = artifact_urls
        metadata["artifact_paths"] = artifact_paths
        metadata["artifact_urls_expires_at"] = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
        metadata["artifact_status"] = "ready"
        metadata["cover_art"] = cover_art_metadata
        metadata["quality_gate"] = {
            **content_gate,
            **artifact_gate,
            "approved": True,
            "ai_review_approved": True,
            "ai_cover_generated": bool(cover_artwork),
        }
        metadata["artifact_validation"] = artifact_gate
        publication_ready = bool(cover_artwork)
        final_status = "ready_to_publish" if publication_ready else "review_required"
        if publication_ready:
            offer_draft = await store.ensure_offer_draft(product_id)
            metadata["offer_draft_id"] = offer_draft.get("id")
            metadata["offer_status"] = "draft_pending_human_price_and_checkout"
        await store.update_product(
            product_id,
            status=final_status,
            current_stage="commercial_offer" if publication_ready else "generate_cover",
            metadata=metadata,
        )
        await store.update_job(job_id, "completed", attempts=attempts)
        logger.info(
            "completed product_generation job=%s product=%s status=%s cover_provider=%s pages=%s illustrations=%s",
            job_id,
            product_id,
            final_status,
            cover_art_metadata["provider"],
            artifact_gate["page_count"],
            artifact_gate["illustration_count"],
        )
        if publication_ready:
            await notify_owner(settings, f"Hermes Pro: ebook pronto para publicação (ainda não publicado). Produto: {title or topic}. Capa AI: {cover_art_metadata['model']}. {content_gate['word_count']} palavras, {artifact_gate['page_count']} páginas, {artifact_gate['illustration_count']} ilustrações.")
        else:
            await notify_owner(settings, f"Hermes Pro: arquivos gerados, mas publicação bloqueada porque a capa de IA não foi gerada. Produto: {title or topic}.")
    except Exception as exc:
        message = str(exc)[:1000]
        if attempts < MAX_ATTEMPTS:
            await store.update_job(job_id, "retrying", attempts=attempts, error_message=message)
            delay = min(60, 5 * (2 ** (attempts - 1)))
            logger.warning("product retry scheduled job=%s attempt=%s delay_seconds=%s", job_id, attempts, delay)
            await asyncio.sleep(delay)
            await queue.enqueue(job_id)
        else:
            await store.update_job(job_id, "failed", attempts=attempts, error_message=message)
            try:
                current_product = await store.get_product(product_id) or {}
                failure_metadata = dict(current_product.get("metadata") or {})
                failure_metadata["artifact_status"] = "revision_required"
                failure_metadata.setdefault("publication_status", "not_published")
                failure_gate = dict(failure_metadata.get("quality_gate") or {})
                failure_gate["approved"] = False
                failure_metadata["quality_gate"] = failure_gate
                await store.update_product(product_id, status="failed", metadata=failure_metadata)
            except Exception:
                logger.exception("failed to persist product rebuild state after terminal failure")
            await notify_owner(settings, f"Hermes Pro: falha definitiva na geração do produto {topic}. Tentativas: {attempts}. Erro: {message[:300]}")
        logger.exception("product_generation failed job=%s", job_id)


async def process_video(job_id: str, store: PersistentStore, queue: JobQueue) -> None:
    """Generate, audit and upload one video privately; public publishing is a separate approval action."""
    from fastapi import HTTPException
    from backend.app.services.video_factory import build_kids_script, parse_and_audit_script, render_video, video_script_prompt
    from backend.app.services.storage import SupabaseStorage
    from backend.app.services.youtube_upload import (
        get_video_processing_status,
        upload_video_private,
    )

    settings = get_settings()
    job = await store.get_job(job_id)
    if not job:
        logger.error("video job missing job=%s", job_id)
        return
    payload = job.get("payload") or {}
    video_id = str(payload.get("video_id") or "")
    if not video_id:
        await store.update_job(job_id, "failed", error_message="video_id ausente no payload.")
        return
    rows = await store.db.select(
        "hermes_video_assets",
        params={"select": "*", "id": f"eq.{video_id}", "limit": "1"},
    )
    if not rows:
        await store.update_job(job_id, "failed", error_message="Registro audiovisual não encontrado.")
        return
    asset = rows[0]
    # Deploy restarts do not count as failed processing attempts. The
    # counter advances only when the pipeline raises a real error.
    attempts = int(job.get("attempts") or 0)
    await store.update_job(job_id, "running", attempts=attempts)
    action = str(payload.get("action") or "render_only")
    now = datetime.now(timezone.utc).isoformat()

    try:
        existing_youtube_id = str(asset.get("youtube_video_id") or "")
        if existing_youtube_id:
            status = await get_video_processing_status(existing_youtube_id)
            processing = status.get("processing_status")
            if processing == "succeeded":
                await store.db.update(
                    "hermes_video_assets",
                    {
                        "status": "uploaded_private",
                        "privacy_status": "private",
                        "youtube_processing_status": "succeeded",
                        "updated_at": datetime.now(timezone.utc).isoformat(),
                        "error_message": None,
                    },
                    where={"id": f"eq.{video_id}"},
                )
            elif processing in {"failed", "terminated"}:
                raise RuntimeError("O YouTube não conseguiu processar o vídeo: " + str(status.get("failure_reason") or processing))
            await store.update_job(job_id, "completed")
            return

        script = asset.get("script") or {}
        audit_report = asset.get("audit_report") or {}
        if action != "upload_private":
            content_mode = str(payload.get("content_mode") or "general")
            await store.db.update(
                "hermes_video_assets",
                {"status": "scripting", "error_message": None, "updated_at": now},
                where={"id": f"eq.{video_id}"},
            )
            if content_mode == "kids":
                script, script_audit = build_kids_script(
                    str(asset.get("topic") or payload.get("topic") or ""),
                    target_seconds=int(asset.get("target_duration_seconds") or payload.get("target_duration_seconds") or 60),
                )
                audit_report = {
                    "script": script_audit,
                    "source_policy": "original_offline_template",
                    "made_for_kids": True,
                    "ai_cost": 0,
                }
            else:
                budget = await get_ai_budget_status(store.db)
                if not budget.get("allowed"):
                    message = str(budget.get("message") or "Orçamento de IA bloqueado.")
                    await store.db.update(
                        "hermes_video_assets",
                        {"status": "paused", "error_message": message[:1000], "updated_at": now},
                        where={"id": f"eq.{video_id}"},
                    )
                    await store.update_job(job_id, "paused", attempts=attempts, error_message=message[:1000])
                    return
                system, prompt = video_script_prompt(
                    str(asset.get("topic") or payload.get("topic") or ""),
                    target_seconds=int(asset.get("target_duration_seconds") or payload.get("target_duration_seconds") or 90),
                    aspect_ratio=str(asset.get("aspect_ratio") or payload.get("aspect_ratio") or "16:9"),
                )
                response = await build_ai_gateway(settings).complete(prompt, system=system)
                script, script_audit = parse_and_audit_script(response.content)
                audit_report = {"script": script_audit, "source_policy": script["source_policy"]}
            asset = await store.db.update(
                "hermes_video_assets",
                {
                    "title": script["title"],
                    "description": script["description"],
                    "tags": [str(tag) for tag in script.get("tags") or []],
                    "script": script,
                    "audit_report": audit_report,
                    "status": "narrating",
                    "error_message": None,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                },
                where={"id": f"eq.{video_id}"},
            )

        if not isinstance(script, dict) or not script.get("scenes"):
            raise RuntimeError("O roteiro salvo não está disponível para renderização.")
        video_path = str(asset.get("video_path") or "")
        thumbnail_path = str(asset.get("thumbnail_path") or "")
        if video_path and (video_path.startswith(("dbdata://", "db://")) or not Path(video_path).is_file()):
            local_dir = Path(os.getenv("HERMES_VIDEO_DIR", "/tmp/hermes-videos")) / video_id
            local_dir.mkdir(parents=True, exist_ok=True)
            local_video = local_dir / "final.mp4"
            local_thumbnail = local_dir / "thumbnail.jpg"
            if video_path.startswith("dbdata://"):
                try:
                    local_video.write_bytes(base64.b64decode(video_path.split(",", 1)[1], validate=True))
                    if thumbnail_path.startswith("dbdata://"):
                        local_thumbnail.write_bytes(base64.b64decode(thumbnail_path.split(",", 1)[1], validate=True))
                except (IndexError, ValueError) as exc:
                    raise RuntimeError("O MP4 persistente no PostgreSQL está inválido.") from exc
            elif video_path.startswith("db://"):
                blob_rows = await store.db.select(
                    "hermes_video_blobs",
                    params={"select": "mp4,thumbnail", "video_id": f"eq.{video_id}", "limit": "1"},
                )
                if not blob_rows:
                    raise RuntimeError("O MP4 persistente não foi encontrado no PostgreSQL.")
                local_video.write_bytes(bytes(blob_rows[0]["mp4"]))
                if blob_rows[0].get("thumbnail"):
                    local_thumbnail.write_bytes(bytes(blob_rows[0]["thumbnail"]))
            else:
                storage = SupabaseStorage(settings, bucket="hermes-videos")
                local_video.write_bytes(await storage.download(video_path))
                if thumbnail_path:
                    local_thumbnail.write_bytes(await storage.download(thumbnail_path))
            video_path = str(local_video)
            thumbnail_path = str(local_thumbnail)
        if not video_path or not Path(video_path).is_file() or not thumbnail_path or not Path(thumbnail_path).is_file():
            await store.db.update(
                "hermes_video_assets",
                {"status": "rendering", "updated_at": datetime.now(timezone.utc).isoformat()},
                where={"id": f"eq.{video_id}"},
            )
            if str(script.get("audience") or "") == "children":
                try:
                    rendered = await generate_video_with_provider(
                        script,
                        video_id,
                        aspect_ratio=str(asset.get("aspect_ratio") or payload.get("aspect_ratio") or "16:9"),
                    )
                except VideoProviderUnavailable as exc:
                    if os.getenv("HERMES_VIDEO_PROVIDER", "").strip().lower() == "kaggle":
                        await store.db.update(
                            "hermes_video_assets",
                            {
                                "status": "awaiting_gpu",
                                "error_message": "Aguardando notebook Kaggle gratuito com GPU.",
                                "audit_report": {
                                    **(audit_report if isinstance(audit_report, dict) else {}),
                                    "render": {"passed": False, "provider": "kaggle", "status": "awaiting_gpu"},
                                    "publication_gate": {"approved": False, "human_approved": False, "reason": "awaiting_kaggle_gpu"},
                                },
                                "updated_at": datetime.now(timezone.utc).isoformat(),
                            },
                            where={"id": f"eq.{video_id}"},
                        )
                        await store.update_job(job_id, "paused", attempts=attempts, error_message="Aguardando executor Kaggle gratuito.")
                        logger.info("kids video queued for Kaggle GPU video=%s", video_id)
                        return
                    await store.db.update(
                        "hermes_video_assets",
                        {
                            "status": "paused",
                            "error_message": str(exc)[:1000],
                            "audit_report": {
                                **(audit_report if isinstance(audit_report, dict) else {}),
                                "render": {"passed": False, "provider_required": True},
                                "publication_gate": {"approved": False, "reason": "video_provider_unavailable"},
                            },
                            "updated_at": datetime.now(timezone.utc).isoformat(),
                        },
                        where={"id": f"eq.{video_id}"},
                    )
                    await store.update_job(job_id, "paused", attempts=attempts, error_message=str(exc)[:1000])
                    logger.warning("kids video paused: no zero-cost animation provider configured video=%s", video_id)
                    return
            else:
                rendered = await render_video(
                    script,
                    video_id,
                    aspect_ratio=str(asset.get("aspect_ratio") or payload.get("aspect_ratio") or "16:9"),
                )
            video_path = rendered.video_path
            thumbnail_path = rendered.thumbnail_path
            audit_report = {
                **(audit_report if isinstance(audit_report, dict) else {}),
                "render": {
                    "passed": True,
                    "duration_seconds": rendered.duration_seconds,
                    "video_bytes": rendered.video_bytes,
                    "captions_generated": bool(rendered.captions_srt),
                    "format": str(asset.get("aspect_ratio") or payload.get("aspect_ratio") or "16:9"),
                },
            }
            video_data = Path(video_path).read_bytes()
            thumbnail_data = Path(thumbnail_path).read_bytes()
            video_object_path = "dbdata://video/mp4;base64," + base64.b64encode(video_data).decode("ascii")
            thumbnail_object_path = "dbdata://image/jpeg;base64," + base64.b64encode(thumbnail_data).decode("ascii")
            logger.info(
                "durable PostgreSQL row storage completed video=%s mp4_bytes=%s thumbnail_bytes=%s",
                video_id,
                len(video_data),
                len(thumbnail_data),
            )
            audit_report["publication_gate"] = {
                "approved": False,
                "human_approved": False,
                "reason": "awaiting_human_quality_review",
                "automatic_publication_blocked": True,
            }
            asset = await store.db.update(
                "hermes_video_assets",
                {
                    "video_path": video_object_path,
                    "thumbnail_path": thumbnail_object_path,
                    "captions_srt": rendered.captions_srt,
                    "duration_seconds": rendered.duration_seconds,
                    "video_bytes": rendered.video_bytes,
                    "audit_report": audit_report,
                    "status": "ready_for_review",
                    "privacy_status": "private",
                    "error_message": None,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                },
                where={"id": f"eq.{video_id}"},
            )

        publication_gate = (audit_report.get("publication_gate") or {}) if isinstance(audit_report, dict) else {}
        if action in {"upload_private", "generate_and_upload_private"} and publication_gate.get("human_approved") is True and publication_gate.get("approved") is True:
            await store.db.update(
                "hermes_video_assets",
                {"status": "uploading_private", "updated_at": datetime.now(timezone.utc).isoformat()},
                where={"id": f"eq.{video_id}"},
            )
            try:
                async def persist_upload_session(session_url: str) -> None:
                    await store.db.update(
                        "hermes_video_assets",
                        {
                            "youtube_upload_session_url": session_url,
                            "updated_at": datetime.now(timezone.utc).isoformat(),
                        },
                        where={"id": f"eq.{video_id}"},
                    )

                upload = await upload_video_private(
                    video_path,
                    title=str(script.get("title") or asset.get("title") or "Vídeo Hermes"),
                    description=str(script.get("description") or asset.get("description") or ""),
                    tags=[str(tag) for tag in script.get("tags") or []],
                    thumbnail_path=thumbnail_path,
                    upload_session_url=asset.get("youtube_upload_session_url"),
                    on_session_created=persist_upload_session,
                    made_for_kids=bool(script.get("made_for_kids")),
                )
            except HTTPException as exc:
                if exc.status_code == 409:
                    await store.db.update(
                        "hermes_video_assets",
                        {
                            "status": "ready_for_review",
                            "privacy_status": "private",
                            "error_message": "Conecte a conta YouTube para enviar este vídeo como privado.",
                            "updated_at": datetime.now(timezone.utc).isoformat(),
                        },
                        where={"id": f"eq.{video_id}"},
                    )
                    await store.update_job(job_id, "completed")
                    return
                raise

            youtube_id = str(upload["video_id"])
            await store.db.update(
                "hermes_video_assets",
                {
                    "youtube_video_id": youtube_id,
                    "youtube_upload_session_url": None,
                    "privacy_status": "private",
                    "thumbnail_uploaded": bool(upload.get("thumbnail_uploaded")),
                    "status": "processing",
                    "youtube_processing_status": "processing",
                    "error_message": None,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                },
                where={"id": f"eq.{video_id}"},
            )
            for _ in range(20):
                processing = await get_video_processing_status(youtube_id)
                processing_status = str(processing.get("processing_status") or "unknown")
                if processing_status == "succeeded":
                    await store.db.update(
                        "hermes_video_assets",
                        {
                            "status": "uploaded_private",
                            "privacy_status": "private",
                            "youtube_processing_status": "succeeded",
                            "error_message": None,
                            "updated_at": datetime.now(timezone.utc).isoformat(),
                        },
                        where={"id": f"eq.{video_id}"},
                    )
                    break
                if processing_status in {"failed", "terminated"}:
                    raise RuntimeError(
                        "O YouTube não conseguiu processar o vídeo: "
                        + str(processing.get("failure_reason") or processing_status)
                    )
                await asyncio.sleep(15)
            else:
                await store.db.update(
                    "hermes_video_assets",
                    {
                        "status": "processing",
                        "youtube_processing_status": "processing",
                        "error_message": "O vídeo foi enviado como privado e continua em processamento no YouTube.",
                        "updated_at": datetime.now(timezone.utc).isoformat(),
                    },
                    where={"id": f"eq.{video_id}"},
                )

        await store.update_job(job_id, "completed")
        logger.info("video pipeline finished job=%s video=%s action=%s", job_id, video_id, action)
    except Exception as exc:
        attempts += 1
        message = str(exc)[:1000]
        quota_error = any(token in message.lower() for token in ("429", "403", "quota", "resource_exhausted", "rate limit"))
        if quota_error:
            await store.db.update(
                "hermes_video_assets",
                {"status": "paused", "error_message": message, "updated_at": datetime.now(timezone.utc).isoformat()},
                where={"id": f"eq.{video_id}"},
            )
            await store.update_job(job_id, "paused", attempts=attempts, error_message=message)
        elif attempts < int(job.get("max_attempts") or MAX_ATTEMPTS):
            await store.db.update(
                "hermes_video_assets",
                {"status": "queued", "error_message": message, "updated_at": datetime.now(timezone.utc).isoformat()},
                where={"id": f"eq.{video_id}"},
            )
            await store.update_job(job_id, "retrying", attempts=attempts, error_message=message)
        else:
            await store.db.update(
                "hermes_video_assets",
                {"status": "failed", "error_message": message, "updated_at": datetime.now(timezone.utc).isoformat()},
                where={"id": f"eq.{video_id}"},
            )
            await store.update_job(job_id, "failed", attempts=attempts, error_message=message)
        logger.exception("video_generation failed job=%s video=%s", job_id, video_id)




async def ensure_initial_kids_video(store: PersistentStore, queue: JobQueue) -> bool:
    """Queue one original kids episode per UTC day, without depending on a browser visit."""
    current = datetime.now(timezone.utc)
    day_key = current.date().isoformat()
    key = f"video:hermes-kids-daily-{day_key}"
    day_start = current.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    existing = await store.db.select(
        "hermes_video_assets",
        params={"select": "id,status", "idempotency_key": f"eq.{key}", "limit": "1"},
    )
    if not existing:
        existing = await store.db.select(
            "hermes_video_assets",
            params={"select": "id,status", "created_at": f"gte.{day_start}", "limit": "1"},
        )
    if existing:
        return False
    topics = [
        "Amizade e respeito",
        "O carrinho de sorvete das cores",
        "A dança dos animais",
        "Contando estrelas com os amigos",
        "O passeio do patinho",
        "Hora de guardar os brinquedos",
        "A aventura no parque",
    ]
    topic = topics[current.timetuple().tm_yday % len(topics)]
    now = current.isoformat()
    video_id = str(uuid4())
    job = await store.db.insert("hermes_jobs", {"job_type": "video_generation", "status": "pending", "attempts": 0, "max_attempts": 3, "payload": {"video_id": video_id, "topic": topic, "aspect_ratio": "16:9", "target_duration_seconds": 60, "action": "generate_and_upload_private", "content_mode": "kids"}, "idempotency_key": key, "created_at": now, "updated_at": now})
    try:
        await store.db.insert("hermes_video_assets", {"id": video_id, "job_id": job["id"], "topic": topic, "idempotency_key": key, "aspect_ratio": "16:9", "target_duration_seconds": 60, "status": "queued", "privacy_status": "private", "approval_status": "pending", "script": {}, "audit_report": {}, "created_at": now, "updated_at": now})
        await queue.enqueue_video(str(job["id"]))
        logger.info("daily kids video queued automatically video=%s job=%s topic=%s", video_id, job["id"], topic)
        return True
    except Exception:
        logger.exception("daily kids video enqueue/persistence failed video=%s", video_id)
        await store.update_job(str(job["id"]), "failed", error_message="Falha ao registrar a produção audiovisual diária.")
        raise

async def recover_pending(store: PersistentStore, queue: JobQueue) -> None:
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    stale_before = now - timedelta(seconds=75)
    recovered = 0
    # Query each durable state explicitly. The asyncpg adapter's generic
    # unfiltered list can omit rows under the current connection pool, while
    # simple equality filters are stable on both Postgres and REST backends.
    jobs = []
    for job_status in ("pending", "retrying", "running"):
        jobs.extend(await store.db.select(
            "hermes_jobs",
            params={"select": "*", "status": f"eq.{job_status}"},
        ))
    logger.info(
        "recovery scan candidates total=%s pending=%s retrying=%s running=%s",
        len(jobs),
        sum(1 for item in jobs if item.get("status") == "pending"),
        sum(1 for item in jobs if item.get("status") == "retrying"),
        sum(1 for item in jobs if item.get("status") == "running"),
    )
    for job in jobs:
        status = job.get("status")
        if status not in {"pending", "retrying", "running"}:
            continue
        updated = job.get("updated_at")
        try:
            last_update = datetime.fromisoformat(str(updated).replace("Z", "+00:00")) if updated else datetime.min.replace(tzinfo=timezone.utc)
            if last_update.tzinfo is None:
                last_update = last_update.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            last_update = datetime.min.replace(tzinfo=timezone.utc)
        if last_update >= stale_before:
            continue

        job_id = str(job["id"])
        is_agent = job.get("job_type") == "agent_run"
        await queue.remove_processing(job_id, agent=is_agent)
        if status == "running":
            await store.update_job(job_id, "retrying", error_message="recovered after stale worker lease (>75s)")
        # Refresh the durable lease before enqueueing so each recovery scan
        # cannot enqueue the same pending job again every few seconds.
        await store.update_job(job_id, "pending", error_message=job.get("error_message"))
        if job["job_type"] == "video_generation":
            await queue.enqueue_video(job_id)
            recovered += 1
        elif job["job_type"] == "product_generation":
            payload = job.get("payload") or {}
            if payload.get("priority") is True:
                await queue.enqueue_priority(job_id)
            else:
                await queue.enqueue(job_id)
            recovered += 1
        elif is_agent:
            await queue.enqueue_agent(job_id)
            recovered += 1

    try:
        depths = await queue.depths()
    except Exception:
        depths = {"product": "unknown", "video": "unknown", "agent": "unknown"}
    logger.info("job recovery scan complete recovered=%s queue_depths=%s", recovered, depths)


async def enqueue_ready_video_uploads(store: PersistentStore, queue: JobQueue) -> int:
    """Enqueue private uploads without relying on the browser being open."""
    connections = await store.db.select(
        "hermes_youtube_connections",
        params={"select": "google_email", "status": "eq.connected", "limit": "1"},
    )
    if not connections:
        return 0

    ready = await store.db.select(
        "hermes_video_assets",
        params={
            "select": "id,status,youtube_video_id,script,audit_report",
            "status": "eq.ready_for_review",
            "order": "created_at.asc",
            "limit": "20",
        },
    )
    enqueued = 0
    for asset in ready:
        video_id = str(asset.get("id") or "")
        gate = (asset.get("audit_report") or {}).get("publication_gate") or {}
        if not video_id or asset.get("youtube_video_id") or not asset.get("script"):
            continue
        if gate.get("human_approved") is not True or gate.get("approved") is not True:
            continue

        now = datetime.now(timezone.utc).isoformat()
        job_key = f"video-upload:{video_id}"
        payload = {
            "video_id": video_id,
            "action": "upload_private",
            "aspect_ratio": "16:9",
        }
        existing = await store.db.select(
            "hermes_jobs",
            params={"select": "*", "idempotency_key": f"eq.{job_key}", "limit": "1"},
        )
        if existing and existing[0].get("status") in {"running", "retrying"}:
            continue
        if existing and existing[0].get("status") == "pending":
            job = await store.db.update(
                "hermes_jobs",
                {"payload": payload, "updated_at": now},
                where={"id": f"eq.{existing[0]['id']}"},
            )
        elif existing:
            job = await store.db.update(
                "hermes_jobs",
                {
                    "status": "pending",
                    "attempts": 0,
                    "error_message": None,
                    "payload": payload,
                    "updated_at": now,
                },
                where={"id": f"eq.{existing[0]['id']}"},
            )
        else:
            job = await store.db.insert(
                "hermes_jobs",
                {
                    "job_type": "video_generation",
                    "status": "pending",
                    "attempts": 0,
                    "max_attempts": 3,
                    "payload": payload,
                    "idempotency_key": job_key,
                    "created_at": now,
                    "updated_at": now,
                },
            )

        await store.db.update(
            "hermes_video_assets",
            {"status": "queued", "error_message": None, "updated_at": now},
            where={"id": f"eq.{video_id}"},
        )
        try:
            await queue.enqueue_video(str(job["id"]))
            enqueued += 1
            logger.info("automatic private YouTube upload enqueued video=%s job=%s", video_id, job["id"])
        except Exception:
            # The durable pending row is recovered by recover_pending on the next scan.
            logger.exception("automatic YouTube upload persisted but queue push failed video=%s", video_id)
    return enqueued


async def _job_heartbeat(store: PersistentStore, job_id: str, stop: asyncio.Event) -> None:
    """Refresh a running job lease every 30 seconds independently of its long task."""
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=30)
        except asyncio.TimeoutError:
            try:
                await store.touch_job(job_id)
                await store.record_worker_health("ok", f"worker active job={job_id}")
            except Exception:
                logger.exception("job heartbeat failed job=%s", job_id)


async def _run_job_with_lease(store: PersistentStore, queue: JobQueue, job_id: str, *, agent: bool, video: bool = False) -> None:
    stop = asyncio.Event()
    heartbeat = asyncio.create_task(_job_heartbeat(store, job_id, stop))
    try:
        if agent:
            await process_agent(job_id, store, get_settings(), queue)
        elif video:
            await process_video(job_id, store, queue)
        else:
            await process_product(job_id, store, queue)
    finally:
        stop.set()
        heartbeat.cancel()
        await asyncio.gather(heartbeat, return_exceptions=True)
        try:
            job = await store.get_job(job_id)
            if job and job.get("status") == "failed":
                try:
                    await store.db.insert("hermes_jobs_dead_letter", {
                        "job_id": job_id,
                        "job_type": job.get("job_type") or ("agent_run" if agent else "product_generation"),
                        "payload": job.get("payload") or {},
                        "attempts": int(job.get("attempts") or 0),
                        "error_message": str(job.get("error_message") or "max_attempts_exceeded")[:1000],
                    })
                except Exception as exc:
                    if "duplicate" not in str(exc).lower() and "unique" not in str(exc).lower() and "23505" not in str(exc):
                        logger.exception("persistent dead-letter write failed job=%s", job_id)
                await queue.dead_letter(job_id, agent=agent, reason=job.get("error_message") or "max_attempts_exceeded")
            else:
                await queue.ack(job_id, agent=agent)
        except Exception:
            logger.exception("failed to acknowledge/dead-letter job=%s", job_id)


async def _maintain_worker_lease(redis, lock_token: str, parent_task: asyncio.Task) -> None:
    """Keep one worker leader across overlapping Render deploy instances."""
    renew_script = (
        "if redis.call('get', KEYS[1]) == ARGV[1] "
        "then return redis.call('expire', KEYS[1], ARGV[2]) "
        "else return 0 end"
    )
    while True:
        await asyncio.sleep(WORKER_LOCK_RENEW_SECONDS)
        try:
            renewed = await redis.eval(
                renew_script,
                1,
                WORKER_LOCK_KEY,
                lock_token,
                str(WORKER_LOCK_TTL_SECONDS),
            )
            if int(renewed or 0) != 1:
                logger.error("worker leader lease lost; stopping this instance")
                parent_task.cancel()
                return
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("worker leader lease renewal failed; stopping this instance")
            parent_task.cancel()
            return


async def run(queue_instance: JobQueue | None = None) -> None:
    settings = get_settings()
    store = PersistentStore(SupabaseREST(settings))
    owns_queue = queue_instance is None
    queue = queue_instance or JobQueue(settings.redis_url)
    await queue.ensure_available()
    lock_token = f"{os.getenv('RENDER_INSTANCE_ID') or os.getenv('HOSTNAME') or 'hermes-worker'}:{uuid4()}"
    while True:
        try:
            acquired = await queue.redis.set(
                WORKER_LOCK_KEY,
                lock_token,
                nx=True,
                ex=WORKER_LOCK_TTL_SECONDS,
            )
        except asyncio.CancelledError:
            if owns_queue:
                await queue.close()
            await store.db.close()
            raise
        except Exception:
            logger.exception("worker leader lock unavailable; retrying without processing jobs")
            await asyncio.sleep(10)
            continue
        if acquired:
            break
        logger.info("worker standby: another Render instance owns the worker lease")
        await asyncio.sleep(10)
    parent_task = asyncio.current_task()
    lease_task = asyncio.create_task(_maintain_worker_lease(queue.redis, lock_token, parent_task))
    supabase_host = (settings.supabase_url or "").split("//")[-1].split("/")[0] or "unset"
    logger.info("Hermes Pro worker started; autonomous=%s; queue_backend=%s; db_backend=%s; supabase_host=%s", settings.autonomy_enabled, queue.backend, store.db.backend, supabase_host)
    loop = asyncio.get_running_loop()
    last_autonomy_tick = 0.0
    last_supervision_tick = 0.0
    last_heartbeat = 0.0
    last_memory_cleanup = loop.time()
    last_recovery = loop.time()
    last_video_upload_scan = loop.time() - 60
    last_video_bootstrap = 0.0
    last_recovery_probe_tick = loop.time() - 86400
    last_database_probe = 0.0
    database_ready = False
    try:
        while True:
            now = loop.time()
            if now - last_database_probe >= 60:
                try:
                    database_ready = await store.db.health()
                    if database_ready:
                        await asyncio.wait_for(recover_pending(store, queue), timeout=60)
                        depths = await queue.depths()
                        await store.record_worker_health(
                            "ok",
                            f"worker active; queue_backend={queue.backend}; product_queue={depths['product']}; agent_queue={depths['agent']}",
                        )
                        last_heartbeat = loop.time()
                        last_recovery = loop.time()
                        logger.info("database available; durable jobs recovered")
                    else:
                        logger.warning("worker paused: Supabase data path unavailable; retrying database probe in 60 seconds")
                except asyncio.CancelledError:
                    raise
                except Exception:
                    database_ready = False
                    logger.exception("worker database probe or recovery failed; retrying in 60 seconds")
                last_database_probe = loop.time()
            if not database_ready:
                await asyncio.sleep(5)
                continue
            if now - last_recovery_probe_tick >= 86400:
                try:
                    outcome = await recovery_probe_tick(store, queue)
                    logger.info("deterministic recovery probe: %s", outcome)
                except Exception:
                    logger.exception("deterministic recovery probe could not be queued; worker will continue")
                last_recovery_probe_tick = loop.time()
            if now - last_memory_cleanup >= 60:
                _release_worker_memory("periodic")
                last_memory_cleanup = loop.time()
            if settings.autonomy_enabled and now - last_autonomy_tick >= settings.autonomy_interval_seconds:
                try:
                    logger.info("autonomy tick starting")
                    outcome = await asyncio.wait_for(autonomy_tick(settings, store, queue), timeout=90)
                    logger.info("autonomy tick: %s", outcome)
                except Exception:
                    logger.exception("autonomy tick failed; worker will continue")
                last_autonomy_tick = loop.time()
            if settings.autonomy_enabled and now - last_supervision_tick >= settings.autonomy_agent_interval_seconds:
                try:
                    outcome = await asyncio.wait_for(supervision_tick(settings, store, queue), timeout=90)
                    logger.info("autonomous chief supervision: %s", outcome)
                except Exception:
                    logger.exception("autonomous chief supervision failed; worker will continue")
                last_supervision_tick = loop.time()
            if now - last_heartbeat >= 30:
                try:
                    await queue.redis.ping()
                    depths = await queue.depths()
                    await store.record_worker_health(
                        "ok",
                        f"worker loop alive; queue_backend={queue.backend}; product_queue={depths['product']}; agent_queue={depths['agent']}",
                    )
                except Exception as exc:
                    logger.exception("worker heartbeat failed")
                    try:
                        await store.record_worker_health("error", "worker heartbeat failed: " + str(exc)[:350])
                    except Exception:
                        logger.exception("could not persist worker heartbeat failure")
                last_heartbeat = loop.time()
            if now - last_recovery >= RECOVERY_INTERVAL_SECONDS:
                try:
                    await recover_pending(store, queue)
                except Exception:
                    logger.exception("job recovery scan failed; worker will continue")
                last_recovery = loop.time()
            if now - last_video_bootstrap >= 60:
                try:
                    await asyncio.wait_for(ensure_initial_kids_video(store, queue), timeout=30)
                except Exception:
                    logger.exception("initial kids video bootstrap failed; will retry")
                last_video_bootstrap = loop.time()
            if now - last_video_upload_scan >= 60:
                try:
                    queued_uploads = await asyncio.wait_for(
                        enqueue_ready_video_uploads(store, queue),
                        timeout=20,
                    )
                    if queued_uploads:
                        logger.info("automatic private YouTube uploads queued=%s", queued_uploads)
                except Exception:
                    logger.exception("automatic private YouTube upload scan failed; will retry")
                last_video_upload_scan = loop.time()
            agent_job_id = await queue.dequeue_agent(timeout=1)
            if agent_job_id:
                logger.info("dequeued agent job=%s", agent_job_id)
                try:
                    await _run_job_with_lease(store, queue, agent_job_id, agent=True)
                finally:
                    _release_worker_memory("agent")
                continue
            video_job_id = await queue.dequeue_video(timeout=1)
            if video_job_id:
                logger.info("dequeued video job=%s", video_job_id)
                try:
                    await _run_job_with_lease(store, queue, video_job_id, agent=False, video=True)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("video queue dispatch failed job=%s; acknowledging malformed or unrecoverable item", video_job_id)
                    try:
                        await queue.ack(video_job_id, agent=False)
                    except Exception:
                        logger.exception("could not acknowledge failed video queue item job=%s", video_job_id)
                finally:
                    _release_worker_memory("video")
                continue
            job_id = await queue.dequeue(timeout=5)
            if job_id:
                logger.info("dequeued product job=%s", job_id)
                try:
                    await _run_job_with_lease(store, queue, job_id, agent=False, video=False)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("product queue dispatch failed job=%s", job_id)
                    try:
                        await queue.ack(job_id, agent=False)
                    except Exception:
                        logger.exception("could not acknowledge failed product queue item job=%s", job_id)
                finally:
                    _release_worker_memory("product")
    finally:
        lease_task.cancel()
        await asyncio.gather(lease_task, return_exceptions=True)
        try:
            await queue.redis.eval(
                "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end",
                1,
                WORKER_LOCK_KEY,
                lock_token,
            )
        except Exception:
            logger.exception("could not release worker leader lease")
        if owns_queue:
            await queue.close()
        await store.db.close()

if __name__ == "__main__":
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        logger.info("Hermes Pro worker stopped")
