from unittest.mock import AsyncMock

import pytest

from src.services.core.notification_quality import is_demo_task, notification_is_publishable
from src.services.proactive.reminders import _execute_telegram_notification


@pytest.mark.parametrize("text", [
    "Noma'lum", "Noma’lum", "Mas'ul aniqlansin", "['recoKLD3kbbVnDW2s']",
    "Uchrashuv Buyurtmachi A $1500", "Loyiha #123456", "ðŸ test", "",
    "Sotuvchilar uchun qo'llanma yozish",
    "Sotuvchilar uchun qo\u2018llanma",
    "Dastur xatolarini tuzatish",
])
def test_unresolved_notification_is_rejected(text):
    assert not notification_is_publishable(text)


def test_is_demo_task_checks_title_and_description():
    assert is_demo_task("Sotuvchilar uchun qo'llanma yozish")
    assert is_demo_task("Sotuvchilar uchun qo\u2018llanma", "Yangi xodimlar uchun")
    assert is_demo_task("Dastur  Xatolarini tuzatish", None)
    assert is_demo_task("Atlas", "Sotuvchilar uchun qoʻllanma")
    assert not is_demo_task("Buyurtmachi Ali bilan uchrashuv")


def test_named_project_link_is_allowed():
    assert notification_is_publishable(
        "🏗 Atlas — @Lambdajon <a href='https://airtable.com/recoKLD3kbbVnDW2s'>Kartasi</a>"
    )
    assert notification_is_publishable("Buyurtmachi Ali bilan uchrashuv")


@pytest.mark.asyncio
async def test_bad_report_never_reaches_group_or_dm():
    client = AsyncMock()
    result = await _execute_telegram_notification(
        client, -100123, "PM Stage Push: Noma'lum",
        direct_messages=[{"user_id": 123, "text": "PM push"}],
    )
    assert result["suppressed"]
    assert not result["success"]
    client.send_message.assert_not_called()
    client.get.assert_not_called()
