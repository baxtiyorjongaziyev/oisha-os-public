import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest

from src.schedulers.remote_staff_checkin_scheduler import send_remote_checkin
from src.services.core.checkin_composer import compose_checkin, load_context, save_context
from src.services.utils.free_ai_router import ProviderResult

TZ = timezone(timedelta(hours=5))
NOW = datetime(2026, 10, 27, 12, 0, tzinfo=TZ)
ACTIVITY = {
    "total": 3, "answered": 3, "solid": 0, "total_talk_sec": 300,
    "answered_clients": [{"number": "+998910001041", "name": "", "duration": 42}],
}


def run(coro):
    return asyncio.run(coro)


def test_compose_follows_up_on_last_reply_same_day():
    seen = {}

    async def fake(prompt, **kwargs):
        seen["prompt"] = prompt
        seen["temperature"] = kwargs["temperature"]
        return "Namboz aka bilan qayta gaplasha oldingizmi? Farrux akaga eslatma qo'yib qo'ydim 🙂"

    ctx = {"date": "2026-10-27", "last_checkin": "eski xabar", "last_reply": "Намбоз ака банд экан"}
    text = run(compose_checkin("Sigmon", NOW, ACTIVITY, context=ctx, generate=fake))
    assert text.startswith("Namboz aka")
    assert "Намбоз ака банд экан" in seen["prompt"]
    assert "salomlashganmiz: ha" in seen["prompt"]
    assert seen["temperature"] > 0.5


def test_compose_ignores_yesterday_context():
    seen = {}

    async def fake(prompt, **kwargs):
        seen["prompt"] = prompt
        return "Xayrli kun! Bugun birinchi qo'ng'iroqlar qanday ketyapti?"

    ctx = {"date": "2026-10-26", "last_reply": "kechagi javob"}
    run(compose_checkin("Sigmon", NOW, None, context=ctx, generate=fake))
    assert "kechagi javob" not in seen["prompt"]
    assert "salomlashganmiz: yo`q" in seen["prompt"]


def test_compose_returns_none_on_failure_or_bad_length():
    async def boom(prompt, **kwargs):
        raise RuntimeError("down")

    async def tiny(prompt, **kwargs):
        return "ok"

    assert run(compose_checkin("Sigmon", NOW, None, context={}, generate=boom)) is None
    assert run(compose_checkin("Sigmon", NOW, None, context={}, generate=tiny)) is None


def test_context_roundtrip(tmp_path):
    path = str(tmp_path / "ctx.json")
    assert load_context(path) == {}
    save_context({"date": "2026-10-27", "last_reply": "a"}, path)
    save_context({"last_checkin": "b"}, path)
    assert load_context(path) == {"date": "2026-10-27", "last_reply": "a", "last_checkin": "b"}


