from __future__ import annotations
import asyncio, json, time
from datetime import datetime, timezone
from typing import Any
from uuid import UUID
import logging
from redis.asyncio import Redis

logger = logging.getLogger("hermes.queue")

QUEUE_NAME = "hermes:jobs:product_generation"
VIDEO_QUEUE_NAME = "hermes:jobs:video_generation"
AGENT_QUEUE_NAME = "hermes:jobs:agent_run"
PROCESSING_QUEUE_NAME = "hermes:jobs:processing"
AGENT_PROCESSING_QUEUE_NAME = "hermes:jobs:agent_processing"
DEAD_LETTER_QUEUE_NAME = "hermes:jobs:dead_letter"
AGENT_DEAD_LETTER_QUEUE_NAME = "hermes:jobs:agent_dead_letter"

class _MemoryPipeline:
    def __init__(self, redis: "_MemoryRedis") -> None:
        self.redis = redis
        self.commands: list[tuple[str, tuple[Any, ...]]] = []
    async def __aenter__(self): return self
    async def __aexit__(self, exc_type, exc, tb): return None
    def lrem(self, *args): self.commands.append(("lrem", args)); return self
    def lpush(self, *args): self.commands.append(("lpush", args)); return self
    async def execute(self):
        results = []
        for name, args in self.commands:
            results.append(await getattr(self.redis, name)(*args))
        self.commands.clear()
        return results

class _MemoryRedis:
    """In-process queue; persistent jobs are replayed from Supabase after restart."""
    def __init__(self):
        self._lists: dict[str, list[str]] = {}
        self._lock = asyncio.Lock()
    async def ping(self): return True
    async def lpush(self, key, *values):
        async with self._lock:
            items = self._lists.setdefault(key, [])
            for value in values: items.insert(0, value)
            return len(items)
    async def rpush(self, key, *values):
        async with self._lock:
            items = self._lists.setdefault(key, [])
            items.extend(values)
            return len(items)
    async def llen(self, key):
        async with self._lock: return len(self._lists.get(key, []))
    async def lrange(self, key, start, end):
        async with self._lock:
            items = self._lists.get(key, [])
            return list(items[start:None if end == -1 else end + 1])
    async def lrem(self, key, count, value):
        async with self._lock:
            items = self._lists.get(key, [])
            if count == 0:
                kept = [item for item in items if item != value]
                removed = len(items) - len(kept)
                self._lists[key] = kept
                return removed
            source = list(reversed(items)) if count < 0 else list(items)
            kept, removed = [], 0
            for item in source:
                if item == value and removed < abs(count): removed += 1
                else: kept.append(item)
            self._lists[key] = list(reversed(kept)) if count < 0 else kept
            return removed
    async def blmove(self, source, destination, timeout, src="RIGHT", dest="LEFT"):
        deadline = time.monotonic() + timeout if timeout > 0 else None
        while True:
            async with self._lock:
                source_items = self._lists.get(source, [])
                if source_items:
                    value = source_items.pop() if src.upper() == "RIGHT" else source_items.pop(0)
                    destination_items = self._lists.setdefault(destination, [])
                    if dest.upper() == "LEFT": destination_items.insert(0, value)
                    else: destination_items.append(value)
                    return value
            if deadline is not None and time.monotonic() >= deadline: return None
            await asyncio.sleep(0.05)
    def pipeline(self, transaction=True): return _MemoryPipeline(self)
    async def aclose(self): return None

