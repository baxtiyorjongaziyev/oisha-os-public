"""Instagram Direct avto-menejer: maʼlumot yigʻish, lid ochish, sifat belgisi."""
import json
from unittest.mock import AsyncMock, patch

import pytest

from src.services.core.instagram import dm_manager as dm


def _reply(text, **data):
    payload = {f: "" for f in dm.FIELDS}
    payload.update(data)
    return f"{text}\n[LEAD_DATA: {json.dumps(payload, ensure_ascii=False)}]"


@pytest.fixture(autouse=True)
def _clean_state():
    dm._state.clear()
    dm._finalized.clear()
    dm._synced.clear()
    yield
    dm._state.clear()
    dm._finalized.clear()
    dm._synced.clear()


def test_extract_phone_variants():
    assert dm.extract_phone("raqamim +998 90 123 45 67") == "+998901234567"
    assert dm.extract_phone("901234567") == "+998901234567"
    assert dm.extract_phone("12345") == ""


def test_budget_and_quality():
    assert dm.budget_usd("500$") == 500
    assert dm.budget_usd("2 mln so'm") == pytest.approx(2_000_000 / dm.USD_TO_UZS)
    lead = dm.DMLead(data={"budget": "1 mln so'm"})
    assert dm.quality_of(lead) == "past budjet"
    lead.data["budget"] = "1500$"
    assert dm.quality_of(lead) == "tayyor"
    lead.serious = False
    assert dm.quality_of(lead) == "jiddiy emas"


def test_suggest_service_by_activity():
    assert "qadoq" in dm.suggest_service("Kafe ochmoqchiman")
    assert dm.suggest_service("noma'lum") == dm.DEFAULT_SERVICE


def test_hallucinated_phone_is_dropped():
    lead = dm.merge(dm.DMLead(), {"phone": "nomaʼlum"}, "salom")
    assert "phone" not in lead.data


@pytest.mark.asyncio
async def test_incomplete_dialog_does_not_create_lead():
    with patch.object(dm, "generate_reply", AsyncMock(return_value=_reply("Ismingiz?", activity="kafe"))), \
         patch("src.services.core.instagram.lead_qualifier.sync_lead_to_amocrm", AsyncMock()) as sync:
        _, lead, outcome = await dm.handle_dm("1", "kafe uchun logo kerak", [])
    assert outcome is None
    assert lead.data["activity"] == "kafe"
    sync.assert_not_called()


@pytest.mark.asyncio
async def test_complete_dialog_creates_lead_once_and_notifies():
    full = _reply("Rahmat!", name="Ali", phone="+998901234567", activity="kafe", need="logo", budget="1000$")
    with patch.object(dm, "generate_reply", AsyncMock(return_value=full)), \
         patch("src.services.core.instagram.lead_qualifier.sync_lead_to_amocrm", AsyncMock(return_value=77)) as sync, \
         patch("src.services.core.instagram_agent.post_crm_message") as post:
        _, _, outcome = await dm.handle_dm("2", "raqamim 90 123 45 67", [])
        _, _, again = await dm.handle_dm("2", "yana savol", [])
    assert outcome == "created" and again is None
    sync.assert_awaited_once()
    kwargs = sync.await_args.kwargs
    assert kwargs["phone"] == "+998901234567" and kwargs["ig_user_id"] == "2"
    assert "Tavsiya xizmat" in kwargs["details"]
    post.assert_called_once()
    assert "tayyor lid" in post.call_args.args[0] and "77" in post.call_args.args[0]


@pytest.mark.asyncio
async def test_low_budget_is_flagged():
    full = _reply("Rahmat!", name="Vali", phone="+998901234567", activity="doʻkon", need="logo", budget="100 ming so'm")
    with patch.object(dm, "generate_reply", AsyncMock(return_value=full)), \
         patch("src.services.core.instagram.lead_qualifier.sync_lead_to_amocrm", AsyncMock(return_value=5)) as sync, \
         patch("src.services.core.instagram_agent.post_crm_message") as post:
        await dm.handle_dm("3", "901234567", [])
    assert "past budjet" in sync.await_args.kwargs["source"]
    assert "toʻlov qobiliyati past" in post.call_args.args[0]


