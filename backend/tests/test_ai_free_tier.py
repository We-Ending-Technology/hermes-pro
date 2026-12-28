from types import SimpleNamespace

import pytest

from backend.app.services import ai_budget


class FakeDB:
    async def select(self, table, *, params):
        assert table == "hermes_settings"
        return [{
            "kill_switch": False,
            "daily_ai_budget": 0,
            "daily_total_budget": 0,
        }]


@pytest.mark.asyncio
async def test_gemini_free_tier_can_run_with_zero_monetary_budget(monkeypatch):
    monkeypatch.setattr(
        ai_budget,
        "get_settings",
        lambda: SimpleNamespace(
            ai_free_tier_only=True,
            ai_provider="gemini",
            gemini_model="gemini-3.1-flash-lite",
            ai_fallback_provider="none",
        ),
    )
    result = await ai_budget.get_ai_budget_status(FakeDB())
    assert result["allowed"] is True
    assert result["reason"] == "free_tier_only"


@pytest.mark.asyncio
async def test_free_tier_mode_rejects_paid_fallback(monkeypatch):
    monkeypatch.setattr(
        ai_budget,
        "get_settings",
        lambda: SimpleNamespace(
            ai_free_tier_only=True,
            ai_provider="gemini",
            gemini_model="gemini-3.1-flash-lite",
            ai_fallback_provider="openai",
        ),
    )
    result = await ai_budget.get_ai_budget_status(FakeDB())
    assert result["allowed"] is False
    assert result["reason"] == "free_tier_policy_violation"


@pytest.mark.asyncio
async def test_free_tier_mode_never_overrides_kill_switch(monkeypatch):
    class KilledDB:
        async def select(self, table, *, params):
            return [{"kill_switch": True, "daily_ai_budget": 0, "daily_total_budget": 0}]

    monkeypatch.setattr(
        ai_budget,
        "get_settings",
        lambda: SimpleNamespace(
            ai_free_tier_only=True,
            ai_provider="gemini",
            gemini_model="gemini-3.1-flash-lite",
            ai_fallback_provider="none",
        ),
    )
    result = await ai_budget.get_ai_budget_status(KilledDB())
    assert result["allowed"] is False
    assert result["reason"] == "kill_switch"
