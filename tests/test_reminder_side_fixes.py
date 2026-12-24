"""Skrinshotlardagi qoʻshimcha xatolar: xom HTML teg, notoʻgʻri "bajarildi", CRM qidiruvi."""

import asyncio
from unittest.mock import AsyncMock

from src.agents import checklist_agent as ca
from src.agents.agent_tools import crm_lead_qualify as clq
from src.utils.telegram_text import strip_markdown, to_telegram_html


def test_ready_html_tags_are_not_shown_raw():
    out = to_telegram_html("✅ <b>Nike</b> — <i>Brief</i> bajarildi, 2 < 3")
    assert "<b>Nike</b>" in out and "<i>Brief</i>" in out
    assert "&lt;b&gt;" not in out
    assert "2 &lt; 3" in out


def test_unsafe_tags_still_escaped_and_plain_fallback_strips_tags():
    out = to_telegram_html('<script>x</script> <a href="https://x.uz/a">havola</a>')
    assert "&lt;script&gt;" in out
    assert '<a href="https://x.uz/a">havola</a>' in out
    assert strip_markdown("<b>Nike</b> tayyor") == "Nike tayyor"


def test_crm_mention_is_not_a_completed_step():
    assert not ca._is_completion_statement("sevara kenjayeva bor crm da")
    assert ca._guess_item_key("sevara kenjayeva bor crm da") is None
    assert ca._is_completion_statement("Nike shartnoma imzolandi")
    assert ca._is_completion_statement("Nike brief to'ldirildi")


def test_person_query_drops_honorifics_only():
    assert clq._clean_person_query("Testamjon aka") == "Testamjon"
    assert clq._clean_person_query("Muhabbat opaga") == "Muhabbat"
    assert clq._clean_person_query("Akademiya Sevara") == "Akademiya Sevara"


class _AsyncAmo:
    def __init__(self, found):
        self.search_leads = AsyncMock(return_value=found)

    async def get_leads_detailed(self, limit=50):
        return [{"id": 1, "name": "Testamjon Toshkent"}, {"id": 2, "name": "Boshqa"}]


class _Tool(clq.CrmLeadQualifyMixin):
    def __init__(self, amo):
        self.amocrm = amo


def test_search_uses_amocrm_search_with_clean_name():
    amo = _AsyncAmo([{"id": 9, "name": "Lid", "price": 0}])
    res = asyncio.run(_Tool(amo)._search_crm_leads("Testamjon aka"))
    assert res["success"] and res["leads"][0]["id"] == 9
    amo.search_leads.assert_awaited_once_with("Testamjon", limit=5)


def test_search_fallback_awaits_async_fetch_instead_of_crashing():
    res = asyncio.run(_Tool(_AsyncAmo([]))._search_crm_leads("Testamjon"))
    assert res["success"] is True
    assert [lead["id"] for lead in res["leads"]] == [1]