@pytest.mark.asyncio
async def test_not_serious_flagged_without_lead():
    with patch.object(dm, "generate_reply", AsyncMock(return_value=_reply("Xoʻp", serious=False))), \
         patch("src.services.core.instagram.lead_qualifier.sync_lead_to_amocrm", AsyncMock()) as sync, \
         patch("src.services.core.instagram_agent.post_crm_message") as post:
        _, _, outcome = await dm.handle_dm("4", "hazil", [])
    assert outcome == "not_serious"
    sync.assert_not_called()
    assert "jiddiy boʻlmagan" in post.call_args.args[0]


@pytest.mark.asyncio
async def test_webhook_does_not_send_dm_when_autoreply_off(monkeypatch):
    monkeypatch.delenv("INSTAGRAM_DM_AUTOREPLY", raising=False)
    from src.services.core.instagram import webhook_processor as wp

    with patch.object(dm, "handle_dm", AsyncMock(return_value=("Salom [LEAD_DATA: {}]", dm.DMLead(), None))), \
         patch("src.services.core.instagram_agent.send_ig_reply") as send, \
         patch("src.services.core.instagram_agent.notify_crm"):
        await wp._handle_dm_event("9", "salom", "", None)
    send.assert_not_called()


@pytest.mark.asyncio
async def test_webhook_sends_dm_when_autoreply_on(monkeypatch, tmp_path):
    monkeypatch.setenv("INSTAGRAM_DM_AUTOREPLY", "1")
    monkeypatch.setenv("OISHA_CHAT_DB_PATH", str(tmp_path / "chat.sqlite"))
    from src.services.core.instagram import webhook_processor as wp

    reply = "Qaysi soha uchun? [LEAD_DATA: {\"service_request\": true}]"
    with patch.object(dm, "handle_dm", AsyncMock(return_value=(reply, dm.DMLead(), None))), \
         patch.object(wp, "_get_meta_credentials", return_value=("tok", "")), \
         patch.object(wp, "_mark_ad_sender", AsyncMock(side_effect=lambda s, a: wp._ad_senders.update({s: int(wp.time.time())}))), \
         patch("src.services.core.instagram_agent.send_ig_reply", return_value=True) as send, \
         patch("src.services.core.instagram_agent.notify_crm"):
        await wp._handle_dm_event("9", "logo kerak", "42", None, mid="m1", ad_id="120")
        await wp._handle_dm_event("9", "logo kerak", "42", None, mid="m1", ad_id="120")
    send.assert_called_once_with("9", "Qaysi soha uchun?", "tok")
    wp._ad_senders.pop("9")


@pytest.mark.asyncio
async def test_webhook_skips_non_ad_dm_in_ads_scope(monkeypatch):
    monkeypatch.setenv("INSTAGRAM_DM_AUTOREPLY", "1")
    monkeypatch.delenv("INSTAGRAM_DM_AUTOREPLY_SCOPE", raising=False)
    from src.services.core.instagram import webhook_processor as wp

    reply = "Qaysi soha uchun? [LEAD_DATA: {\"service_request\": true}]"
    with patch.object(dm, "handle_dm", AsyncMock(return_value=(reply, dm.DMLead(), None))), \
         patch.object(wp, "_get_meta_credentials", return_value=("tok", "")), \
         patch.object(wp, "_is_ad_sender", AsyncMock(return_value=False)), \
         patch("src.services.core.instagram_agent.send_ig_reply", return_value=True) as send, \
         patch("src.services.core.instagram_agent.notify_crm"):
        await wp._handle_dm_event("55", "logo kerak", "42", None)
        send.assert_not_called()
        monkeypatch.setenv("INSTAGRAM_DM_AUTOREPLY_SCOPE", "all")
        await wp._handle_dm_event("55", "logo kerak", "42", None)
    send.assert_not_called()


