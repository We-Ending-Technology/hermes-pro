import asyncio
import json
import logging
import hmac
from typing import Any
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4


from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware

from .ai_gateway.factory import build_ai_gateway
from .agents.diagnostic import DiagnosticAgent
from .agents.registry import AgentRegistry
from .agents.orchestrator import SPECIALISTS
from .agents.specialist import ChiefAgent, SpecialistAgent
from .api_commercial import router as commercial_router
from .api_kiwify import router as kiwify_api_router, client as kiwify_api_client
from .api_youtube import router as youtube_router, db as youtube_db
from .api_videos import router as videos_router, configure_video_api
from .api_kaggle import router as kaggle_router, configure_kaggle_api
from .core.config import get_settings
from .db.supabase import SupabaseREST, SupabaseError
from .queue import JobQueue
from .schemas import *
from .schemas_ext import KiwifyPublicationRequest, ProductUpdateRequest, is_kiwify_publishable_product
from .services.analytics import analytics_service
from .services.ai_budget import get_ai_budget_status
from .services.autonomy import AutonomyService
from .services.integrations import integration_service
from .services.market_radar import validate_and_record_niche
from .services.persistence import PersistentStore
from .services.quality import quality_service
from .services.radar import radar_service
from .services.sales import SalesService
from .services.storage import SupabaseStorage
from .services.ebook_validation import validate_ebook
from .api_covers import router as covers_router
from .services.ebook_delivery import router as ebook_delivery_router, set_kiwify_webhook_ready

logger = logging.getLogger("hermes.api")
settings = get_settings()
ai_gateway = build_ai_gateway(settings)
registry = AgentRegistry()
db = SupabaseREST(settings)
store = PersistentStore(db)
sales_service = SalesService(db)
queue = JobQueue(settings.redis_url)
configure_video_api(db, queue)
configure_kaggle_api(db)
autonomy = AutonomyService(settings, store)


async def _require_ai_budget() -> dict[str, Any]:
    budget = await get_ai_budget_status(store.db)
    if not budget["allowed"]:
        raise HTTPException(status_code=402, detail=budget)
    return budget


async def _run_embedded_worker() -> None:
    """Run the queue consumer inside the free API service when no paid worker exists."""
    from worker.main import run as run_worker

    while True:
        try:
            await run_worker(queue_instance=queue)
            logger.warning("embedded worker exited; retrying in 60 seconds")
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("embedded worker stopped unexpectedly; retrying in 60 seconds")
        await asyncio.sleep(60)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await queue.ensure_available()
    logger.info("job queue backend=%s", queue.backend)
    registry.register(DiagnosticAgent(ai_gateway))
    registry.register(ChiefAgent(settings))
    for agent_name, instructions in SPECIALISTS:
        registry.register(SpecialistAgent(agent_name, instructions, ai_gateway))

    # Ensure the signed Kiwify sales webhook is registered before buyers are
    # redirected to the protected delivery page. ensure_sales_webhook checks
    # for the existing callback first, so restarts do not create duplicates.
    callback_url = f"{str(settings.hermes_public_api_url or '').rstrip('/')}/api/v1/webhooks/kiwify"
    if kiwify_api_client.configured and kiwify_api_client.webhook_token and callback_url.startswith("https://"):
        try:
            webhook_setup = await kiwify_api_client.ensure_sales_webhook(callback_url)
            webhook = webhook_setup.get("webhook") or {}
            triggers = set(webhook.get("triggers") or [])
            required_triggers = {"compra_aprovada", "compra_reembolsada", "chargeback"}
            ready = required_triggers.issubset(triggers)
            set_kiwify_webhook_ready(ready)
            logger.info(
                "Kiwify sales webhook verified created=%s id=%s delivery_ready=%s triggers=%s",
                webhook_setup.get("created"),
                webhook.get("id"),
                ready,
                sorted(triggers),
            )
            if not ready:
                logger.error("Kiwify webhook is missing approval/refund/chargeback triggers; protected delivery remains closed")
        except Exception:
            set_kiwify_webhook_ready(False)
            logger.exception("Kiwify sales webhook could not be verified or registered; delivery must remain unpublished")
    else:
        set_kiwify_webhook_ready(False)
        logger.warning("Kiwify sales webhook not configured: API credentials or signing token missing")

    worker_task = None
    sentinel_task = None
    if settings.embedded_worker_enabled:
        worker_task = asyncio.create_task(_run_embedded_worker(), name="hermes-embedded-worker")
        logger.info("embedded worker enabled")
    if settings.sentinel_enabled:
        from .services.sentinel import run_sentinel
        sentinel_task = asyncio.create_task(
            run_sentinel(settings, store, queue, settings.sentinel_interval_seconds),
            name="hermes-sentinel",
        )
        logger.info("Hermes Sentinel enabled")
    try:
        yield
    finally:
        for task in (sentinel_task, worker_task):
            if task is not None:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        await queue.close()
        await db.close()
        await youtube_db.close()


app = FastAPI(title=settings.app_name, version="0.5.0", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None, telemetry={"tracing": False, "metrics": False, "logs": False, "operation_spans": False})

@app.exception_handler(SupabaseError)
async def handle_supabase_unavailable(request: Request, exc: SupabaseError):
    logger.warning("Supabase dependency failed path=%s error=%s", request.url.path, str(exc)[:300])
    return JSONResponse(
        status_code=503,
        content={"detail": "Banco de dados temporariamente indisponível; a operação não foi concluída."},
    )