class JobQueue:
    def __init__(self, redis_url: str | None = None):
        self.backend = "redis" if (redis_url or "").strip() else "memory"
        self.redis = Redis.from_url(str(redis_url), decode_responses=True) if self.backend == "redis" else _MemoryRedis()
    async def ensure_available(self):
        try: await self.redis.ping()
        except Exception:
            if self.backend != "redis": raise
            await self.switch_to_memory()
        return self.backend
    async def switch_to_memory(self):
        if self.backend == "redis":
            try: await self.redis.aclose()
            except Exception: pass
        self.redis = _MemoryRedis()
        self.backend = "memory"
        import logging
        logging.getLogger("hermes.queue").warning("Redis unavailable; using in-process queue with durable database recovery")
    async def enqueue(self, job_id: str):
        await self.redis.lpush(QUEUE_NAME, json.dumps({"job_id": job_id}))
    async def enqueue_priority(self, job_id: str):
        await self.redis.rpush(QUEUE_NAME, json.dumps({"job_id": job_id}))
    async def enqueue_video(self, job_id: str):
        await self.redis.lpush(VIDEO_QUEUE_NAME, json.dumps({"job_id": job_id}))
    async def enqueue_agent(self, job_id: str):
        await self.redis.lpush(AGENT_QUEUE_NAME, json.dumps({"job_id": job_id}))
    async def _move(self, source: str, processing: str, timeout: int):
        raw = await self.redis.blmove(source, processing, timeout, src="RIGHT", dest="LEFT")
        if not raw:
            return None
        try:
            payload = json.loads(raw)
            job_id = payload.get("job_id") if isinstance(payload, dict) else None
            if not isinstance(job_id, str):
                raise ValueError("missing job_id")
            UUID(job_id)
            return job_id
        except (TypeError, ValueError, KeyError, json.JSONDecodeError) as exc:
            # Poison-pill entries must never terminate the worker. Remove only the
            # malformed item moved into the processing list; durable valid jobs
            # remain recoverable from Postgres.
            await self.redis.lrem(processing, 1, raw)
            logger.error(
                "discarded malformed queue entry source=%s reason=%s",
                source,
                type(exc).__name__,
            )
            return None
    async def dequeue_agent(self, timeout: int = 1):
        return await self._move(AGENT_QUEUE_NAME, AGENT_PROCESSING_QUEUE_NAME, timeout)
    async def dequeue_video(self, timeout: int = 1):
        return await self._move(VIDEO_QUEUE_NAME, PROCESSING_QUEUE_NAME, timeout)
    async def dequeue(self, timeout: int = 10):
        return await self._move(QUEUE_NAME, PROCESSING_QUEUE_NAME, timeout)
    async def ack(self, job_id: str, *, agent: bool = False):
        key = AGENT_PROCESSING_QUEUE_NAME if agent else PROCESSING_QUEUE_NAME
        await self.redis.lrem(key, 1, json.dumps({"job_id": job_id}))
    async def dead_letter(self, job_id: str, *, agent: bool = False, reason: str = "max_attempts_exceeded"):
        processing = AGENT_PROCESSING_QUEUE_NAME if agent else PROCESSING_QUEUE_NAME
        destination = AGENT_DEAD_LETTER_QUEUE_NAME if agent else DEAD_LETTER_QUEUE_NAME
        payload = json.dumps({"job_id": job_id, "reason": reason[:300], "moved_at": datetime.now(timezone.utc).isoformat()})
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.lrem(processing, 1, json.dumps({"job_id": job_id}))
            pipe.lpush(destination, payload)
            await pipe.execute()
    async def remove_processing(self, job_id: str, *, agent: bool = False):
        key = AGENT_PROCESSING_QUEUE_NAME if agent else PROCESSING_QUEUE_NAME
        await self.redis.lrem(key, 0, json.dumps({"job_id": job_id}))
    async def depths(self):
        return {
            "product": int(await self.redis.llen(QUEUE_NAME)),
            "video": int(await self.redis.llen(VIDEO_QUEUE_NAME)),
            "agent": int(await self.redis.llen(AGENT_QUEUE_NAME)),
            "processing": int(await self.redis.llen(PROCESSING_QUEUE_NAME)),
            "agent_processing": int(await self.redis.llen(AGENT_PROCESSING_QUEUE_NAME)),
            "dead_letter": int(await self.redis.llen(DEAD_LETTER_QUEUE_NAME)),
            "agent_dead_letter": int(await self.redis.llen(AGENT_DEAD_LETTER_QUEUE_NAME)),
        }
    async def close(self): await self.redis.aclose()
