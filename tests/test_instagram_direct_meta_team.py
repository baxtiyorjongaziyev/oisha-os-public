"""Meta yoʻlidagi Direct (reklamadan yozganlar): odam kerak boʻlsa va raqam berilsa, jamoa biladi. Hech narsa yuborilmaydi."""
from unittest.mock import AsyncMock, patch

import pytest

from src.services.core.instagram import dm_manager as dm
from src.services.core.instagram import webhook_processor as wp


@pytest.mark.asyncio
@pytest.mark.parametrize("person,sent,note", [
    ("odam soʻradi", True, "odam soʻradi. Oisha javob berdi, siz ham yozing."), ("", True, None),
    ("odam soʻradi", False, "Avtomatik javob yuborilmadi. Suhbatni tekshiring."),
])
async def test_request_for_a_person_reaches_the_team(monkeypatch, tmp_path, person, sent, note):
    monkeypatch.setenv("INSTAGRAM_DM_AUTOREPLY", "1")
    monkeypatch.setenv("OISHA_CHAT_DB_PATH", str(tmp_path / "chat.sqlite"))
    reply = f'Jamoamizdan yozishadi. [LEAD_DATA: {{"service_request": true, "odam": "{person}"}}]'
    lead = dm.DMLead({"activity": "kafe"})
    with patch.object(dm, "handle_dm", AsyncMock(return_value=(reply, lead, None))), \
         patch.object(wp, "_get_meta_credentials", return_value=("tok", "")), \
         patch.object(wp, "_is_ad_sender", AsyncMock(return_value=True)), \
         patch("src.services.core.instagram_agent.send_ig_reply", return_value=sent), \
         patch("src.services.core.instagram_agent.notify_crm") as team:
        await wp._process_dm("31", "Odam bilan gaplashsam boʻladimi?", "42", None)
    assert [call.args[-1] for call in team.call_args_list] == ([note] if note else [])


@pytest.mark.asyncio
async def test_number_without_a_name_still_opens_a_lead():
    reply = 'Rahmat! [LEAD_DATA: {"service_request": true, "serious": true}]'
    with patch.object(dm, "generate_reply", AsyncMock(return_value=reply)), \
         patch("src.services.core.instagram.lead_qualifier.sync_lead_to_amocrm", AsyncMock(return_value=77)) as sync, \
         patch("src.services.core.instagram_agent.post_crm_message") as post:
        _, _, outcome = await dm.handle_dm("ismsiz", "90 123 45 67", [])
    assert outcome == "created" and post.call_count == 1
    assert sync.await_args.kwargs["phone"] == "+998901234567" and sync.await_args.kwargs["name"] == "Instagram mijozi"