@app.middleware("http")
async def require_private_api_key(request: Request, call_next):
    # Browser UI remains passwordless. Only the Vercel server-side proxy holds this key.
    public_paths = {
        "/", "/health", "/ready", "/ready-v2", "/time",
        "/api/v1/webhooks/hotmart",
        "/api/v1/webhooks/kiwify",
        "/api/v1/webhooks/kiwify/test",
        "/api/v1/webhooks/shopify",
        "/api/youtube/oauth/start",
        "/api/youtube/oauth/callback",
    }
    if request.method == "OPTIONS" or request.url.path in public_paths or request.url.path.startswith("/entrega/") or request.url.path.startswith("/api/v1/kaggle/"):
        return await call_next(request)
    expected = settings.hermes_api_proxy_secret or ""
    supplied = request.headers.get("X-Hermes-API-Key", "")
    if not expected:
        return JSONResponse({"detail": "Private API access is not configured."}, status_code=503)
    if not hmac.compare_digest(supplied, expected):
        return JSONResponse({"detail": "Acesso privado: chave inválida ou ausente."}, status_code=401)
    return await call_next(request)


app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_origin_regex=r"https://(hermes-pro-command-center\.onrender\.com|[a-zA-Z0-9-]+\.vercel\.app)$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
# The Command Center is intentionally passwordless as requested.
# Keep provider webhooks protected by their own signature validation.


app.include_router(commercial_router)
app.include_router(kiwify_api_router)
app.include_router(youtube_router)
app.include_router(videos_router)
app.include_router(kaggle_router)
app.include_router(covers_router)
app.include_router(ebook_delivery_router)


async def product_response(row: dict) -> ProductResponse:
    metadata = dict(row.get("metadata") or {})
    artifact_paths = metadata.get("artifact_paths") or {}
    expires_at_value = metadata.get("artifact_urls_expires_at")
    expires_at = None
    if expires_at_value:
        try:
            expires_at = datetime.fromisoformat(str(expires_at_value).replace("Z", "+00:00"))
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
        except ValueError:
            expires_at = None

    now = datetime.now(timezone.utc)
    refreshable_status = row.get("status") not in {"paused", "failed", "cancelled", "archived"}
    if refreshable_status and artifact_paths and (expires_at is None or expires_at <= now + timedelta(days=1)):
        refreshed_artifacts = dict(metadata.get("artifacts") or {})
        refreshed_any = False
        for kind, locator in artifact_paths.items():
            if not isinstance(locator, dict) or not locator.get("bucket") or not locator.get("path"):
                continue
            try:
                storage = SupabaseStorage(settings, bucket=str(locator["bucket"]))
                refreshed_artifacts[str(kind)] = await storage.create_signed_url(str(locator["path"]), expires_in=604800)
                refreshed_any = True
            except Exception:
                logger.exception("could not refresh private artifact URL product=%s kind=%s", row.get("id"), kind)
        if refreshed_any:
            metadata["artifacts"] = refreshed_artifacts
            metadata["artifact_urls_expires_at"] = (now + timedelta(days=7)).isoformat()
            try:
                row = await store.update_product(str(row["id"]), metadata=metadata)
                metadata = dict(row.get("metadata") or metadata)
            except Exception:
                logger.exception("could not persist refreshed artifact URLs product=%s", row.get("id"))

    metadata["job_id"] = row.get("job_id")
    metadata["paused"] = bool(row.get("paused", False))
    return ProductResponse(id=str(row["id"]), topic=row["topic"], title=row.get("title"), status=row["status"], current_stage=row["current_stage"], stages=list(__import__("backend.app.product_factory", fromlist=["PIPELINE_STAGES"]).PIPELINE_STAGES), metadata=metadata, created_at=row["created_at"])


def job_response(row: dict) -> JobResponse:
    return JobResponse(id=str(row["id"]), job_type=row["job_type"], status=row["status"], attempts=row["attempts"], max_attempts=row["max_attempts"], error_message=row.get("error_message"), payload=row.get("payload") or {}, created_at=row["created_at"])


@app.get("/")
async def root(): return {"status":"ok","service":"hermes-pro-api","version":"0.5.0"}

@app.get("/time")
async def server_time():
    """Expose authoritative UTC time; clients render it in America/Sao_Paulo."""
    return {"utc": datetime.now(timezone.utc).isoformat(), "timezone": "America/Sao_Paulo"}


@app.get("/ready-v2")
async def readiness_v2():
    """Uncached, explicit readiness for the current API, database, queue and AI configuration."""
    try:
        database_ready = bool(await db.health())
    except Exception:
        logger.warning("readiness-v2 database probe failed", exc_info=True)
        database_ready = False
    try:
        queue_ready = bool(await queue.redis.ping())
    except Exception:
        queue_ready = False
    provider = (settings.ai_provider or "stub").strip().lower()
    ai_ready = (
        provider == "gemini" and bool(settings.gemini_api_key)
    ) or (
        provider == "openai" and bool(settings.openai_api_key)
    )
    checks = {
        "api": "ok",
        "database": "ok" if database_ready else "error",
        "queue": "ok" if queue_ready else "error",
        "queue_backend": queue.backend,
        "ai": "ok" if ai_ready else "not_configured",
        "ai_provider": provider,
        "embedded_worker_enabled": settings.embedded_worker_enabled,
    }
    ready = database_ready and queue_ready and ai_ready
    body = {
        "status": "ready" if ready else "degraded",
        "service": "hermes-pro-api",
        "checks": checks,
    }
    return body if ready else JSONResponse(status_code=503, content=body)