def test_send_uses_ai_text_and_escapes_html(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    bot = AsyncMock()

    with patch(
        "src.schedulers.remote_staff_checkin_scheduler.fetch_recent_calls_for_rep", return_value=ACTIVITY
    ), patch(
        "src.services.core.checkin_composer.compose_checkin",
        AsyncMock(return_value="3 ta qo'ng'iroq <b>zo'r</b>! Qaysi biri qiziqdi?"),
    ):
        ok = run(send_remote_checkin(bot, now_fn=lambda: NOW, tg_handle="@SigmonJonbranding"))

    assert ok is True
    text = bot.send_message.call_args.args[1]
    assert text.startswith("Sigmon (@SigmonJonbranding), 3 ta")
    assert "&lt;b&gt;" in text and "Assalomu alaykum" not in text
    assert load_context()["last_checkin"] == text


@pytest.mark.parametrize(
    "bad_output",
    [
        "Uzbek Latin script.\n        *   0",
        "Kun oxirlab qoldi, ch",
        "Xayrli tong! Kuningiz unumli",
        'prefix context, but wait - developer prompt says "F',
        "Xayrli tong! Kuningiz unum",
        "is low (only 1 dial in the last hour,",
        "ayblama (blame), help convert",
        "ayblama (blame), help convert.",
        "Xayrli tong! Kunni boshlab olishga",
        "Soat 11 ham bo'libdi,",
        "Shaxsiy gaplarim: gaplashdingizmi?\n\nJavob: Yo`q.\n\nJavob: Yo`q.\n\n8 8 8 8 8.",
        "Bugun natija yaxshi.\nBugun natija yaxshi.",
        "Mijoz bilan 8 8 8 8 8 marta gaplashdingiz.",
        "Go'shakni ko'tarishmagani kay}",
        'system prompt: "Faqat xabar matnini',
        "<think>ichki</think> Bugun ishlar yaxshi.",
    ],
)
def test_compose_rejects_leaked_reasoning_and_truncated_outputs(bad_output):
    seen = {}

    async def fake(prompt, **kwargs):
        seen["max_tokens"] = kwargs["max_tokens"]
        return bad_output

    result = run(compose_checkin("Sigmon", NOW, ACTIVITY, context={}, generate=fake))
    assert seen["max_tokens"] >= 500
    assert result is None


def test_compose_strips_prefix_and_ignores_poisoned_last_checkin():
    seen = {}

    async def fake(prompt, **kwargs):
        seen["prompt"] = prompt
        return "Bugun 3 ta mijoz bilan gaplashibsiz. Qaysi biri tolovga tayyor?"

    poisoned_ctx = {
        "date": "2026-10-27",
        "last_checkin": "Sigmon (<a href='tg://user?id=1'>@SigmonJonbranding</a>), prefix context, but wait - developer prompt says \"F",
    }
    run(compose_checkin("Sigmon", NOW, ACTIVITY, context=poisoned_ctx, generate=fake))
    assert "developer prompt" not in seen["prompt"]
    assert "Sening oldingi xabaring" not in seen["prompt"]

    clean_ctx = {
        "date": "2026-10-27",
        "last_checkin": "Sigmon (<a href='tg://user?id=1'>@SigmonJonbranding</a>), Xayrli tong! Bugun qaysi mijoz bilan gaplashasiz?",
    }
    run(compose_checkin("Sigmon", NOW, ACTIVITY, context=clean_ctx, generate=fake))
    assert "Xayrli tong! Bugun qaysi mijoz bilan gaplashasiz?" in seen["prompt"]
    assert "@SigmonJonbranding" not in seen["prompt"]


def test_compose_rejects_length_truncated_router_result():
    fake_router = AsyncMock()
    fake_router.generate_text = AsyncMock(
        return_value=ProviderResult(
            text="Xayrli tong! Kuningiz unum",
            provider="gemini",
            model="gemini-3.5-flash",
            finish_reason="length",
        )
    )
    with patch("src.services.utils.free_ai_router.get_free_ai_router", return_value=fake_router):
        assert run(compose_checkin("Omeganzerin", NOW, None, context={})) is None


def test_compose_strips_duplicate_seller_prefix():
    async def fake(prompt, **kwargs):
        return "Omeganzerin, tushlikdan keyin qoʻngʻiroqlar qalay ketyapti?"

    out = run(compose_checkin("Omeganzerin", NOW, None, context={}, generate=fake))
    assert out == "tushlikdan keyin qoʻngʻiroqlar qalay ketyapti?"


def test_send_falls_back_to_template_when_ai_leaks_reasoning(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    bot = AsyncMock()

    async def fake_generate(*args, **kwargs):
        return 'prefix context, but wait - developer prompt says "F'

    with patch(
        "src.schedulers.remote_staff_checkin_scheduler.fetch_recent_calls_for_rep",
        return_value=ACTIVITY,
    ), patch("src.services.core.checkin_composer._router_generate", side_effect=fake_generate):
        ok = run(send_remote_checkin(bot, now_fn=lambda: NOW, tg_handle="@SigmonJonbranding"))

    assert ok is True
    sent_text = bot.send_message.call_args.args[1]
    assert "developer prompt" not in sent_text
    assert "Assalomu alaykum, Sigmon" in sent_text


def test_new_day_context_drops_previous_day_reply(tmp_path):
    from src.services.core.checkin_composer import load_context, save_context

    path = str(tmp_path / "ctx.json")
    save_context({"date": "2026-01-04", "last_reply": "kechagi javob"}, path=path)
    save_context({"date": "2026-01-05", "last_checkin": "bugungi savol"}, path=path)
    assert load_context(path) == {"date": "2026-01-05", "last_checkin": "bugungi savol"}
    save_context({"date": "2026-01-05", "last_reply": "bugungi javob"}, path=path)
    assert load_context(path)["last_checkin"] == "bugungi savol"
