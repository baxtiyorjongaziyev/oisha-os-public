"""Egasi (2026-12-23): «oisha faqat menejerlargacha yoki man bilan uchrashuvgacha olib kelib bersin», Telegram va Instagramda."""
import pytest

from src.services.core.business_reply import automatic, llm
from src.services.core.instagram import astra_sales, comment_brain, crm_reply, dm_policy

PROMPTS = {
    "telegram": llm.system_prompt(),
    "direct": dm_policy.SYSTEM_PROMPT,
    "izoh": comment_brain._COMMENT_SYSTEM,
}


@pytest.mark.parametrize("name", PROMPTS)
def test_oisha_stops_at_the_manager_or_the_meeting(name):
    rules = PROMPTS[name].lower()
    assert "menejergacha" in rules and "uchrashuvgacha" in rules
    assert "sotuvgacha" not in rules


@pytest.mark.parametrize("name", ["telegram", "direct"])
def test_order_contract_and_payment_belong_to_the_manager(name):
    assert "Sotuvni oʻzing yopma: buyurtma, shartnoma va toʻlovni menejer rasmiylashtiradi" in PROMPTS[name]


def test_shared_sales_rule_does_not_contradict():
    assert "Never close the sale" in astra_sales.SALES and "to a decision yourself" not in astra_sales.SALES


def test_ready_client_is_handed_over_with_a_hidden_marker():
    draft = llm.parse("KELISHDI: menejerga; logo; 8 mln\nZoʻr, davomini menejerimiz siz bilan kelishib oladi.", "anthropic")
    assert draft.agreed.startswith("menejerga") and "KELISHDI" not in draft.text


def test_automatic_guidance_follows_the_same_rule():
    assert "menejerga topshirish" in automatic.GUIDANCE and "sotuv" not in automatic.GUIDANCE


@pytest.mark.parametrize("body", [
    "Rahmat! Davomini menejerimiz qoʻngʻiroq qilib kelishib oladi.", "Menejerimiz siz bilan bogʻlanadi.",
    "Наш менеджер позвонит и всё согласует.", "С вами свяжется менеджер."])
def test_direct_handover_promise_is_recognised(body):
    assert crm_reply._MANAGER.search(body)
    assert not crm_reply._MANAGER.search("Logo 8 mln soʻm. Qaysi soha uchun kerak?")


@pytest.mark.parametrize("body", [
    "Payshanba 15:00 da Baxtiyorjon bilan uchrashuvni menejerimiz tasdiqlaydi.", "Vaqtni jamoamiz tasdiqlab, sizga yozadi."])
def test_direct_meeting_promise_is_recognised(body):
    assert crm_reply._MEETING.search(body)
    assert not crm_reply._MEETING.search("Yarmi boshida, yarmi natija tasdiqlangach toʻlanadi.")