@app.get("/health", response_model=HealthResponse)
async def health(): return HealthResponse(status="ok", service="hermes-pro-api", environment=settings.app_env)


@app.get("/ready")
async def readiness():
    """Readiness probe: confirm the API process and its Supabase data path are usable."""
    try:
        database_ready = await db.health()
    except Exception:
        logger.exception("readiness database probe raised an unexpected exception")
        database_ready = False

    checked_at = datetime.now().astimezone().isoformat()
    if not database_ready:
        return JSONResponse(
            status_code=503,
            content={
                "status": "not_ready",
                "service": "hermes-pro-api",
                "checks": {"api": "ok", "database": "error"},
                "checked_at": checked_at,
            },
        )
    return {
        "status": "ready",
        "service": "hermes-pro-api",
        "checks": {"api": "ok", "database": "ok"},
        "checked_at": checked_at,
    }




@app.get("/api/v1/ops/queue-reconcile")
async def reconcile_paused_queue_entries():
    """Remove only processing entries whose durable job is explicitly paused or terminal."""
    keys = {
        "processing": "hermes:jobs:processing",
        "agent_processing": "hermes:jobs:agent_processing",
    }
    removed = []
    for label, redis_key in keys.items():
        raw_items = await queue.redis.lrange(redis_key, 0, -1)
        for raw in raw_items:
            try:
                item = json.loads(raw)
            except (TypeError, ValueError):
                continue
            job_id = item.get("job_id") if isinstance(item, dict) else None
            if not job_id:
                continue
            durable = await store.get_job(str(job_id))
            status = durable.get("status") if durable else "missing"
            if status not in {"paused", "failed", "completed", "cancelled"}:
                continue
            removed_count = await queue.redis.lrem(redis_key, 0, raw)
            if removed_count:
                removed.append({
                    "queue": label,
                    "job_id": str(job_id),
                    "durable_status": status,
                    "removed_entries": int(removed_count),
                })
    return {"removed": removed, "depths_after": await queue.depths()}

@app.get("/api/v1/ops/queue-inspection")
async def inspect_queue_state():
    """Read-only inspection of queue processing/dead-letter entries and durable job state."""
    keys = {
        "processing": "hermes:jobs:processing",
        "agent_processing": "hermes:jobs:agent_processing",
        "dead_letter": "hermes:jobs:dead_letter",
        "agent_dead_letter": "hermes:jobs:agent_dead_letter",
    }
    snapshot = {"depths": await queue.depths(), "entries": {}}
    for label, redis_key in keys.items():
        raw_items = await queue.redis.lrange(redis_key, 0, -1)
        entries = []
        for raw in raw_items:
            try:
                item = json.loads(raw)
            except (TypeError, ValueError):
                item = {"raw": str(raw)[:300]}
            job_id = item.get("job_id") if isinstance(item, dict) else None
            durable = await store.get_job(str(job_id)) if job_id else None
            entries.append({
                **(item if isinstance(item, dict) else {"value": item}),
                "durable_status": durable.get("status") if durable else "missing",
                "durable_job_type": durable.get("job_type") if durable else None,
            })
        snapshot["entries"][label] = entries
    return snapshot

@app.get("/api/v1/agents")
async def list_agents(): return {"agents": registry.names()}


