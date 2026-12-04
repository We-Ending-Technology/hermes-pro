from copy import deepcopy

import pytest

from worker.main import process_product


class FakePolicyDB:
    async def select(self, table, params=None):
        assert table == "hermes_settings"
        assert params["select"] == "paused_domains"
        return [{"paused_domains": ["opportunity_pipeline"]}]


class FakeProductStore:
    def __init__(self):
        self.db = FakePolicyDB()
        self.job = {
            "id": "job-1",
            "job_type": "product_generation",
            "status": "pending",
            "attempts": 0,
            "max_attempts": 3,
            "payload": {"product_id": "product-1", "topic": "Produto de teste"},
        }
        self.product = {
            "id": "product-1",
            "status": "queued",
            "metadata": {"publication_status": "not_published"},
        }

    async def get_job(self, job_id):
        assert job_id == self.job["id"]
        return deepcopy(self.job)

    async def update_job(self, job_id, status, *, attempts=None, error_message=None):
        self.job.update(status=status, error_message=error_message)
        if attempts is not None:
            self.job["attempts"] = attempts
        return deepcopy(self.job)

    async def get_product(self, product_id):
        assert product_id == self.product["id"]
        return deepcopy(self.product)

    async def update_product(self, product_id, *, status=None, metadata=None):
        assert product_id == self.product["id"]
        if status is not None:
            self.product["status"] = status
        if metadata is not None:
            self.product["metadata"] = deepcopy(metadata)
        return deepcopy(self.product)


class FakeQueue:
    pass


@pytest.mark.asyncio
async def test_worker_pauses_product_generation_before_ai_when_domain_is_paused():
    store = FakeProductStore()

    await process_product("job-1", store, FakeQueue())

    assert store.job["status"] == "paused"
    assert store.job["attempts"] == 0
    assert "política" in store.job["error_message"].lower()
    assert store.product["status"] == "paused"
    assert store.product["metadata"]["execution_blocked_by_policy"] == {
        "domain": "opportunity_pipeline",
        "reason": "domain_paused",
        "checked_at": store.product["metadata"]["execution_blocked_by_policy"]["checked_at"],
    }