@pytest.mark.asyncio
async def test_ad_referral_expires_after_one_day(monkeypatch):
    from src.services.core.instagram import webhook_events as wp
    from src.database_pool import db_pool

    now = 200000
    monkeypatch.setattr(wp.time, "time", lambda: now)
    monkeypatch.setattr(wp, "_ad_senders", {"sample": now - 86399})
    with patch.object(db_pool, "execute", AsyncMock(return_value=[])) as execute:
        assert await wp._is_ad_sender("sample")
        now += 1
        assert not await wp._is_ad_sender("sample")
        assert execute.call_args.args[1] == ["sample", now - 86400]


@pytest.mark.parametrize("flag", ["false", "null", "1", '"true"'])
def test_service_intent_requires_explicit_boolean(flag):
    reply = "Salom [LEAD_DATA: {\"service_request\": " + flag + "}]"
    assert not dm.can_send_reply(reply, "Salom", [])


def test_dm_fallback_and_repeated_answer_stay_drafts():
    assert not dm.can_send_reply(dm.FALLBACK_REPLY, dm.FALLBACK_REPLY, [])
    tagged = "Qaysi soha? [LEAD_DATA: {\"service_request\": true}]"
    history = [{"role": "assistant", "content": "QAYSI soha 😊"}]
    assert not dm.can_send_reply(tagged, "Qaysi soha?", history)
    assert dm.can_send_reply(tagged, "Qaysi soha?", [])


def test_iter_dm_events_reads_ad_referral_and_skips_echo():
    from src.services.core.instagram import webhook_processor as wp

    entry = {"messaging": [
        {"sender": {"id": "1"}, "message": {"mid": "a", "text": "narx?", "referral": {"source": "ADS", "ad_id": "77"}}},
        {"sender": {"id": "me"}, "message": {"mid": "b", "text": "javob", "is_echo": True}},
        {"sender": {"id": "2"}, "message": {"mid": "c", "text": "salom"}},
    ]}
    assert wp._iter_dm_events(entry) == [("1", "narx?", "a", "77"), ("2", "salom", "c", "")]
    assert wp._extract_dm_events(entry) == [("1", "narx?"), ("2", "salom")]


def test_dm_reply_rate_limit():
    from src.services.core.instagram import webhook_processor as wp

    wp._dm_reply_log.clear()
    assert all(wp.allow_dm_reply("x", now=1000.0) for _ in range(wp.DM_REPLY_LIMIT_PER_HOUR))
    assert wp.allow_dm_reply("x", now=1001.0) is False
    assert wp.allow_dm_reply("x", now=1000.0 + 3601) is True
    wp._dm_reply_log.clear()


@pytest.mark.asyncio
async def test_lead_opens_on_name_and_phone_then_details_append():
    first = _reply("Qaysi sohada?", name="Ali", phone="+998901234567")
    second = _reply("Budjet?", name="Ali", phone="+998901234567", activity="kafe", need="logo")
    third = _reply("Rahmat!", name="Ali", phone="+998901234567", activity="kafe", need="logo", budget="1000$")
    with patch.object(dm, "generate_reply", AsyncMock(side_effect=[first, second, second, third])),          patch("src.services.core.instagram.lead_qualifier.sync_lead_to_amocrm", AsyncMock(return_value=42)) as sync,          patch("src.services.core.instagram_agent.post_crm_message") as post:
        outcomes = [(await dm.handle_dm("7", t, []))[2] for t in ("Ali, 901234567", "kafe, logo", "ha", "1000$")]
    assert outcomes == ["created", "updated", None, "updated"]
    assert sync.await_count == 3  # oʻzgarishsiz xabar amoCRMʼga yozilmaydi
    assert all(c.kwargs["ig_user_id"] == "7" for c in sync.await_args_list)
    assert post.call_count == 2  # yangi lid + toʻliq boʻlganda
    assert "yangi lid" in post.call_args_list[0].args[0]
    assert "tayyor lid" in post.call_args_list[1].args[0]
    details = [c.kwargs["details"] for c in sync.await_args_list]
    assert "Faoliyat: -" in details[0] and "Faoliyat: kafe" in details[1] and "Budjet: 1000$" in details[2]
    sources = [c.kwargs["source"] for c in sync.await_args_list]
    assert "maʼlumot yigʻilmoqda" in sources[0] and "tayyor" in sources[2]