@app.get("/api/v1/agents/status")
async def agents_status():
    provider = settings.ai_provider.strip().lower()
    if provider == "gemini":
        ai_ready = bool(settings.gemini_api_key or settings.ai_api_key)
    elif provider == "openai":
        ai_ready = bool(settings.openai_api_key)
    elif provider == "groq":
        ai_ready = bool(settings.groq_api_key)
    else:
        ai_ready = False

    fallback = settings.ai_fallback_provider.strip().lower()
    fallback_ready = (
        (fallback == "gemini" and bool(settings.gemini_api_key or settings.ai_api_key))
        or (fallback == "openai" and bool(settings.openai_api_key))
        or (fallback == "groq" and bool(settings.groq_api_key))
    )
    ai_ready = ai_ready or fallback_ready

    provider_degraded = False
    provider_last_error = None
    try:
        recent_jobs = await store.db.select(
            "hermes_jobs",
            params={"select": "status,error_message,updated_at,job_type", "or": "(status.eq.failed,status.eq.retrying)", "order": "updated_at.desc", "limit": "10"},
        )
        for failed_job in recent_jobs:
            error_text = str(failed_job.get("error_message") or "")
            lowered = error_text.casefold()
            provider_error = any(marker in lowered for marker in ("429", "500", "502", "503", "504", "quota", "rate limit", "resource exhausted", "timed out", "connection error"))
            if not provider_error:
                continue
            try:
                failed_at = datetime.fromisoformat(str(failed_job.get("updated_at")).replace("Z", "+00:00"))
                if failed_at.tzinfo is None:
                    failed_at = failed_at.replace(tzinfo=timezone.utc)
                age = (datetime.now(timezone.utc) - failed_at.astimezone(timezone.utc)).total_seconds()
            except (TypeError, ValueError):
                continue
            if 0 <= age <= 3600:
                provider_degraded = True
                provider_last_error = error_text[:300]
                break
    except Exception:
        logger.exception("could not inspect recent AI provider failures")

    try:
        redis_ready = bool(await queue.redis.ping())
    except Exception:
        redis_ready = False

    worker_row = None
    try:
        rows = await store.db.select(
            "hermes_system_health",
            params={"select": "status,message,checked_at", "component": "eq.worker", "limit": "1"},
        )
        worker_row = rows[0] if rows else None
    except Exception:
        worker_row = None

    worker_age_seconds = None
    if worker_row and worker_row.get("checked_at"):
        try:
            checked_at = datetime.fromisoformat(str(worker_row["checked_at"]).replace("Z", "+00:00"))
            worker_age_seconds = max(0, (datetime.now(timezone.utc) - checked_at).total_seconds())
        except (TypeError, ValueError):
            worker_age_seconds = None
    worker_ready = bool(
        settings.embedded_worker_enabled
        and worker_row
        and worker_row.get("status") == "ok"
        and worker_age_seconds is not None
        and worker_age_seconds <= 180
    )
    # Do not enqueue AI work when the persisted operator budget is zero or unknown.
    budget_status = await get_ai_budget_status(store.db)
    dispatch_ready = ai_ready and redis_ready and worker_ready and budget_status["allowed"]
    ready = dispatch_ready and not provider_degraded
    if not budget_status["allowed"]:
        chief_status = "blocked_ai_budget"
    elif not ai_ready:
        chief_status = "blocked_ai_provider_not_configured"
    elif provider_degraded:
        chief_status = "blocked_ai_provider_recent_error"
    elif not redis_ready:
        chief_status = "blocked_redis_unavailable"
    elif not worker_ready:
        chief_status = "blocked_worker_heartbeat_missing_or_stale"
    else:
        chief_status = "ready"

    return {
        "chief": chief_status,
        "dispatch_ready": dispatch_ready,
        "agents": [
            {"name": "Hermes Chefe", "role": "orchestrator", "status": "ready" if ready else "blocked"},
            {"name": "Hermes Radar", "role": "market_research", "status": "ready" if ready else "blocked"},
            {"name": "Hermes Factory", "role": "product_creation", "status": "ready" if ready else "blocked"},
            {"name": "Hermes Dev", "role": "engineering", "status": "ready" if ready else "blocked"},
            {"name": "Hermes Analyst", "role": "data_analysis", "status": "ready" if ready else "blocked"},
            {"name": "Hermes Designer", "role": "editorial_design", "status": "ready" if ready else "blocked"},
            {"name": "Hermes Capas", "role": "ebook_cover_generation", "status": "ready" if ready else "blocked"},
            {"name": "Hermes Auditor", "role": "quality_and_security_audit", "status": "ready" if ready else "blocked"},
            {"name": "Hermes Executor", "role": "task_execution", "status": "ready" if ready else "blocked"},
            {"name": "Hermes Comercial", "role": "commercial_operations", "status": "ready" if ready else "blocked"},
            {"name": "Hermes Rentabilidade", "role": "profitability", "status": "ready" if ready else "blocked"},
            {"name": "Hermes Sentinel", "role": "monitoring_and_recovery", "status": "ready" if ready else "blocked"},
        ],
        "ai_provider": provider,
        "ai_ready": ai_ready,
        "ai_fallback_provider": fallback or None,
        "ai_fallback_ready": fallback_ready,
        "ai_provider_status": "degraded" if provider_degraded else ("ready" if ai_ready else "missing"),
        "ai_provider_last_error": provider_last_error,
        "ai_budget": budget_status,
        "queue_status": "ready" if redis_ready else "unavailable",
        "worker_status": "ready" if worker_ready else "unavailable",
        "worker_last_seen_at": worker_row.get("checked_at") if worker_row else None,
        "worker_age_seconds": round(worker_age_seconds) if worker_age_seconds is not None else None,
        "autonomy_enabled": settings.autonomy_enabled,
        "embedded_worker_enabled": settings.embedded_worker_enabled,
        "supervision_interval_seconds": settings.autonomy_agent_interval_seconds,
    }

@app.get("/api/v1/agents/runs")
async def agent_runs():
    return {"runs": await store.list_agent_runs()}


@app.post("/api/v1/agents/dispatch")
async def dispatch_agent(request: AgentRunRequest):
    prompt = str(request.input.get("prompt", "")).strip()
    if len(prompt) < 8:
        raise HTTPException(status_code=422, detail="A tarefa precisa ter pelo menos 8 caracteres.")
    health = await agents_status()
    if not health.get("dispatch_ready", health["chief"] == "ready"):
        raise HTTPException(status_code=503, detail={"message": "Hermes Chefe sem dependências essenciais; tarefa não foi enfileirada.", "checks": health})
    try:
        job = await autonomy.create_job(
            "Execute esta tarefa pelo time Hermes e entregue evidências e recomendações: " + prompt,
            source="api",
        )
        await queue.enqueue_agent(str(job["id"]))
    except Exception as exc:
        logger.exception("failed to dispatch Hermes Chief task")
        raise HTTPException(status_code=503, detail="Não foi possível persistir/enfileirar a tarefa.") from exc
    return {"run_id": str(job["id"]), "agent": "Hermes Chefe", "status": "queued", "output": {}}


