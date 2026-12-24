"""Call analysis Telegram alert routes to its own topic via message_thread_id."""
from types import SimpleNamespace

import pytest

from src.services.core.calls import call_notifier
from src.services.call_analytics import recognition


@pytest.fixture(autouse=True)
def isolate_recognition(monkeypatch):
    from collections import deque
    monkeypatch.setattr(recognition, "_RECENT", deque(maxlen=32))


QUOTE = "Qadoq qaysi doʻkonlarda sotiladi"
FIRST = "Qadoq qayerda sotilishini soʻraganingiz menga yoqdi. Dizaynni kim koʻrishini shunday bilib olasiz."
SECOND = "Doʻkon haqida bergan savolingiz suhbatni narxdan mahsulotga burdi."


class FakeBotRuntime:
    def __init__(self):
        self.calls = []

    async def send_message(self, *, chat_id, text, **kwargs):
        self.calls.append({"chat_id": chat_id, "text": text, **kwargs})
        return SimpleNamespace(message_id=1)


@pytest.mark.asyncio
async def test_praise_in_one_existing_report(monkeypatch):
    import src.context as ctx

    bot = FakeBotRuntime()
    monkeypatch.setattr(ctx, "app_ctx", SimpleNamespace(bot_runtime=bot))
    await call_notifier.send_call_analysis_telegram_alert(
        lead_id=1, call_id="synthetic", category="Mijoz", summary="Test",
        client_mood="Ijobiy", next_steps="-", duration_seconds=120,
        manager_name="Test", caller_phone="",
        analysis={"sifat_bahosi": 90, "rubrik_amal_qiladi": True, "ragbat": [FIRST, SECOND]},
    )
    assert len(bot.calls) == 1
    text = bot.calls[0]["text"]
    assert "Test</b>, qadoq" in text and "90/100" in text
    assert QUOTE not in text and "barakalla" not in text
    assert recognition.choose_praise([FIRST + "!", SECOND]) == SECOND


@pytest.mark.parametrize("data", [
    {"sifat_bahosi": 89, "lead_bahosi": 100}, {"sifat_bahosi": 101},
    {"sifat_bahosi": None}, {"sifat_bahosi": "no score"}, {"natija": "rad_etdi"},
    {"rubrik_amal_qiladi": False}, {"client_mood": "salbiy"},
])
def test_no_undeserved_praise(data):
    analysis = {"sifat_bahosi": 98, "ragbat": [FIRST], **data}
    assert not call_notifier.seller_praise("Test", "Mijoz", "", analysis)


def test_praise_only_for_named_seller_and_eligible_call():
    praise = call_notifier.seller_praise
    data = {"overall_score": "95", "ragbat": [FIRST]}
    for name in ("", "105", "Menejer #123", "Nomaʼlum", "Sotuv menejeri"):
        assert not praise(name, "Mijoz", "", data)
    assert not praise("Test", "Jamoa", "", data)
    assert not praise("Test", "Mijoz", "Salbiy", data)
    assert "Test &amp; Co</b>, qadoq" in praise("Test & Co", "Mijoz", "", data)
    assert not praise("Test", "Mijoz", "", {"overall_score": 100})


def test_recognition_is_grounded_and_varies_by_conversation():
    from src.services.call_analytics.normalizer import CallNormalizerMixin

    def analyze(quote, options):
        transcript = "Sotuvchi: " + quote + "? Mijoz: " + "mahsulot " * 50
        data = {
            "category": "Mijoz",
            "rubrik_baholar": {key: 95 for key in recognition_test_stages},
            "ragbat": {"dalil": quote, "variantlar": options},
        }
        return CallNormalizerMixin()._normalise_analysis(data, transcript)["ragbat"]

    from src.services.core.sales_playbook import STAGE_WEIGHTS as recognition_test_stages
    assert analyze(QUOTE, [FIRST, SECOND]) == [FIRST, SECOND]
    other = "Muddatni avval aniqlab olganingiz mijozga reja tuzishda yordam beradi."
    assert analyze("Sizga qaysi muddat qulay", [other]) == [other]
    assert not analyze(QUOTE, [other, "Barakalla, qadoq haqida juda yaxshi gapirdingiz!"])
    assert not recognition.grounded_options({"dalil": QUOTE, "variantlar": [FIRST]}, "Boshqa suhbat")
    assert not recognition.grounded_options({"dalil": QUOTE, "variantlar": [FIRST]}, "Mijoz: " + QUOTE)
    assert not recognition.grounded_options({"dalil": QUOTE, "variantlar": [FIRST]}, "Menejer: Salom.\nXaridor: " + QUOTE)
    assert not analyze(QUOTE, ["Sizning qadoq haqida bergan savolingiz yaxshi."])
    assert not analyze(QUOTE, [FIRST + " @contact", SECOND + " 998901234567"])
    recognition.remember_praise(FIRST)
    recognition.remember_praise(SECOND)
    assert not recognition.choose_praise([FIRST, SECOND])


@pytest.mark.asyncio
async def test_call_alert_uses_dedicated_topic_and_thread_id(monkeypatch):
    bot = FakeBotRuntime()
    monkeypatch.setattr(call_notifier, "app_ctx", SimpleNamespace(bot_runtime=bot), raising=False)

    import src.context as ctx
    monkeypatch.setattr(ctx, "app_ctx", SimpleNamespace(bot_runtime=bot), raising=False)

    from src.settings import settings
    monkeypatch.setattr(settings, "CALL_ANALYSIS_GROUP_ID", -1009000001001, raising=False)
    monkeypatch.setattr(settings, "CALL_ANALYSIS_TOPIC_ID", 548, raising=False)

    await call_notifier.send_call_analysis_telegram_alert(
        lead_id=123,
        call_id="c1",
        category="Boshqa",
        summary="Test xulosa",
        client_mood="Noaniq",
        next_steps="Ertaga uchrashuv",
        duration_seconds=90,
        manager_name="Aziz",
        caller_phone="+998880001015",
        analysis={},
        task_id=None,
    )

    assert len(bot.calls) == 1
    call = bot.calls[0]
    assert call["chat_id"] == -1009000001001
    assert call["message_thread_id"] == 548
    assert "reply_to_message_id" not in call
    assert "Test xulosa" in call["text"]


@pytest.mark.asyncio
async def test_call_alert_defaults_to_call_analysis_topic(monkeypatch):
    bot = FakeBotRuntime()
    import src.context as ctx
    monkeypatch.setattr(ctx, "app_ctx", SimpleNamespace(bot_runtime=bot), raising=False)

    from src.settings import settings
    monkeypatch.setattr(settings, "CALL_ANALYSIS_GROUP_ID", None, raising=False)
    monkeypatch.setattr(settings, "CALL_ANALYSIS_TOPIC_ID", None, raising=False)
    monkeypatch.setattr(settings, "AMOCRM_ALERT_FORWARD_GROUP_ID", -100999, raising=False)
    monkeypatch.setattr(settings, "AMOCRM_ALERT_FORWARD_TOPIC_ID", 443, raising=False)

    await call_notifier.send_call_analysis_telegram_alert(
        lead_id=1, call_id="c2", category="Boshqa", summary="x", client_mood="Noaniq",
        next_steps="-", duration_seconds=10, manager_name="", caller_phone="",
        analysis={}, task_id=None,
    )

    # Lid/vazifa topiclariga tushmaydi: doim qo'ng'iroq tahlili topici (548)
    assert bot.calls[0]["chat_id"] == -1009000001001
    assert bot.calls[0]["message_thread_id"] == 548
