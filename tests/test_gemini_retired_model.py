import asyncio
from types import SimpleNamespace

from src.services.ai.frog_agent import FrogAgent
from src.services.utils.gemini_failover.models import is_model_not_found_error
from src.services.utils.gemini_fallback import reset_model_quota_cooldowns

FROG_JSON = '{"most_important_task_id": 7, "profit_estimate": 100, "reason": "r", "motivation_message": "m"}'


def test_frog_survives_retired_model():
    """404 (yopilgan model) keyingi modelga oʻtkazadi, FROG yiqilmaydi."""
    reset_model_quota_cooldowns()
    calls = []

    async def generate_content(**kwargs):
        calls.append(kwargs["model"])
        if len(calls) == 1:
            raise RuntimeError("404 NOT_FOUND. This model is no longer available")
        return SimpleNamespace(parsed=None, text=f"```json\n{FROG_JSON}\n```")

    agent = FrogAgent(api_key="test")
    agent.client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)))
    result = asyncio.run(agent.identify_frog([{"id": 7, "title": "t"}]))
    assert result.most_important_task_id == 7
    assert len(calls) == 2
    assert calls[0] != calls[1]


def test_missing_file_404_is_not_a_retired_model():
    assert is_model_not_found_error(RuntimeError("404 NOT_FOUND. models/gemini-x is not found for API version v1"))
    assert not is_model_not_found_error(RuntimeError("404 NOT_FOUND. File files/abc not found"))