@app.post("/api/v1/agents/run", response_model=AgentRunResponse)
async def run_agent(request: AgentRunRequest):
    await _require_ai_budget()
    try: agent = registry.get(request.agent)
    except KeyError as exc: raise HTTPException(status_code=404, detail=str(exc)) from exc
    output = await agent.run(request.input)
    return AgentRunResponse(run_id=str(uuid4()), agent=request.agent, status="completed", output=output)


@app.post("/api/v1/chat", response_model=ChatResponse)
async def chat(request: ChatRequest):
    # Local greetings confirm the connection without consuming AI credits.
    last_user_message = request.message.strip()
    for line in reversed(request.message.splitlines()):
        candidate = line.strip()
        if candidate.casefold().startswith(("usuário:", "usuario:")):
            last_user_message = candidate.split(":", 1)[1].strip()
            break
    normalized_message = last_user_message.casefold().strip()
    greeting = normalized_message.strip(" !?.,;:")
    asks_today = any(term in normalized_message for term in (
        "que dia é hoje", "que dia e hoje", "qual é a data de hoje",
        "qual e a data de hoje", "data de hoje", "hoje é que dia",
        "hoje e que dia", "qual a data", "dia de hoje",
    ))
    asks_time = any(term in normalized_message for term in (
        "que horas são", "que horas sao", "qual o horário", "qual o horario",
        "horas agora", "hora agora",
    ))

    if asks_today or asks_time:
        from zoneinfo import ZoneInfo
        local_now = datetime.now(ZoneInfo("America/Sao_Paulo"))
        weekdays = (
            "segunda-feira", "terça-feira", "quarta-feira", "quinta-feira",
            "sexta-feira", "sábado", "domingo",
        )
        months = (
            "janeiro", "fevereiro", "março", "abril", "maio", "junho",
            "julho", "agosto", "setembro", "outubro", "novembro", "dezembro",
        )
        date_text = (
            f"{weekdays[local_now.weekday()]}, {local_now.day} de "
            f"{months[local_now.month - 1]} de {local_now.year}"
        )
        parts = []
        if asks_today:
            parts.append(f"Hoje é {date_text}.")
        if asks_time:
            parts.append(f"Agora são {local_now.strftime('%H:%M')} (horário de Brasília).")
        if greeting in {"oi", "olá", "ola", "oi hermes", "olá hermes", "ola hermes", "bom dia", "boa tarde", "boa noite", "e aí", "e ai", "eai"}:
            parts.insert(0, "Oi! Estou aqui.")
        return ChatResponse(
            response=" ".join(parts),
            provider="local",
            model="resposta-sem-custo",
        )

    if greeting in {"oi", "olá", "ola", "oi hermes", "olá hermes", "ola hermes", "bom dia", "boa tarde", "boa noite", "e aí", "e ai", "eai"}:
        return ChatResponse(
            response="Oi! Estou online e conectado ao backend. Posso confirmar o funcionamento em modo local, sem custo. Para respostas generativas completas, o orçamento de IA precisa estar autorizado.",
            provider="local",
            model="resposta-sem-custo",
        )

    await _require_ai_budget()
    now = datetime.now().astimezone()
    temporal_context = now.strftime("%Y-%m-%d %H:%M:%S %Z (weekday=%A)")
    result = await ai_gateway.complete(
        request.message,
        system=(
            "You are Hermes Pro, an operations assistant for digital products. "
            "Be concise, truthful, and never invent sales, integrations, or completed jobs. "
            f"The current server date and time is {temporal_context}. "
            "When asked for the current date or time, use this value and state that it is server time."
        ),
    )
    return ChatResponse(response=result.content, provider=result.provider, model=result.model)


@app.get("/api/v1/integrations", response_model=list[IntegrationStatus])
async def integrations(): return [IntegrationStatus(**item) for item in integration_service.status()]


@app.get("/api/v1/jobs", response_model=list[JobResponse])
async def jobs(): return [job_response(row) for row in await store.list_jobs()]


@app.get("/api/v1/jobs/{job_id}", response_model=JobResponse)
async def get_job(job_id: str):
    row = await store.get_job(job_id)
    if not row: raise HTTPException(status_code=404, detail="job not found")
    return job_response(row)


@app.post("/api/v1/jobs/{job_id}/cancel", response_model=JobResponse)
async def cancel_job(job_id: str):
    job = await store.get_job(job_id)
    if not job: raise HTTPException(status_code=404, detail="job not found")
    if job["status"] in {"completed", "failed", "cancelled"}: return job_response(job)
    updated = await store.update_job(job_id, "cancelled", error_message="cancelled by operator")
    product_id = (job.get("payload") or {}).get("product_id")
    if product_id: await store.update_product(product_id, status="cancelled")
    return job_response(updated)


@app.get("/api/v1/products", response_model=list[ProductResponse])
async def products():
    rows = await store.list_products()
    return [await product_response(row) for row in rows]