@pytest.mark.asyncio
async def test_sales_notified_when_open_lead_turns_not_serious():
    first = _reply("Qaysi sohada?", name="Ali", phone="+998901234567")
    second = _reply("Xoʻp", name="Ali", phone="+998901234567", serious=False)
    with patch.object(dm, "generate_reply", AsyncMock(side_effect=[first, second])),          patch("src.services.core.instagram.lead_qualifier.sync_lead_to_amocrm", AsyncMock(return_value=3)),          patch("src.services.core.instagram_agent.post_crm_message") as post:
        await dm.handle_dm("11", "Ali 901234567", [])
        await dm.handle_dm("11", "hazillashdim", [])
    assert post.call_count == 2
    assert "jiddiy boʻlmagan" in post.call_args_list[1].args[0]


@pytest.mark.asyncio
async def test_not_serious_with_phone_still_reaches_amocrm():
    reply = _reply("Xoʻp", name="Ali", phone="+998901234567", serious=False)
    with patch.object(dm, "generate_reply", AsyncMock(return_value=reply)),          patch("src.services.core.instagram.lead_qualifier.sync_lead_to_amocrm", AsyncMock(return_value=9)) as sync,          patch("src.services.core.instagram_agent.post_crm_message") as post:
        _, _, outcome = await dm.handle_dm("8", "901234567", [])
    assert outcome == "created"
    assert "jiddiy emas" in sync.await_args.kwargs["source"]
    assert "jiddiy boʻlmagan" in post.call_args.args[0]


# --- Avval suhbat, keyin raqam (egasi, 2026-12-11) ---

def test_phone_ask_waits_for_two_client_answers():
    lead = dm.DMLead()
    assert dm.phone_ask_allowed([], "Patentlash qancha turadi?", lead) is False
    one = [{"role": "user", "content": "Patentlash qancha turadi?"}, {"role": "assistant", "content": "..."}]
    assert dm.phone_ask_allowed(one, "ha, nom tayyor", lead) is False
    two = one + [{"role": "user", "content": "ha, nom tayyor"}, {"role": "assistant", "content": "..."}]
    assert dm.phone_ask_allowed(two, "kafe", lead) is True


def test_phone_ask_allowed_when_client_offers_contact():
    lead = dm.DMLead()
    assert dm.phone_ask_allowed([], "menga qoʻngʻiroq qiling", lead) is True
    assert dm.phone_ask_allowed([], "90 123 45 67", lead) is True


def test_drop_early_phone_ask_keeps_answer_and_tag():
    reply = _reply("Narx xizmat turiga qarab belgilanadi. Raqamingizni qoldiring, qoʻngʻiroq qilamiz.")
    cleaned = dm.drop_early_phone_ask(reply)
    assert "xizmat turiga" in cleaned
    assert "Raqamingiz" not in cleaned
    assert dm.parse_lead_data(cleaned) is not None


def test_drop_early_phone_ask_falls_back_when_nothing_left():
    cleaned = dm.drop_early_phone_ask("Raqamingizni qoldiring, qo'ng'iroq qilib tushuntiramiz")
    assert cleaned == dm.FALLBACK_REPLY


def test_prompt_quotes_list_prices_and_keeps_order():
    assert "narxlari roʻyxatidan" in dm.SYSTEM_PROMPT
    assert "Logo: 8 mln" in dm.SYSTEM_PROMPT
    assert "Dollarda narx aytma" in dm.SYSTEM_PROMPT
    assert "davlat bojlari" in dm.SYSTEM_PROMPT
    assert "AVVAL" in dm.SYSTEM_PROMPT
    assert "Hech qachon oʻzingni tirik odam" in dm.SYSTEM_PROMPT
    assert "raqam" not in dm.FALLBACK_REPLY.lower()


class _FakeRouter:
    def __init__(self, text):
        self.text = text
        self.prompts = []

    async def generate_text(self, prompt, system=None, max_tokens=None, temperature=None, providers=None):
        self.prompts.append(prompt)

        class _R:
            pass

        r = _R()
        r.text = self.text
        return r


