import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from src.services.core.daily_enforcer import DailyEnforcer
import src.config as config


@pytest.mark.asyncio
async def test_daily_enforcer_notification():
    # Arrange
    mock_bot = AsyncMock()
    enforcer = DailyEnforcer(bot=mock_bot)

    # Act
    await enforcer._send_notification(user_id="123", message="Morning standing plan", priority="high")

    # Assert
    mock_bot.send_message.assert_called_once_with("123", "Morning standing plan", parse_mode="html")


@pytest.mark.asyncio
async def test_daily_enforcer_send_to_director():
    # Arrange
    mock_bot = AsyncMock()
    enforcer = DailyEnforcer(bot=mock_bot)

    # Set config value directly
    config.OWNER_ID = "999"

    # Act
    await enforcer._send_to_director(message="Director summary report")

    # Assert
    mock_bot.send_message.assert_called_once_with("999", "Director summary report", parse_mode="html")


@pytest.mark.asyncio
async def test_setup_jon_branding_team_uses_real_team_roster(monkeypatch):
    from src.context import app_ctx
    import src.services.core.enforcer.engine as enforcer_engine
    from src.services.core.crm.team_roster import get_active_staff

    monkeypatch.setattr(enforcer_engine, "_enforcer", None)
    monkeypatch.setattr(app_ctx, "enforcer", None, raising=False)

    enforcer = await enforcer_engine.setup_jon_branding_team()
    names = {m["name"] for m in enforcer.team_members.values()}
    assert not ({"Diyor", "Malika", "Jasur", "Dilshod", "Nilufar"} & names)

    expected_staff = [m for m in get_active_staff() if m.tg_user_id]
    assert set(enforcer.team_members.keys()) == {m.slug for m in expected_staff}


@pytest.mark.asyncio
async def test_crm_guard_resolves_real_staff_names(monkeypatch):
    from types import SimpleNamespace
    from src.services.core.crm.crm_guard import CRMGuard

    recorded = []

    class _Nagger:
        async def nag_about_stagnation(self, m_id, m_name, problem_leads):
            recorded.append((m_id, m_name, len(problem_leads)))

    guard = CRMGuard(amo=SimpleNamespace(base_url="https://example.invalid", _get_headers=lambda: {}), db=None, nagger=_Nagger())

    async def _leads(_pid):
        return [{"id": 101, "responsible_user_id": 8000001}, {"id": 102, "responsible_user_id": 99999999}]

    async def _tasks():
        return []

    monkeypatch.setattr(guard, "_get_active_leads", _leads)
    monkeypatch.setattr(guard, "_get_all_active_tasks", _tasks)

    await guard.check_discipline(12345)
    assert (8000001, "Baxtiyorjon Gaziyev", 1) in recorded
    assert (99999999, "Menejer #99999999", 1) in recorded
