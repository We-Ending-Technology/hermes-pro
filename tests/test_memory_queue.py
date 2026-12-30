import asyncio
import json

from backend.app.queue import JobQueue


def test_memory_queue_enqueue_dequeue_ack_and_depths():
    async def scenario():
        queue = JobQueue()
        assert await queue.ensure_available() == "memory"
        await queue.enqueue("job-1")
        assert (await queue.depths())["product"] == 1
        assert await queue.dequeue(timeout=1) == "job-1"
        assert (await queue.depths())["processing"] == 1
        await queue.ack("job-1")
        assert (await queue.depths())["processing"] == 0
        await queue.close()
    asyncio.run(scenario())


def test_memory_queue_dead_letter_pipeline():
    async def scenario():
        queue = JobQueue()
        await queue.enqueue_agent("agent-1")
        assert await queue.dequeue_agent(timeout=1) == "agent-1"
        await queue.dead_letter("agent-1", agent=True, reason="test failure")
        depths = await queue.depths()
        assert depths["agent_processing"] == 0
        assert depths["agent_dead_letter"] == 1
        raw = await queue.redis.lrange("hermes:jobs:agent_dead_letter", 0, -1)
        assert json.loads(raw[0])["job_id"] == "agent-1"
        await queue.close()
    asyncio.run(scenario())


def test_memory_queue_removes_duplicate_processing_entries():
    async def scenario():
        queue = JobQueue()
        await queue.enqueue("job-2")
        await queue.enqueue("job-2")
        await queue.dequeue(timeout=1)
        await queue.dequeue(timeout=1)
        await queue.remove_processing("job-2")
        assert (await queue.depths())["processing"] == 0
        await queue.close()
    asyncio.run(scenario())


def test_memory_video_queue_dispatches_to_shared_processing_list():
    async def scenario():
        queue = JobQueue()
        await queue.enqueue_video("video-1")
        assert (await queue.depths())["video"] == 1
        assert await queue.dequeue_video(timeout=1) == "video-1"
        assert (await queue.depths())["video"] == 0
        assert (await queue.depths())["processing"] == 1
        await queue.ack("video-1")
        assert (await queue.depths())["processing"] == 0
        await queue.close()
    asyncio.run(scenario())