@pytest.mark.asyncio
async def test_first_reply_never_asks_for_phone():
    router = _FakeRouter(_reply("Patent 5 mln soʻmdan boshlanadi. Brend nomi tayyormi? Raqamingizni qoldiring."))
    with patch("src.services.utils.free_ai_router.get_free_ai_router", return_value=router):
        text = await dm.generate_reply("Patentlash qancha turadi?", [], dm.DMLead())
    assert "Raqamingiz" not in text
    assert "Patent 5 mln" in text  # roʻyxatdagi narx saqlanadi
    assert "Brend nomi tayyormi?" in text
    assert "hali raqam SOʻRAMA" in router.prompts[0]


@pytest.mark.asyncio
async def test_later_reply_may_ask_for_phone():
    history = [
        {"role": "user", "content": "Patentlash qancha turadi?"},
        {"role": "assistant", "content": "Narx xizmat turiga qarab. Nom tayyormi?"},
        {"role": "user", "content": "ha"},
        {"role": "assistant", "content": "Qaysi sohada?"},
    ]
    router = _FakeRouter(_reply("Rahmat! Raqamingizni yozib qoldirasizmi?"))
    with patch("src.services.utils.free_ai_router.get_free_ai_router", return_value=router):
        text = await dm.generate_reply("kafe", history, dm.DMLead())
    assert "Raqamingiz" in text
    assert "raqam yoki qulay vaqtni" in router.prompts[0]


def test_list_prices_are_kept():
    for service, price in (
        ("Patentlash", "5 mln soʻm"),
        ("Patentlash", "7 000 000 so'm"),
        ("Patent tekshiruvi", "880 ming"),
        ("Logo", "8 mln soʻm"),
    ):
        reply = _reply(f"{service} {price}dan boshlanadi. Brendingiz nomi tayyormi?")
        assert dm.drop_price_figures(reply) == reply


def test_off_list_and_dollar_prices_are_removed():
    for price in ("9 mln soʻm", "3 500 000 so'm", "400$", "1500 dollar", "1,5 mln soʻm"):
        reply = _reply(f"Patentlash {price}dan boshlanadi. Brendingiz nomi tayyormi?")
        cleaned = dm.drop_price_figures(reply)
        assert price not in cleaned
        assert "Brendingiz nomi tayyormi?" in cleaned
        assert cleaned.startswith(dm.PATENT_PRICE_REPLY)
        assert dm.parse_lead_data(cleaned) is not None


def test_decimal_off_list_price_is_caught():
    assert dm.drop_price_figures("Logo 9.8 mln soʻm turadi.") == dm.PRICE_REPLY
    assert dm.drop_price_figures("Logo 1,5 mln soʻm turadi.") == dm.PRICE_REPLY


def test_list_price_of_another_service_is_removed():
    assert dm.drop_price_figures("Logo 440 ming soʻm turadi.") == dm.PRICE_REPLY
    assert dm.drop_price_figures("Naming 10 mln soʻm turadi.") == "Naming 10 mln soʻm turadi."
    assert dm.drop_price_figures("STANDART paket 20 mln soʻm.") == "STANDART paket 20 mln soʻm."


def test_off_list_price_only_reply_becomes_type_based_answer():
    assert dm.drop_price_figures("Logo 6 mln soʻm turadi.") == dm.PRICE_REPLY
    assert dm.drop_price_figures("Logo 8 mln soʻm turadi.") == "Logo 8 mln soʻm turadi."


def test_reply_without_price_is_untouched():
    reply = _reply("Narx xizmat turiga qarab belgilanadi. 2 ta savolim bor: nom tayyormi?")
    assert dm.drop_price_figures(reply) == reply


def test_non_patent_price_uses_type_based_answer():
    assert dm.drop_price_figures("Logo 600$. Sohangiz qanday?", "logo qancha?") == (
        f"{dm.PRICE_REPLY} Sohangiz qanday?"
    )


def test_patent_price_mentions_state_fees():
    assert dm.price_reply_for("Patentlash qancha turadi?") == dm.PATENT_PRICE_REPLY
    assert "davlat bojlari" in dm.PATENT_PRICE_REPLY