@app.post("/api/v1/products", response_model=ProductResponse, status_code=202)
async def create_product(request: ProductCreateRequest):
    await _require_ai_budget()
    try:
        metadata = dict(request.metadata or {})
        # A direct, authenticated request from the private Factory UI is an
        # explicit operator decision to create a draft. Keep market research
        # advisory in this path; never fabricate a positive demand signal.
        manual_market_override = metadata.pop("manual_market_override", False) is True
        if manual_market_override:
            metadata["market_validation"] = {
                "status": "manual_override",
                "source": "operator_request",
                "reason": "Solicitação explícita do operador; demanda de mercado não foi validada.",
                "validated_at": datetime.now(timezone.utc).isoformat(),
            }
        else:
            signals = await db.select(
                "hermes_market_signals",
                params={
                    "select": "id,niche,source,demand_estimated,positive,data_consulted",
                    "niche": "eq." + request.topic.strip(),
                    "positive": "eq.true",
                    "order": "data_consulted.desc",
                    "limit": "1",
                },
            )
            if not signals:
                raise HTTPException(
                    status_code=409,
                    detail="Radar bloqueou a produção automática: não existe sinal positivo registrado para este nicho. Valide a oportunidade no Radar ou solicite a criação manual pela Fábrica.",
                )
            metadata["market_validation"] = {
                "status": "validated",
                "signal_id": signals[0]["id"],
                "source": signals[0]["source"],
                "demand_estimated": signals[0].get("demand_estimated"),
                "validated_at": signals[0]["data_consulted"],
            }
        product, job = await store.create_product_and_job(request.topic, metadata, request.idempotency_key)
        await queue.enqueue(str(job["id"]))
    except HTTPException:
        raise
    except SupabaseError as exc:
        raise HTTPException(status_code=503, detail="database unavailable while checking market evidence") from exc
    return await product_response(product)


@app.post("/api/v1/factory/products/draft", response_model=ProductResponse, status_code=201)
async def create_factory_product_draft(payload: dict[str, Any]):
    """Persist a manual product brief without enqueueing AI work or spending credits."""
    topic = str(payload.get("topic") or "").strip()
    title = str(payload.get("title") or "").strip()
    audience = str(payload.get("audience") or "").strip()
    description = str(payload.get("description") or "").strip()
    idempotency_key = str(payload.get("idempotency_key") or "").strip() or None
    if not 3 <= len(topic) <= 240:
        raise HTTPException(status_code=422, detail="topic must contain between 3 and 240 characters")
    if len(title) > 180 or len(audience) > 240 or len(description) > 4000:
        raise HTTPException(status_code=422, detail="draft fields exceed their maximum length")
    if idempotency_key:
        existing = await db.select(
            "hermes_products",
            params={"select": "*", "idempotency_key": f"eq.{idempotency_key}", "limit": "1"},
        )
        if existing:
            return await product_response(existing[0])
    now = datetime.now(timezone.utc).isoformat()
    metadata = {
        "factory": {
            "mode": "manual_free_draft",
            "ai_generation": "not_requested",
            "market_validation": "not_validated",
            "created_at": now,
        },
        "audience": audience or None,
        "description": description or None,
    }
    row = await db.insert("hermes_products", {
        "topic": topic,
        "title": title or None,
        "status": "draft",
        "current_stage": "brief",
        "metadata": metadata,
        "idempotency_key": idempotency_key,
        "created_at": now,
        "updated_at": now,
    })
    return await product_response(row)


@app.get("/api/v1/services")
async def list_factory_services():
    return await db.select("hermes_services", params={"select": "*", "order": "created_at.desc"})


@app.post("/api/v1/factory/services/draft", status_code=201)
async def create_factory_service_draft(payload: dict[str, Any]):
    """Persist a service offer brief without AI calls, external integrations or publication."""
    title = str(payload.get("title") or "").strip()
    briefing = str(payload.get("briefing") or "").strip()
    if not 3 <= len(title) <= 180:
        raise HTTPException(status_code=422, detail="title must contain between 3 and 180 characters")
    if len(briefing) > 4000:
        raise HTTPException(status_code=422, detail="briefing must not exceed 4000 characters")

    def optional_number(field: str, maximum: float = 1000000.0) -> float | None:
        value = payload.get(field)
        if value in (None, ""):
            return None
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail=f"{field} must be a valid number")
        if number < 0 or number > maximum:
            raise HTTPException(status_code=422, detail=f"{field} must be between 0 and {maximum}")
        return round(number, 2)

    hours = optional_number("estimated_hours", 100000.0)
    value = optional_number("estimated_value")
    cost = optional_number("estimated_cost")
    profit = round(value - cost, 2) if value is not None and cost is not None else None
    now = datetime.now(timezone.utc).isoformat()
    return await db.insert("hermes_services", {
        "title": title,
        "briefing": briefing or None,
        "status": "candidate",
        "estimated_hours": hours,
        "estimated_value": value,
        "estimated_cost": cost,
        "estimated_profit": profit,
        "metadata": {
            "factory": {
                "mode": "manual_free_draft",
                "ai_generation": "not_requested",
                "publication": "not_published",
                "created_at": now,
            }
        },
        "created_at": now,
        "updated_at": now,
    })


@app.get("/api/v1/factory/status")
async def factory_status():
    budget = await get_ai_budget_status(store.db)
    return {
        "manual_product_drafts": True,
        "manual_service_drafts": True,
        "ai_generation_allowed_by_budget": budget["allowed"],
        "ai_generation_block_reason": budget["reason"],
        "ai_budget": budget,
        "publication_requires_quality_gate_and_operator_approval": True,
    }


