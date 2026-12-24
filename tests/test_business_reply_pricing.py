"""Mr.Jon: narx roʻyxatidan javob va "aniqlab aytaman" vaʼdasida egaga eslatma + amoCRM vazifa."""
import pytest

from src.services.core.business_reply import context as ctx_mod
from src.services.core.business_reply import handler, llm, pricing
from tests.test_business_reply import _FakeBot, _message, wired  # noqa: F401


class _FakeAmo:
    def __init__(self, ok=True):
        self.ok = ok
        self.tasks = []

    async def create_task(self, lead_id, text, complete_till, responsible_user_id=None):
        self.tasks.append((lead_id, text, complete_till))
        return self.ok


def test_price_list_is_in_prompt():
    block = ctx_mod.ClientContext(chat_id=1).to_prompt()
    assert "Naming (nom yaratish): 10 mln" in block
    assert "100% oldindan toʻlovda 5% chegirma" in block


def test_parse_follow_up_marker():
    draft = llm.parse("KUZAT: firma uslubi hajmi\nДарья, уточню и напишу вам сегодня.", "anthropic")
    assert draft.follow_up == "firma uslubi hajmi"
    assert draft.text == "Дарья, уточню и напишу вам сегодня."
    assert not draft.owner_reason and not draft.silent


@pytest.mark.parametrize(
    "text",
    [
        "Дарья, стоимость назову сразу, как посчитаю. Напишу вам здесь в ближайшее время.",
        "Buni aniqlab aytaman.",
        "Hozir koʻrib yozaman",
    ],
)
def test_deferral_is_detected(text):
    assert pricing.is_deferral(text)


@pytest.mark.parametrize("text", ["Juma kuni koʻrsataman.", "Стоимость нейминга 10 млн сум."])
def test_plain_answer_is_not_deferral(text):
    assert not pricing.is_deferral(text)


@pytest.mark.asyncio
async def test_live_deferral_notifies_owner_and_opens_task(wired, monkeypatch):
    amo = _FakeAmo()
    monkeypatch.setattr("src.services.api_server.helpers._get_amocrm_instance", lambda: amo)
    wired["ctx"].lead_ids = [555]
    wired["draft"] = llm.Draft(text="Посчитаю и напишу вам.", provider="anthropic", follow_up="narx hisobi")
    bot = _FakeBot()

    result = await handler.process_business_message(_message("Какая стоимость?"), client=bot, mode="live")

    assert result["status"] == "sent" and result["follow_up"] == "narx hisobi"
    assert bot.calls[0][1]["business_connection_id"] == "conn-x"  # mijozga javob ketdi
    owner_msg = bot.calls[1][1]
    assert owner_msg["chat_id"] == 42 and "kutyapti" in owner_msg["text"]
    assert "vazifa ochildi (bitim #555)" in owner_msg["text"]
    assert amo.tasks and amo.tasks[0][0] == 555


@pytest.mark.asyncio
async def test_live_deferral_without_lead_still_notifies_owner(wired, monkeypatch):
    monkeypatch.setattr("src.services.api_server.helpers._get_amocrm_instance", lambda: _FakeAmo())
    wired["draft"] = llm.Draft(text="Buni aniqlab aytaman.", provider="anthropic")
    bot = _FakeBot()

    result = await handler.process_business_message(_message("Boʻlib toʻlasa boʻladimi?"), client=bot, mode="live")

    assert result["status"] == "sent" and result["follow_up"]
    assert "bitim topilmadi" in bot.calls[1][1]["text"]


@pytest.mark.asyncio
async def test_live_plain_answer_sends_no_owner_alert(wired):
    wired["draft"] = llm.Draft(text="Нейминг 10 млн сум, оплата 50/50.", provider="anthropic")
    bot = _FakeBot()

    result = await handler.process_business_message(_message("Сколько стоит нейминг?"), client=bot, mode="live")

    assert result == {"status": "sent", "provider": "anthropic"}
    assert len(bot.calls) == 1