@pytest.mark.parametrize("body", [
    "Kalkulyatordan foydalaning",
    "https://www.jonbranding.uz/xizmatlar/patent-kalkulyatori",
    "Калькулятор",
])
def test_no_calculator_in_dm(body):
    tag = ' [LEAD_DATA: {"service_request": true}]'
    assert not dm.can_send_reply(body + tag, body, [])
    assert "patent-kalkulyatori" not in dm.SYSTEM_PROMPT
    assert "tezlashtirilgan tartibda" in dm.SYSTEM_PROMPT
    assert "Savollarni bittadan" in dm.SYSTEM_PROMPT


@pytest.mark.asyncio
async def test_new_messages_do_not_resend_same_automatic_text(monkeypatch, tmp_path):
    from src.services.core.instagram import direct_events
    from src.services.core.instagram import webhook_events as we
    from src.services.core.instagram import webhook_processor as wp

    monkeypatch.setenv("INSTAGRAM_DM_AUTOREPLY", "1")
    monkeypatch.setenv("OISHA_CHAT_DB_PATH", str(tmp_path / "chat.sqlite"))
    we._seen_dm_ids.clear()
    replies = [
        "Brendingiz nomi bormi?",
        "  BRENDINGIZ NOMI bormi!  ",
        "Logotip bo‘yicha yordam beramiz.",
        "Brendingiz nomi bormi?",
    ]
    dm_results = [
        (_reply(body, service_request=True), dm.DMLead(data={"need": "logo"}), None)
        for body in replies
    ]
    with (
        patch.object(dm, "handle_dm", AsyncMock(side_effect=dm_results)),
        patch.object(wp, "_get_meta_credentials", return_value=("tok", "42")),
        patch.object(wp, "_is_ad_sender", AsyncMock(return_value=True)),
        patch.object(direct_events, "capture", AsyncMock()),
        patch("src.services.core.instagram.follow_gate.handle_message", AsyncMock(return_value=False)),
        patch("src.services.core.instagram_agent.send_ig_reply", return_value=True) as send,
        patch("src.services.core.instagram_agent.notify_crm"),
    ):
        for i in range(3):
            await wp._handle_dm_event("dedup-one", f"savol {i}", "42", None, mid=f"dedup-new-{i}")
        await wp._handle_dm_event("dedup-other", "salom", "42", None, mid="dedup-other-mid")
    assert [(call.args[0], call.args[1]) for call in send.call_args_list] == [
        ("dedup-one", "Brendingiz nomi bormi?"),
        ("dedup-one", "Logotip bo‘yicha yordam beramiz."),
        ("dedup-other", "Brendingiz nomi bormi?"),
    ]


async def test_incoming_dm_is_not_counted_as_a_previous_answer():
    from types import SimpleNamespace
    from src.services.core.instagram import webhook_processor as wp

    rows = [
        {"role": "user", "parts": [{"text": "Patent qancha?"}]},
        {"role": "model", "parts": [{"text": "Nom tayyormi?"}]},
    ]

    async def log_message(_db, _user_id, value, is_ai):
        rows.append({"role": "model" if is_ai else "user", "parts": [{"text": value}]})

    db = SimpleNamespace(get_recent_messages=AsyncMock(side_effect=lambda *_a, **_kw: list(rows)))
    result = ("Javob", dm.DMLead(data={"activity": "kafe"}), None)
    with (
        patch.object(wp, "_best_effort_log", side_effect=log_message),
        patch.object(wp, "_record_chat_manager"),
        patch.object(wp, "_get_meta_credentials", return_value=("", "")),
        patch("src.services.core.instagram.follow_gate.handle_message", AsyncMock(return_value=False)),
        patch.object(dm, "autoreply_enabled", return_value=False),
        patch.object(wp, "_is_ad_sender", AsyncMock(return_value=False)),
        patch.object(dm, "handle_dm", AsyncMock(return_value=result)) as handle,
    ):
        await wp._process_dm("user-1", "Ha, tayyor", "", db)

    previous = handle.await_args.args[2]
    assert [entry["content"] for entry in previous] == ["Patent qancha?", "Nom tayyormi?"]
    assert dm.phone_ask_allowed(previous, "Ha, tayyor", dm.DMLead()) is False