@app.post("/api/v1/radar/validate")
async def radar_validate(payload: dict[str, Any]):
    niche = str(payload.get("niche") or "").strip()
    if len(niche) < 3 or len(niche) > 180:
        raise HTTPException(status_code=422, detail="niche must contain between 3 and 180 characters")
    try:
        result = await validate_and_record_niche(store, niche)
    except Exception as exc:
        logger.exception("market radar source query failed")
        raise HTTPException(status_code=503, detail="Google Trends source unavailable; no demand conclusion recorded") from exc
    return {
        "niche": niche,
        "demand_exists": result["demand_exists"],
        "decision": "positive" if result["demand_exists"] else "insufficient_evidence",
        "source": result["source"],
        "source_url": result["source_url"],
        "queried_at": result["queried_at"],
        "signals": result["matches"],
        "competition": None,
        "limitations": result["limitations"],
    }


@app.post("/api/v1/products/{product_id}/rebuild-existing")
async def rebuild_existing_ebook(product_id: str):
    """Rebuild files from existing content only when no paid text-model call is needed."""
    await _require_ai_budget()
    row = await store.get_product(product_id)
    if not row:
        raise HTTPException(status_code=404, detail="product not found")
    metadata = dict(row.get("metadata") or {})
    content_data = metadata.get("content_data")
    if not isinstance(content_data, dict):
        raise HTTPException(status_code=409, detail="Existing structured ebook content is unavailable.")

    content_gate = validate_ebook(content_data)
    if not content_gate.get("approved"):
        raise HTTPException(
            status_code=409,
            detail={
                "message": "Rebuild blocked: existing content has not passed the current commercial gate.",
                "findings": content_gate.get("findings") or [],
                "metrics": {
                    "words": content_gate.get("word_count"),
                    "chapters": content_gate.get("chapter_count"),
                    "illustrations": content_gate.get("illustration_count"),
                },
            },
        )

    review = metadata.get("review") or {}
    if review.get("approved") is not True:
        raise HTTPException(status_code=409, detail="Existing editorial review is not approved; no text-model call was started.")

    pack = metadata.get("marketing_pack") or {}
    faq = pack.get("faq") if isinstance(pack, dict) else None
    posts = pack.get("social_posts") if isinstance(pack, dict) else None
    pack_ready = (
        metadata.get("marketing_pack_status") == "ready"
        and isinstance(pack.get("product_description"), str) and len(pack["product_description"].strip()) >= 300
        and isinstance(pack.get("short_description"), str) and len(pack["short_description"].strip()) >= 80
        and isinstance(pack.get("target_audience"), str) and len(pack["target_audience"].strip()) >= 20
        and isinstance(pack.get("contents"), list) and len(pack["contents"]) >= 5
        and isinstance(pack.get("benefits"), list) and len(pack["benefits"]) >= 4
        and isinstance(faq, list) and len(faq) >= 3
        and isinstance(pack.get("keywords"), list) and len(pack["keywords"]) >= 5
        and isinstance(posts, list) and len(posts) >= 3
    )
    if not pack_ready:
        raise HTTPException(status_code=409, detail="Existing marketing pack is incomplete; rebuild blocked to avoid a paid text-model call.")

    provider = str(settings.ai_image_provider or "ovhcloud").strip().lower()
    if provider not in {"ovhcloud", "aihorde"}:
        raise HTTPException(status_code=409, detail="Only free cover-image providers are allowed for this rebuild.")

    try:
        updated, job = await store.create_product_validation_job(product_id)
        await queue.enqueue(str(job["id"]))
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "product_id": product_id,
        "job_id": str(job["id"]),
        "status": job.get("status", "pending"),
        "mode": "reuse_existing_content",
        "text_generation": "skipped_if_existing_checks_remain_valid",
        "image_provider": provider,
        "content_gate": content_gate,
    }


@app.post("/api/v1/products/{product_id}/offers")
async def create_offer_draft(product_id: str, payload: dict[str, Any]):
    row = await store.get_product(product_id)
    if not row:
        raise HTTPException(status_code=404, detail="product not found")
    if row.get("status") != "ready_to_publish" or not is_kiwify_publishable_product(row):
        raise HTTPException(status_code=409, detail="Oferta bloqueada: produto ainda não passou por todos os quality gates.")
    raw_price = payload.get("price")
    price = None
    if raw_price is not None:
        try:
            price = round(float(raw_price), 2)
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="price must be a positive number")
        if not 0 < price <= 100000:
            raise HTTPException(status_code=422, detail="price must be between 0.01 and 100000")
    checkout = payload.get("link_checkout")
    if checkout and not str(checkout).startswith("https://"):
        raise HTTPException(status_code=422, detail="checkout link must use HTTPS")
    offer = await db.insert("hermes_offers", {
        "product_id": product_id,
        "price": price,
        "link_checkout": str(checkout) if checkout else None,
        "status": "draft",
        "approval_required": True,
    })
    return offer


@app.post("/api/v1/offers/{offer_id}/approve")
async def approve_offer(offer_id: str, payload: dict[str, Any]):
    rows = await db.select(
        "hermes_offers",
        params={"select": "*", "id": f"eq.{offer_id}", "limit": "1"},
    )
    if not rows:
        raise HTTPException(status_code=404, detail="offer not found")
    offer = rows[0]
    if payload.get("approved") is not True:
        raise HTTPException(status_code=409, detail="human approval is required")
    try:
        approved_price = round(float(payload.get("approved_price")), 2)
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="approved_price must match the draft price")
    if approved_price != round(float(offer["price"]), 2):
        raise HTTPException(status_code=409, detail="approved price differs from draft price")
    checkout = str(payload.get("link_checkout") or offer.get("link_checkout") or "")
    if not checkout.startswith("https://"):
        raise HTTPException(status_code=409, detail="a real HTTPS checkout URL is required before activation")
    updated = await db.update(
        "hermes_offers",
        {
            "price": approved_price,
            "link_checkout": checkout,
            "status": "active",
            "approval_required": False,
            "approved_at": datetime.now(timezone.utc).isoformat(),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        },
        where={"id": f"eq.{offer_id}"},
    )
    return updated


@app.get("/api/v1/products/{product_id}", response_model=ProductResponse)
async def get_product(product_id: str):
    row = await store.get_product(product_id)
    if not row: raise HTTPException(status_code=404, detail="product not found")
    return await product_response(row)


@app.post("/api/v1/products/{product_id}/publication/kiwify", response_model=ProductResponse)
async def save_kiwify_publication(product_id: str, request: KiwifyPublicationRequest):
    row = await store.get_product(product_id)
    if not row:
        raise HTTPException(status_code=404, detail="product not found")
    if not is_kiwify_publishable_product(row):
        raise HTTPException(
            status_code=409,
            detail="Produto bloqueado: precisa passar pelo quality gate, ter nota mínima 80 e PDF, DOCX e capa válidos antes de vincular checkout.",
        )

    metadata = dict(row.get("metadata") or {})
    publications = dict(metadata.get("publications") or {})
    publications["kiwify"] = {
        "product_id": request.product_id,
        "checkout_url": str(request.checkout_url),
        "status": "checkout_configured",
        "verified": False,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    metadata["publications"] = publications
    updated = await store.update_product(product_id, metadata=metadata)
    return await product_response(updated)


@app.patch("/api/v1/products/{product_id}", response_model=ProductResponse)
async def update_product(product_id: str, request: ProductUpdateRequest):
    row = await store.get_product(product_id)
    if not row: raise HTTPException(status_code=404, detail="product not found")
    if row["status"] in {"completed", "cancelled"}: raise HTTPException(status_code=409, detail="product is not editable in its current state")
    updated = await store.update_product(product_id, title=request.title, metadata=request.metadata)
    return await product_response(updated)


@app.post("/api/v1/products/{product_id}/pause", response_model=ProductResponse)
async def pause_product(product_id: str):
    row = await store.get_product(product_id)
    if not row: raise HTTPException(status_code=404, detail="product not found")
    metadata = dict(row.get("metadata") or {}); metadata["paused"] = True
    updated = await store.update_product(product_id, status="paused", metadata=metadata)
    if row.get("job_id"): await store.update_job(str(row["job_id"]), "paused", error_message="paused by operator")
    return await product_response(updated)


@app.post("/api/v1/products/{product_id}/resume", response_model=ProductResponse)
async def resume_product(product_id: str):
    row = await store.get_product(product_id)
    if not row: raise HTTPException(status_code=404, detail="product not found")
    metadata = dict(row.get("metadata") or {}); metadata["paused"] = False
    updated = await store.update_product(product_id, status="queued", metadata=metadata)
    if row.get("job_id"):
        await store.update_job(str(row["job_id"]), "pending", error_message=None)
        await queue.enqueue(str(row["job_id"]))
    return await product_response(updated)


@app.post("/api/v1/radar", response_model=RadarResponse)
async def radar(request: RadarRequest):
    result = radar_service.score(request.model_dump())
    return RadarResponse(score=result.score, confidence=result.confidence, dimensions=result.dimensions, findings=result.findings)


@app.get("/api/v1/radar", response_model=RadarResponse)
async def radar_default():
    result = radar_service.score({})
    return RadarResponse(score=result.score, confidence=result.confidence, dimensions=result.dimensions, findings=result.findings)


@app.post("/api/v1/products/{product_id}/quality", response_model=QualityResponse)
async def quality(product_id: str, product: dict):
    if not await store.get_product(product_id): raise HTTPException(status_code=404, detail="product not found")
    result = quality_service.evaluate(product)
    return QualityResponse(score=result.score, decision=result.decision, dimensions=result.dimensions, findings=result.findings, safe_fixes=result.safe_fixes)


@app.get("/api/v1/sales", response_model=SalesSummary)
async def sales(range_start: date | None = None, range_end: date | None = None): return SalesSummary(**(await sales_service.summary(range_start, range_end)))


@app.get("/api/v1/analytics", response_model=AnalyticsResponse)
async def analytics(range_start: date | None = None, range_end: date | None = None): return AnalyticsResponse(**analytics_service.insights(range_start, range_end))


@app.get("/api/v1/dashboard", response_model=DashboardResponse)
async def dashboard():
    products_list = await store.list_products(); jobs_list = await store.list_jobs()
    sales_data = await sales_service.summary()
    return DashboardResponse(products=len(products_list), active_jobs=sum(row["status"] in {"pending","running","retrying"} for row in jobs_list), completed_products=sum(row["status"] in {"completed", "ready_to_publish"} for row in products_list), revenue=sales_data.get("revenue"), sales=sales_data.get("orders"), integrations=integration_service.status())
