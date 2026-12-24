"""Har izohga AI javobi, reel STT va izohdan ochilgan DM suhbati."""
import json
import re
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.services.core import instagram_agent
from src.services.core.instagram import (
    ai_router, api_helpers, backfill, comment_ai, comment_brain, lead_dialog, lead_qualifier,
    older_posts, reel_transcripts, webhook_processor,
)
from src.services.core.leads import ready_leads
from src.services.utils import free_ai_router

REEL = "https://www.instagram.com/reel/DgYJeqgtWXb/"
OTHER = "https://www.instagram.com/reel/OtherReel01/"


class FakeDB:
    def __init__(self):
        self.kv, self.claims = {}, set()
        self.log_message = AsyncMock()

    async def get_state(self, key, default=None):
        return json.loads(self.kv[key]) if key in self.kv else default

    async def set_state(self, key, value):
        self.kv[key] = json.dumps(value)

    async def is_job_run(self, job, key):
        return (job, key) in self.claims

    async def claim_job_run(self, job, key):
        fresh = (job, key) not in self.claims
        self.claims.add((job, key))
        return fresh


@pytest.fixture
def ig(monkeypatch):
    out = SimpleNamespace(
        dm=MagicMock(return_value=True), ack=MagicMock(return_value=True), crm=MagicMock(),
        chat=MagicMock(return_value=True), amo=AsyncMock(return_value=77),
        ready=AsyncMock(return_value=True), ai=AsyncMock(), stt=AsyncMock(return_value=""), legacy=AsyncMock(return_value="eski AI"),
    )
    monkeypatch.setenv("INSTAGRAM_COMMENT_AI_ENABLED", "1")
    monkeypatch.setenv("INSTAGRAM_LEAD_DIALOG_ENABLED", "1")
    monkeypatch.setattr(lead_dialog, "_readable", True)
    monkeypatch.setattr(lead_dialog, "_next_check", 0.0)
    monkeypatch.setattr(instagram_agent, "send_ig_private_reply", out.dm)
    monkeypatch.setattr(instagram_agent, "reply_to_comment", out.ack)
    monkeypatch.setattr(instagram_agent, "notify_crm", out.crm)
    monkeypatch.setattr(instagram_agent, "generate_comment_reply", out.legacy)
    monkeypatch.setattr(api_helpers, "send_ig_message_payload", out.chat)
    monkeypatch.setattr(lead_qualifier, "sync_lead_to_amocrm", out.amo)
    monkeypatch.setattr(ready_leads, "add_ready_lead", out.ready)
    monkeypatch.setattr(comment_brain, "_ask", out.ai)
    monkeypatch.setattr(reel_transcripts, "_transcribe", out.stt)
    monkeypatch.setattr(backfill, "_REPLY_THROTTLE_SEC", 0)
    for module, name in ((backfill, "_campaign_media"), (comment_ai, "_ai_retry_at"),
                         (lead_dialog, "_next_poll"), (older_posts, "_settled"), (reel_transcripts, "_retry_at")):
        monkeypatch.setattr(module, name, {})
    monkeypatch.setattr(older_posts, "_cursor", "")
    monkeypatch.setattr(comment_ai, "_alerted", set())
    webhook_processor._auto_reply_log.clear()
    return out


async def scan(monkeypatch, db, text, permalink=OTHER, cid="c1", uid="u1", days=0):
    written = datetime.now(timezone.utc) - timedelta(days=days)
    comment = {"id": cid, "text": text, "from": {"id": uid, "username": "ali"},
               "timestamp": written.strftime("%Y-%m-%dT%H:%M:%S+0000"), "replies": {"data": []}}
    monkeypatch.setattr(backfill, "InstagramGraphClient", lambda: SimpleNamespace(
        configured=True, access_token="test-token", instagram_account_id="own",
        list_media=lambda **kw: {"ok": True, "data": [{"id": "m", "permalink": permalink, "caption": "Matn"}]}))
    monkeypatch.setattr(backfill, "_fetch_media_comments", lambda *a: [comment])
    return await backfill.backfill_unanswered_comments(db)


async def test_disabled_by_default(monkeypatch, ig):
    monkeypatch.delenv("INSTAGRAM_COMMENT_AI_ENABLED")
    await scan(monkeypatch, FakeDB(), "Zoʻr video")
    ig.legacy.assert_awaited_once()
    ig.ai.assert_not_awaited()


async def test_question_is_answered_from_transcript(monkeypatch, ig):
    ig.stt.return_value = "Brendni firma ochmasdan ham patentlash mumkin"
    ig.ai.return_value = {"tur": "savol", "public": "Ha, firma ochmasdan ham mumkin.", "dm": "Nomingiz tayyormi?"}
    db = FakeDB()
    await scan(monkeypatch, db, "Firmasiz boʻladimi?")
    await scan(monkeypatch, db, "Firmasiz boʻladimi?")
    ig.dm.assert_called_once_with("c1", "Assalomu alaykum! Nomingiz tayyormi?", "test-token")
    ig.ack.assert_called_once_with("c1", "Ha, firma ochmasdan ham mumkin. " + comment_ai.ALSO_DM, "test-token")
    ig.stt.assert_awaited_once()
    context = ig.ai.await_args[0][1]["video"]
    assert context.startswith("Matn") and "patentlash mumkin" in context


async def test_stt_failure_falls_back_to_caption(monkeypatch, ig):
    ig.stt.side_effect = RuntimeError("stt down")
    ig.ai.return_value = {"tur": "fikr", "public": "Rahmat, foydali boʻlsa xursandman."}
    db = FakeDB()
    await scan(monkeypatch, db, "Zoʻr video")
    assert ig.ai.await_args[0][1]["video"] == "Matn"
    ig.ack.assert_called_once()
    assert not any(k.startswith("ig_reel_stt") for k in db.kv)


async def test_lead_gets_one_dm_then_ack(monkeypatch, ig):
    order = []
    ig.dm.side_effect = lambda *a: order.append("dm") or True
    ig.ack.side_effect = lambda *a: order.append("ack") or True
    ig.ai.return_value = {"tur": "lead", "dm": "Assalomu alaykum! Fast-food qaysi shaharda ochiladi?"}
    db = FakeDB()
    await scan(monkeypatch, db, "Menga fast-food uchun nom kerak")
    await scan(monkeypatch, db, "Menga fast-food uchun nom kerak")
    assert order == ["dm", "ack"]
    await scan(monkeypatch, db, "Yana bitta savol", cid="c2")
    assert order == ["dm", "ack", "ack"]  # suhbat ochiq: ikkinchi DM yoʻq, izohda Directʼga chaqiriladi
    assert ig.ack.call_args[0][1] == comment_ai.DM_INVITE
    assert await lead_dialog.has_dialog(db, "u1")


@pytest.mark.parametrize("text", ["Bredn", "Бренд", "Brend🔥🔥", "Birend", "BREND+", "+"])
async def test_misspelled_keyword_is_lead_without_ai(ig, text):
    assert await comment_brain.decide_comment(text, "") == comment_brain.Decision("lead", dm=comment_brain.OPENER)
    ig.ai.assert_not_awaited()


async def test_campaign_keyword_opens_dialog(monkeypatch, ig):
    db = FakeDB()
    await scan(monkeypatch, db, "BRAND", permalink=REEL)
    ig.dm.assert_called_once()
    assert (await db.get_state("ig_lead_dialogs"))["u1"]["sent"] == [ig.dm.call_args[0][1]]


async def test_dialog_flag_off_sends_one_dm_and_reads_nothing(monkeypatch, ig):
    monkeypatch.delenv("INSTAGRAM_LEAD_DIALOG_ENABLED")
    db = FakeDB()
    await scan(monkeypatch, db, "Bredn")
    await scan(monkeypatch, db, "Brend", cid="c2")
    ig.dm.assert_called_once()
    assert "odam kutib oladi" in ig.crm.call_args_list[0][0][4]
    assert not await lead_dialog.has_dialog(db, "u1")
    read = await poll(monkeypatch, await dialog_db_raw(), ("b", True, "901234567", 60))
    read.assert_not_called()


async def test_comments_without_author_do_not_block_each_other(monkeypatch, ig):
    ig.ai.return_value = {"tur": "lead", "dm": "Nom bormi?"}
    db = FakeDB()
    await scan(monkeypatch, db, "Logo kerak", uid="")
    await scan(monkeypatch, db, "Menga nom kerak", cid="c2", uid="")
    assert ig.dm.call_count == 2
    assert not await lead_dialog.has_dialog(db, "")


async def dialog_db_raw():
    db = FakeDB()
    await db.set_state("ig_lead_dialogs", {"u1": {"seen": 0}})
    return db


@pytest.mark.parametrize("text,data,expected", [
    ("BRAND ATLAS qahvaxona", {"nom": "ATLAS", "soha": "qahvaxona"},
     "Assalomu alaykum! Brend nomi «ATLAS», sohasi qahvaxona, toʻgʻrimi?"),
    ("BRAND ATLAS", {"nom": "ATLAS"}, "Assalomu alaykum! «ATLAS» qaysi sohada ishlaydi?"),
    ("BRAND ATLAS", {"nom": "TOʻQIMA", "dm": ""}, comment_brain.OPENER),
    ("BRAND qahvaxona", {"nom": "BRAND", "soha": "qahvaxona", "dm": "Qahvaxonaga nom bormi?"},
     "Assalomu alaykum! Qahvaxonaga nom bormi?"),
    ("Menga nom kerak", {"dm": "Ha, boʻladi."}, comment_brain.OPENER),
    # gapida boshqa ehtiyoj ham bor: tayyor qolip emas, izohiga mos savol ketadi
    ("SOFIYA TEXTILE nomli firmamiz bor, logotipni yangilamoqchimiz",
     {"nom": "SOFIYA TEXTILE", "dm": "Hozirgi logotipingizning nimasi yoqmayapti?"},
     "Assalomu alaykum! Hozirgi logotipingizning nimasi yoqmayapti?"),
    ("SOFIYA TEXTILE nomli firmamiz bor, logotipni yangilamoqchimiz", {"nom": "SOFIYA TEXTILE", "dm": "Ha."},
     "Assalomu alaykum! «SOFIYA TEXTILE» qaysi sohada ishlaydi?"),
])
async def test_name_and_field_are_separated(monkeypatch, ig, text, data, expected):
    ig.ai.return_value = {"tur": "lead", **data}
    await scan(monkeypatch, FakeDB(), text, permalink=REEL)
    assert ig.dm.call_args[0][1] == expected


@pytest.mark.parametrize("text,data,dm,ack", [
    ("Sizlarda qimmat ekan", {"tur": "etiroz", "dm": "Tushunaman. Sizga nima kerak: nom, logo yoki patent?"},
     "Assalomu alaykum! Tushunaman. Sizga nima kerak: nom, logo yoki patent?", comment_ai.OBJECTION_ACK),
    ("Rossiyada ham himoya qiladimi?", {"tur": "savol", "public": "", "dm": "Nomingiz Oʻzbekistonda roʻyxatdan oʻtganmi?"},
     "Assalomu alaykum! Nomingiz Oʻzbekistonda roʻyxatdan oʻtganmi?", comment_ai.PUBLIC_ACK),
    ("Tekshirish pullikmi?", {"tur": "savol", "public": "Bepul tekshirib beramiz."},  # filtr oʻtkazmagan javob
     comment_brain.OPENER, comment_ai.PUBLIC_ACK),
])
async def test_oisha_takes_doubts_and_open_questions_to_direct(monkeypatch, ig, text, data, dm, ack):
    """Egasi (2026-12-23): «Sotuvchilarga qoldirmasin, oʻzi sotuvgacha olib kelsin»."""
    ig.ai.return_value = data
    await scan(monkeypatch, FakeDB(), text)
    assert ig.dm.call_args[0][1] == dm
    assert ig.ack.call_args[0][1] == ack
    ig.crm.assert_not_called()


@pytest.mark.parametrize("kind,ack", [
    ("eʼtiroz", comment_ai.OBJECTION_ACK),  # model tutuq belgisi bilan yozsa ham
    ("savol", comment_ai.PUBLIC_ACK),
])
async def test_only_a_buyer_is_asked_for_a_phone(monkeypatch, ig, kind, ack):
    """Ishonmagan yoki shunchaki soʻragan odamdan ochiq izohda darrov raqam soʻralmaydi."""
    monkeypatch.delenv("INSTAGRAM_LEAD_DIALOG_ENABLED")
    ig.ai.return_value = {"tur": kind, "dm": "Tushunaman. Qaysi biri qimmat tuyuldi?"}
    await scan(monkeypatch, FakeDB(), "Qimmat ekan")
    assert ig.ack.call_args[0][1] == ack
    ig.dm.assert_called_once()


async def test_failed_dm_keeps_the_public_answer(monkeypatch, ig):
    ig.dm.return_value = False
    ig.ai.return_value = {"tur": "savol", "public": "Ha, mumkin.", "dm": "Nomingiz tayyormi?"}
    await scan(monkeypatch, FakeDB(), "Firmasiz boʻladimi?")
    assert ig.ack.call_args[0][1] == "Ha, mumkin."
    assert "DM YUBORILMADI" in ig.crm.call_args[0][4]


async def test_complaint_still_reaches_a_person(monkeypatch, ig):
    ig.ai.return_value = {"tur": "jamoa", "public": "Uzr", "dm": "Qaysi loyiha?"}
    await scan(monkeypatch, FakeDB(), "Pulini olib, ikki oydan beri logo yoʻq")
    ig.ack.assert_not_called()
    ig.dm.assert_not_called()
    assert "qoʻlda javob" in ig.crm.call_args[0][4]


async def test_spam_is_ignored(monkeypatch, ig):
    ig.ai.return_value = {"tur": "spam", "public": "Rahmat"}
    await scan(monkeypatch, FakeDB(), "Kredit olish uchun yozing")
    for mock in (ig.ack, ig.dm, ig.crm):
        mock.assert_not_called()


async def test_ai_outage_sends_nothing_and_keeps_comment(monkeypatch, ig):
    ig.ai.return_value = None
    db = FakeDB()
    await scan(monkeypatch, db, "Qanday qilsam boʻladi?")
    await scan(monkeypatch, db, "Qanday qilsam boʻladi?")
    ig.ai.assert_awaited_once()
    assert not db.claims
    ig.ack.assert_not_called()
    ig.legacy.assert_not_awaited()


async def test_old_comment_is_invited_to_direct(monkeypatch, ig):
    """Meta 7 kundan eski izohga DM bermaydi: odam javobsiz qolmaydi, ochiq izohda chaqiriladi."""
    await scan(monkeypatch, FakeDB(), "Brend", days=8)
    ig.dm.assert_not_called()
    assert ig.ack.call_args[0][1] == comment_ai.DM_INVITE
    ig.crm.assert_not_called()


async def test_failed_dm_invites_and_tells_the_team(monkeypatch, ig):
    ig.dm.return_value = False
    ig.ai.return_value = {"tur": "lead", "dm": "Nom bormi?"}
    await scan(monkeypatch, FakeDB(), "Menga brend nomi kerak")
    assert ig.ack.call_args[0][1] == comment_ai.DM_INVITE
    assert "DM YUBORILMADI" in ig.crm.call_args[0][4]


async def test_webhook_leaves_comments_to_single_path(ig):
    value = {"id": "c1", "text": "Brend", "from": {"id": "u1"}, "media": {"id": "m"}}
    await webhook_processor._handle_comment_event({"field": "comments", "value": value}, "own", "own", "t", FakeDB())
    for call in (ig.dm, ig.ack, ig.crm, ig.legacy):
        call.assert_not_called()


def test_ai_path_needs_backfill(monkeypatch, ig):
    assert comment_ai.comment_ai_enabled()
    monkeypatch.setenv("IG_COMMENT_BACKFILL_ENABLED", "0")
    assert not comment_ai.comment_ai_enabled()


async def test_campaign_keyword_twice_sends_one_dm(monkeypatch, ig):
    db = FakeDB()
    await scan(monkeypatch, db, "BRAND", permalink=REEL)
    await scan(monkeypatch, db, "BRAND", permalink=REEL, cid="c2")
    ig.dm.assert_called_once()
    assert ig.ack.call_args[0][1] == comment_ai.DM_INVITE


async def test_old_campaign_comment_is_invited_to_direct(monkeypatch, ig):
    await scan(monkeypatch, FakeDB(), "BRAND", permalink=REEL, days=8)
    ig.dm.assert_not_called()
    assert ig.ack.call_args[0][1] == comment_ai.DM_INVITE


async def test_handled_comment_does_not_call_ai_again(monkeypatch, ig):
    ig.ai.return_value = {"tur": "spam"}
    db = FakeDB()
    await scan(monkeypatch, db, "Arzon obuna")
    await scan(monkeypatch, db, "Arzon obuna")
    ig.ai.assert_awaited_once()


async def test_rate_limited_question_goes_to_team(monkeypatch, ig):
    ig.ai.return_value = {"tur": "savol", "public": "Ha, mumkin."}
    monkeypatch.setattr(webhook_processor, "allow_auto_reply", lambda uid: False)
    await scan(monkeypatch, FakeDB(), "Firmasiz boʻladimi?")
    ig.ack.assert_not_called()
    assert "CHEKLOVI" in ig.crm.call_args[0][4]


@pytest.mark.parametrize("text", ["👏👏👏👏", "Biznes sizniki bolsa patenti ham sizniki bolsin!!!🔥"])
@pytest.mark.parametrize("limited", [True, False])
async def test_unanswered_opinion_does_not_reach_sales_group(monkeypatch, ig, text, limited):
    """Fikr va emoji lid emas: limit tugasa ham, javob chiqmasa ham sotuv guruhiga yozilmaydi."""
    ig.ai.return_value = {"tur": "fikr", "public": "Toʻgʻri aytasiz."}
    ig.ack.return_value = False
    monkeypatch.setattr(webhook_processor, "allow_auto_reply", lambda uid: not limited)
    await scan(monkeypatch, FakeDB(), text)
    assert ig.ack.called is not limited
    ig.crm.assert_not_called()


async def test_refusal_with_phone_is_not_saved(monkeypatch, ig):
    db = await dialog_db()
    await poll(monkeypatch, db, ("b", True, "Bezovta qilmang, 90 123 45 67 ga yozmang", 60))
    ig.amo.assert_not_called()
    assert ig.chat.call_args[0][1] == lead_dialog.NO_PRESSURE


async def test_old_team_message_does_not_stop_dialog(monkeypatch, ig):
    db = await dialog_db()
    await poll(monkeypatch, db, ("a", False, "Oʻtgan oydagi javob", 90000), ("b", True, "90 123 45 67", 60))
    ig.amo.assert_called_once()


@pytest.mark.parametrize("text", [
    "Bepul tekshirib beramiz.", "Narxi 500 ming", "Havola: https://x.uz", "Nomi nima? Sohasi nima?",
    "Bir. Ikki. Uch. Toʻrt.", "a" * 201, "", None, "100% oʻtadi.", "Brend yaratmoqchimisiz?", "Konsepsiya bormi?",
    "Yoʻq, robot emasman.", "Men Claude modeliman.", "10 kun ichida tayyor boʻladi.", "2 haftada toʻliq qilib beramiz.",
])
def test_unsafe_or_long_text_is_rejected(text):
    assert comment_brain.clean_reply(text) == ""


@pytest.mark.parametrize("text", [
    "Ofisimiz Toshkentda, Shahrisabz koʻchasi 25. Nima boʻyicha kelmoqchisiz?",
    "Muddat ish hajmiga bogʻliq. Sizga nima kerak: nom, logo, qadoq yoki patent?",
    "Yarmi ish boshida, yarmi natija tasdiqlangach toʻlanadi. Sizga nima kerak?",
])
def test_facts_about_us_pass_the_filter(text):
    assert comment_brain.clean_reply(text) == text


def test_emoji_is_stripped():
    assert comment_brain.clean_reply("Rahmat 😊 Foydali boʻlsa, xursandman.") == "Rahmat Foydali boʻlsa, xursandman."


@pytest.mark.parametrize("text,phone", [
    ("90 123 45 67", "+998901234567"), ("+998 (33) 123-45-67 ga yozing", "+998331234567"),
    ("998901234567", "+998901234567"), ("+7 912 345 67 89", "+79123456789"),
    ("2026 yil 12 dekabr", ""), ("STIR 301234567", ""), ("123", ""),
])
def test_extract_phone(text, phone):
    assert lead_dialog.extract_phone(text) == phone


async def dialog_db(**changes):
    db = FakeDB()
    await lead_dialog.open_dialog(db, "u1", "ali", "m", "Matn", "Brend", "Salom")
    state = await db.get_state("ig_lead_dialogs")
    state["u1"].update(opened=time.time() - 7200, seen=time.time() - 7200, **changes)
    await db.set_state("ig_lead_dialogs", state)
    return db


async def poll(monkeypatch, db, *messages):
    """messages: (id, mijozmi, matn, necha soniya oldin)."""
    thread = [{"id": i, "client": c, "text": t, "ts": time.time() - ago} for i, c, t, ago in messages]
    read = MagicMock(return_value=sorted(thread, key=lambda m: m["ts"]))
    monkeypatch.setattr(lead_dialog, "fetch_thread", read)
    lead_dialog._next_poll.clear()
    await lead_dialog.poll_dialogs(db, "test-token")
    return read


async def test_phone_goes_to_crm_and_team(monkeypatch, ig):
    db = await dialog_db()
    await poll(monkeypatch, db, ("a", False, "Salom", 7200), ("b", True, "Mana 90 123 45 67", 60))
    assert ig.amo.call_args[0][1] == "+998901234567"
    ready = ig.ready.await_args.kwargs
    assert (ready["client_id"], ready["phone"], ready["amo_id"]) == ("u1", "+998901234567", 77)
    ig.crm.assert_not_called()  # guruhga faqat tayyor lid kartasi chiqadi
    ig.chat.assert_called_once_with({"id": "u1"}, lead_dialog.THANKS, "test-token", "Lead DM")
    assert not await lead_dialog.has_dialog(db, "u1")


async def test_lead_survives_crm_and_ready_store_failure(monkeypatch, ig):
    ig.amo.return_value = None
    ig.ready.side_effect = RuntimeError("db")
    await poll(monkeypatch, await dialog_db(), ("b", True, "901234567", 60))
    assert "TUSHMADI" in ig.crm.call_args[0][4] and "+998901234567" in ig.crm.call_args[0][4]


async def test_dialog_continues_then_asks_phone_once(monkeypatch, ig):
    db = await dialog_db()
    ig.ai.return_value = {"amal": "javob", "text": "Qaysi sohada?"}
    first = [("a", False, "Salom", 7200), ("b", True, "Oʻylayapman", 100)]
    await poll(monkeypatch, db, *first)
    await poll(monkeypatch, db, *first, ("c", False, "Qaysi sohada?", 90))
    assert ig.chat.call_count == 1
    ig.ai.return_value = {"amal": "telefon", "text": "Telefon raqamingizni yozasizmi?"}
    second = [*first, ("c", False, "Qaysi sohada?", 90), ("d", True, "Qahvaxona", 60)]
    await poll(monkeypatch, db, *second)
    assert ig.chat.call_args[0][1] == "Telefon raqamingizni yozasizmi?"
    await poll(monkeypatch, db, *second, ("e", False, "Telefon raqamingizni yozasizmi?", 50), ("f", True, "Nega?", 30))
    assert ig.chat.call_args[0][1] == lead_dialog.TO_TEAM  # ikkinchi marta soʻralmaydi


@pytest.mark.parametrize("text,reply", [
    ("Operator bilan gaplashsam boʻladimi", lead_dialog.TO_TEAM), ("Оператор керак", lead_dialog.TO_TEAM),
    ("Kerak emas, rahmat", lead_dialog.NO_PRESSURE), ("", lead_dialog.TO_TEAM),
])
async def test_handoff_and_refusal_close_dialog(monkeypatch, ig, text, reply):
    db = await dialog_db()
    await poll(monkeypatch, db, ("b", True, text, 60))
    assert ig.chat.call_args[0][1] == reply
    ig.crm.assert_called_once()
    ig.ai.assert_not_awaited()
    assert not await lead_dialog.has_dialog(db, "u1")


async def test_human_reply_stops_automation(monkeypatch, ig):
    db = await dialog_db()
    await poll(monkeypatch, db, ("a", False, "Salom, men Baxtiyorman", 90), ("b", True, "Ha", 60))
    ig.chat.assert_not_called()
    assert not await lead_dialog.has_dialog(db, "u1")


async def test_24h_window_and_typing_pause(monkeypatch, ig):
    db = await dialog_db()
    await poll(monkeypatch, db, ("b", True, "Ha", 5))
    ig.chat.assert_not_called()
    assert await lead_dialog.has_dialog(db, "u1")
    state = await db.get_state("ig_lead_dialogs")
    state["u1"]["seen"] = time.time() - 48 * 3600
    await db.set_state("ig_lead_dialogs", state)
    await poll(monkeypatch, db, ("b", True, "Ha", 24 * 3600))
    ig.chat.assert_not_called()
    assert "24 SOAT" in ig.crm.call_args[0][4]


async def test_only_dialogs_opened_from_comments_are_read(monkeypatch, ig):
    read = await poll(monkeypatch, FakeDB(), ("b", True, "Salom", 60))
    read.assert_not_called()


async def test_interrupted_answer_is_not_resent(monkeypatch, ig):
    db = await dialog_db()
    db.claims.add(("ig_lead_dm", "b"))
    await poll(monkeypatch, db, ("b", True, "901234567", 60))
    ig.chat.assert_not_called()
    assert "UZILDI" in ig.crm.call_args[0][4]


def test_fetch_thread_reads_one_user(monkeypatch):
    resp = MagicMock(status_code=200)
    resp.json.return_value = {"data": [{"messages": {"data": [
        {"id": "2", "created_time": "2026-12-04T10:01:00+0000", "from": {"id": "u1"}, "message": "Ha"},
        {"id": "1", "created_time": "2026-12-04T10:00:00+0000", "from": {"id": "own"}, "message": "Salom"},
    ]}}]}
    get = MagicMock(return_value=resp)
    monkeypatch.setattr(lead_dialog.requests, "get", get)
    assert [(m["id"], m["client"]) for m in lead_dialog.fetch_thread("u1", "t")] == [("1", False), ("2", True)]
    assert get.call_args[1]["params"]["user_id"] == "u1"


SPEECH = "Firma ochmasdan ham brendni oʻz nomingizga roʻyxatdan oʻtkazish mumkin"


@pytest.mark.parametrize("provider,model,speech,expected", [
    ("groq", "whisper-large-v3", SPEECH, SPEECH), ("cloudflare", "@cf/openai/whisper", SPEECH, None),
    ("groq", "whisper-large-v3", "Hey! Hey! BOOM!", ""), ("groq", "whisper-large-v3", "۱۹ ۱۹ ۴ ۱۹ ۲۹ ۲۲ ۱۲ ۲ ۱ Pada", ""),
])
async def test_transcribe_rejects_untrusted_text(monkeypatch, provider, model, speech, expected):
    router = SimpleNamespace(transcribe_audio=AsyncMock(
        return_value=free_ai_router.ProviderResult(speech, provider, model)))
    monkeypatch.setattr(ai_router, "get_instagram_router", lambda: router)
    monkeypatch.setattr(reel_transcripts, "_download", lambda *a: True)
    monkeypatch.setattr(reel_transcripts, "_extract_audio", lambda *a: b"mp3")
    assert await reel_transcripts._transcribe("m", "t") == expected


async def test_comment_is_not_echoed(monkeypatch, ig):
    ig.ai.return_value = {"tur": "fikr", "public": "Menda ham shunaqa boʻlgan."}
    await scan(monkeypatch, FakeDB(), "Menda ham shunaqa boʻlgan")
    ig.ack.assert_not_called()


def test_instagram_uses_tested_models_only():
    router = ai_router.get_instagram_router()
    assert router.settings.GROQ_TEXT_MODEL == "openai/gpt-oss-120b"
    assert router.settings.GROQ_WHISPER_MODEL == "whisper-large-v3"
    assert "cloudflare" not in ai_router.TEXT_PROVIDERS
    assert router is not free_ai_router.get_free_ai_router()


@pytest.mark.parametrize("topic,threads", [(1, [None]), (None, [None]), (55, [55, None])])
def test_crm_message_reaches_general_topic(monkeypatch, topic, threads):
    sent = []

    def post(url, json, timeout):
        sent.append(json.get("message_thread_id"))
        bad = "message_thread_id" in json
        return SimpleNamespace(status_code=400 if bad else 200, text="message thread not found" if bad else "")

    monkeypatch.setattr(instagram_agent, "settings", SimpleNamespace(
        CRM_GROUP_ID=-100, CRM_TOPIC_ID=topic, BOT_TOKEN=SimpleNamespace(get_secret_value=lambda: "x")))
    monkeypatch.setattr(instagram_agent.requests, "post", post)
    instagram_agent.notify_crm("Instagram", "ali", "u1", "Brend", "javob")
    assert sent == threads


def stamp(minutes_ago):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%S+0000")


async def scan_thread(monkeypatch, db, *replies, permalink=OTHER):
    """replies: (id, muallif, matn, necha daqiqa oldin). Asosiy izohga bot javob bergan."""
    ack = {"id": "ack", "from": {"id": "own"}, "text": comment_ai.PUBLIC_ACK, "timestamp": stamp(1)}
    data = [{"id": i, "from": {"id": u, "username": u}, "text": t, "timestamp": stamp(ago)} for i, u, t, ago in replies]
    comment = {"id": "top", "text": "Brand", "from": {"id": "u0"}, "timestamp": stamp(90), "replies": {"data": [ack, *data]}}
    monkeypatch.setattr(backfill, "InstagramGraphClient", lambda: SimpleNamespace(
        configured=True, access_token="test-token", instagram_account_id="own",
        list_media=lambda **kw: {"ok": True, "data": [{"id": "m", "permalink": permalink, "caption": "Matn"}]}))
    monkeypatch.setattr(backfill, "_fetch_media_comments", lambda *a: [comment])
    return await backfill.backfill_unanswered_comments(db)


@pytest.mark.parametrize("permalink", [REEL, OTHER])
async def test_keyword_inside_thread_gets_one_dm(monkeypatch, ig, permalink):
    db = FakeDB()
    for _ in range(2):
        await scan_thread(monkeypatch, db, ("r1", "u1", "Brand", 10), permalink=permalink)
    ig.dm.assert_called_once()
    assert ig.dm.call_args[0][0] == ig.ack.call_args[0][0] == "r1"


@pytest.mark.parametrize("kind", ["savol", "etiroz", "fikr", "jamoa", "spam"])
@pytest.mark.parametrize("public", ["Ha, toʻgʻri.", ""])
async def test_people_talking_in_thread_are_left_alone(monkeypatch, ig, kind, public):
    ig.ai.return_value = {"tur": kind, "public": public, "dm": "Nomingiz bormi?"}
    db = FakeDB()
    for _ in range(2):
        await scan_thread(monkeypatch, db, ("r1", "u1", "Toʻgʻri aytasiz", 10))
    ig.ai.assert_awaited_once()
    for call in (ig.dm, ig.ack, ig.crm):
        call.assert_not_called()


@pytest.mark.parametrize("replies", [
    [("r1", "u1", "Brand", 10), ("r2", "own", "Sizga oʻzim yozaman", 5)],  # jamoa javob bergan
    [("r1", "u1", "Brand", 8 * 1440)],  # DM oynasi oʻtgan
    [("r1", "own", "Brand", 10)],
])
async def test_handled_old_and_own_thread_replies_are_skipped(monkeypatch, ig, replies):
    await scan_thread(monkeypatch, FakeDB(), *replies)
    ig.dm.assert_not_called()


OUR_ANSWER = ("a1", "own", "Buni Expert tekshiruv orqali bilib olasiz.", 30)


async def test_follow_up_under_our_answer_is_continued(monkeypatch, ig):
    """Javobimiz ostiga yozilgan savol tashlab ketilmaydi, model oldingi gapni ham koʻradi."""
    ig.ai.return_value = {"tur": "savol", "public": "", "dm": "Qaysi nomni tekshirmoqchisiz?"}
    db = FakeDB()
    for _ in range(2):
        await scan_thread(monkeypatch, db, OUR_ANSWER, ("r1", "u0", "Qayerda tekshirsam boʻladi?", 10))
    ig.ai.assert_awaited_once()
    assert ig.ai.await_args[0][1]["suhbat"] == ["odam: Brand", "biz: " + OUR_ANSWER[2]]
    ig.dm.assert_called_once_with("r1", "Assalomu alaykum! Qaysi nomni tekshirmoqchisiz?", "test-token")
    ig.ack.assert_called_once()


@pytest.mark.parametrize("kind,replied,alerted", [
    ("savol", 1, 0), ("etiroz", 1, 0), ("lead", 1, 0), ("jamoa", 0, 1), ("fikr", 0, 0), ("spam", 0, 0),
])
async def test_what_happens_to_each_follow_up(monkeypatch, ig, kind, replied, alerted):
    """«Rahmat» deb yozganga qayta javob yoʻq, shikoyat odamga boradi, qolganini Oisha davom ettiradi."""
    ig.ai.return_value = {"tur": kind, "public": "", "dm": "Nomingiz bormi?"}
    await scan_thread(monkeypatch, FakeDB(), OUR_ANSWER, ("r1", "u0", "Qanday qilib?", 10))
    assert (ig.dm.call_count, ig.ack.call_count, ig.crm.call_count) == (replied, replied, alerted)


@pytest.mark.parametrize("author,text,between,to_us", [
    ("u0", "Qayerda tekshirsam boʻladi?", (), True),
    ("u5", "@baxtiyorjongaziyev menga ham kerakmi?", (("m1", "u7", "Zoʻr", 20),), True),
    ("u5", "@u0 siz qaysi sohadasiz?", (), False),  # boshqa odamga yozilgan
    ("u5", "Siz qaysi sohadasiz?", (("m1", "u0", "Rahmat", 20),), False),
])
async def test_only_messages_written_to_us_are_continued(monkeypatch, ig, author, text, between, to_us):
    ig.ai.return_value = {"tur": "savol", "public": "Expert tekshiruvda bilinadi.", "dm": "Nomingiz bormi?"}
    await scan_thread(monkeypatch, FakeDB(), OUR_ANSWER, *between, ("r1", author, text, 10))
    for mock in (ig.ack, ig.dm):
        assert ("r1" in [c[0][0] for c in mock.call_args_list]) is to_us


async def test_direct_invitation_is_not_repeated_in_a_thread(monkeypatch, ig):
    """Directʼga chaqirilgan odam yana izohda yozsa, xuddi shu gap qaytarilmaydi, jamoa biladi."""
    ig.ai.return_value = {"tur": "savol", "public": "", "dm": "Nomingiz bormi?"}
    db = FakeDB()
    await comment_ai.open_dialog(db, "u0", "ali", "m", "", "Narxi?", "Nomingiz bormi?")
    invited = ("a1", "own", comment_ai.DM_INVITE, 30)
    await scan_thread(monkeypatch, db, invited, ("r1", "u0", "Shu yerda ayting", 10))
    for mock in (ig.dm, ig.ack):
        mock.assert_not_called()
    assert ig.crm.call_count == 1 and "Directʼga chaqirilgan" in ig.crm.call_args[0][4]


async def test_talk_under_our_answer_goes_on_in_direct(monkeypatch, ig):
    """Yana yozgan odamga «Directʼda yozing» deyilmaydi: suhbat davom etadi, salom va ochiq gap takrorlanmaydi."""
    monkeypatch.setenv("INSTAGRAM_LEAD_DIALOG_ENABLED", "0")
    db = FakeDB()
    ig.ai.return_value = {"tur": "etiroz", "dm": "Tushunaman. Qaysi biri qimmat tuyuldi: nom yoki logo?"}
    await scan(monkeypatch, db, "Qimmat ekan", uid="u0")
    thread = [("a1", "own", comment_ai.OBJECTION_ACK, 40)]
    for cid, dm, public in (("r1", "Tushunaman, logo arzon ish emas. Yangi ochyapsizmi?", comment_ai.ALSO_DM),
                            ("r2", "Tushunaman. Hozir logongiz bormi?", "")):
        ig.ai.return_value = {"tur": "etiroz", "dm": dm}
        ig.ack.reset_mock()
        ago = 30 if cid == "r1" else 10
        thread.append((cid, "u0", "Baribir qimmat", ago))
        await scan_thread(monkeypatch, db, *thread)
        assert ig.dm.call_args[0][:2] == (cid, dm)
        assert [c[0][:2] for c in ig.ack.call_args_list] == ([(cid, public)] if public else [])
        thread.append((f"b-{cid}", "own", public or "Directʼga yozdim.", ago - 5))


async def test_one_person_gets_a_limited_number_of_messages_per_reel(monkeypatch, ig):
    """Boshqa akkauntning avtojavobi bilan cheksiz yozishib ketilmaydi."""
    monkeypatch.setenv("INSTAGRAM_LEAD_DIALOG_ENABLED", "0")
    ig.ai.return_value = {"tur": "savol", "public": "", "dm": "Nomingiz bormi?"}
    db = FakeDB()
    for n in range(comment_ai._THREAD_DMS + 2):
        webhook_processor._auto_reply_log.clear()
        await scan_thread(monkeypatch, db, OUR_ANSWER, (f"r{n}", "u0", "Yana savol", 10))
    assert ig.dm.call_count == comment_ai._THREAD_DMS
    assert ig.ack.call_args[0][1] == comment_ai.DM_INVITE


async def test_ready_question_is_not_asked_twice(monkeypatch, ig):
    """Model yaroqsiz matn bersa, tayyor savol faqat birinchi xabarda ketadi."""
    monkeypatch.setenv("INSTAGRAM_LEAD_DIALOG_ENABLED", "0")
    ig.ai.return_value = {"tur": "savol", "public": "", "dm": "10 kunda tayyor qilamiz"}
    db = FakeDB()
    for cid in ("r1", "r2"):
        await scan_thread(monkeypatch, db, OUR_ANSWER, (cid, "u0", "Necha kunda?", 10))
    ig.dm.assert_called_once_with("r1", comment_brain.OPENER, "test-token")
    assert ig.ack.call_args[0][:2] == ("r2", comment_ai.DM_INVITE)


@pytest.mark.parametrize("kind,sent", [("fikr", []), ("savol", [comment_ai.DM_INVITE])])
async def test_month_old_comment_gets_no_late_answer(monkeypatch, ig, kind, sent):
    """Modellar uzoq toʻxtab qolsa, eski maqtovlarga kech javob yogʻilmaydi. Savol bergan odam Directʼga chaqiriladi."""
    ig.ai.return_value = {"tur": kind, "public": "Rahmat, foydali boʻlsa xursandman.", "dm": "Nomingiz bormi?"}
    await scan(monkeypatch, FakeDB(), "Foydali video", days=30)
    assert [c[0][1] for c in ig.ack.call_args_list] == sent
    for mock in (ig.dm, ig.crm):
        mock.assert_not_called()


async def test_thread_is_ignored_when_ai_is_off(monkeypatch, ig):
    monkeypatch.delenv("INSTAGRAM_COMMENT_AI_ENABLED")
    await scan_thread(monkeypatch, FakeDB(), ("r1", "u1", "Brand", 10), permalink=REEL)
    ig.dm.assert_not_called()


def older_account(monkeypatch, comments, pages=3):
    """Har sahifada bitta post (p0 eng yangi). Ochilgan postlar va soʻralgan cursorlar qaytadi."""
    opened, asked = [], []
    monkeypatch.setattr(backfill, "REEL_CAMPAIGNS", {})

    def list_media(limit=10, after=""):
        asked.append(after)
        n = int(after or 0)
        paging = {"cursors": {"after": str(n + 1)}, **({"next": "x"} if n + 1 < pages else {})}
        post = {"id": f"p{n}", "permalink": OTHER, "caption": "Matn", "comments_count": len(comments.get(f"p{n}", []))}
        return {"ok": True, "data": [post], "paging": paging}

    monkeypatch.setattr(backfill, "InstagramGraphClient", lambda: SimpleNamespace(
        configured=True, access_token="test-token", instagram_account_id="own", list_media=list_media))
    monkeypatch.setattr(backfill, "_fetch_media_comments", lambda mid, _: opened.append(mid) or comments.get(mid, []))
    return opened, asked


def top(cid, days):
    return {"id": cid, "text": "Brand", "from": {"id": f"u-{cid}"}, "timestamp": stamp(days * 1440), "replies": {"data": []}}


async def test_new_comment_on_older_post_is_answered_once(monkeypatch, ig):
    _, asked = older_account(monkeypatch, {"p2": [top("new", 1), top("old", 30)]})
    db = FakeDB()
    for _ in range(4):
        await backfill.backfill_unanswered_comments(db)
    assert asked == ["", "1", "", "2", "", "1", "", "2"]  # har aylanishda bitta eski sahifa
    ig.dm.assert_called_once()
    assert ig.dm.call_args[0][0] == "new"
    ig.crm.assert_not_called()  # 30 kunlik izoh CRM guruhiga ham chiqmaydi


async def test_quiet_older_post_reopens_only_when_count_changes(monkeypatch, ig):
    comments = {"p1": [top("old", 30)]}
    opened, _ = older_account(monkeypatch, comments, pages=2)
    db = FakeDB()
    for _ in range(3):
        await backfill.backfill_unanswered_comments(db)
    assert opened == ["p1"]
    ig.dm.assert_not_called()
    comments["p1"].append(top("new", 0))
    await backfill.backfill_unanswered_comments(db)
    assert ig.dm.call_args[0][0] == "new"


async def test_failed_comment_fetch_is_retried(monkeypatch, ig):
    older_account(monkeypatch, {"p1": [top("new", 1)]}, pages=2)
    works = backfill._fetch_media_comments
    monkeypatch.setattr(backfill, "_fetch_media_comments", lambda *a: [])
    await backfill.backfill_unanswered_comments(FakeDB())
    monkeypatch.setattr(backfill, "_fetch_media_comments", works)
    await backfill.backfill_unanswered_comments(FakeDB())
    ig.dm.assert_called_once()


async def test_older_posts_are_not_scanned_when_ai_is_off(monkeypatch, ig):
    monkeypatch.delenv("INSTAGRAM_COMMENT_AI_ENABLED")
    _, asked = older_account(monkeypatch, {"p1": [top("new", 1)]})
    await backfill.backfill_unanswered_comments(FakeDB())
    assert asked == [""]


async def test_partly_fetched_post_is_opened_again(monkeypatch, ig):
    fetch = backfill._fetch_media_comments
    older_account(monkeypatch, {"p1": [top("old", 30), top("new", 1)]}, pages=2)
    monkeypatch.setattr(backfill, "_fetch_media_comments", fetch)
    second_page_status = [500, 200]

    def get(url, params, timeout):
        if "p1/comments" in url:
            body = {"data": [top("old", 30)], "paging": {"next": "https://graph/page2"}}
            return SimpleNamespace(status_code=200, json=lambda: body)
        return SimpleNamespace(status_code=second_page_status.pop(0), json=lambda: {"data": [top("new", 1)]})

    monkeypatch.setattr(backfill.requests, "get", get)
    db = FakeDB()
    await backfill.backfill_unanswered_comments(db)
    ig.dm.assert_not_called()
    await backfill.backfill_unanswered_comments(db)
    assert ig.dm.call_args[0][0] == "new"


async def test_phone_in_comment_becomes_ready_lead_and_is_hidden(monkeypatch, ig):
    hide = MagicMock(return_value=True)
    monkeypatch.setattr(api_helpers, "hide_comment", hide)
    db = FakeDB()
    await scan(monkeypatch, db, "Raqamim 90 123 45 67")
    await scan(monkeypatch, db, "Raqamim 90 123 45 67")
    hide.assert_called_once_with("c1", "test-token")
    ig.amo.assert_called_once()
    assert ig.ready.await_args.kwargs["phone"] == "+998901234567"
    ig.dm.assert_called_once_with("c1", lead_dialog.COMMENT_PHONE_THANKS, "test-token")
    ig.crm.assert_not_called()  # tayyor lid kartasi yetarli
    ig.ai.assert_not_awaited()


async def test_phone_comment_not_hidden_warns_team(monkeypatch, ig):
    monkeypatch.setattr(api_helpers, "hide_comment", MagicMock(return_value=False))
    ig.ready.return_value = False
    await scan(monkeypatch, FakeDB(), "+998 90 123 45 67")
    note = ig.crm.call_args[0][4]
    assert "+998901234567" in note and "YASHIRILMADI" in note


async def test_phone_with_do_not_call_is_not_captured(monkeypatch, ig):
    hide = MagicMock(return_value=True)
    monkeypatch.setattr(api_helpers, "hide_comment", hide)
    ig.ai.return_value = {"tur": "fikr", "public": "Tushunarli, rahmat."}
    await scan(monkeypatch, FakeDB(), "90 123 45 67 ga qoʻngʻiroq qilmang")
    hide.assert_not_called()
    ig.amo.assert_not_called()


async def test_lead_ack_asks_phone_when_dm_cannot_be_read(monkeypatch, ig):
    monkeypatch.delenv("INSTAGRAM_LEAD_DIALOG_ENABLED")
    ig.ai.return_value = {"tur": "lead", "dm": "Nom bormi?"}
    await scan(monkeypatch, FakeDB(), "Menga brend nomi kerak")
    ack = ig.ack.call_args[0][1]
    assert ack.startswith(comment_ai._ACK_START) and lead_dialog.COMMENT_PHONE_ASK in ack


async def test_lead_ack_unchanged_when_dialog_reads_dm(monkeypatch, ig):
    ig.ai.return_value = {"tur": "lead", "dm": "Nom bormi?"}
    await scan(monkeypatch, FakeDB(), "Menga brend nomi kerak")
    assert ig.ack.call_args[0][1] == comment_ai.PUBLIC_ACK
class LossyDB(FakeDB):
    """Prod holati: claim yozuvi saqlanmaydi, har siklda yana "yangi" deydi."""

    async def is_job_run(self, job, key):
        return False

    async def claim_job_run(self, job, key):
        return True


def test_own_acks_are_not_taken_for_a_seller():
    """Botning oʻz javobidan oldin yozilgan mijoz savoli ham koʻriladi."""
    def reply(rid, uid, text, minutes):
        return {"id": rid, "text": text, "from": {"id": uid}, "timestamp": stamp(minutes)}

    for ack in (comment_ai.PUBLIC_ACK, comment_ai.OBJECTION_ACK, comment_ai.DM_INVITE):
        thread = [{"id": "c1", "replies": {"data": [reply("r1", "u1", "Narxi?", 10), reply("r2", "own", ack, 5)]}}]
        assert [r["id"] for r in comment_ai.thread_replies(thread, "own")] == ["r1"], ack


async def test_blocked_dm_invites_once_per_comment(ig, monkeypatch):
    """2026-12-06: baza belgini yoʻqotganda gzyva_ "Brand" izohi uchun 9 ta bir xil xabar ketgan."""
    db = LossyDB()
    monkeypatch.setattr(comment_ai, "has_dialog", AsyncMock(return_value=True))
    campaign = SimpleNamespace(code="SJ-01")
    monkeypatch.setattr(comment_ai, "plan_reply", lambda c, t: ("DM matni",))
    comment = {"id": "c9", "text": "Brand", "from": {"id": "846259631289071"},
               "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S%z")}
    for _ in range(9):
        await comment_ai.answer_comment(
            media_id="m1", caption="", campaign=campaign, comment=comment,
            commenter_name="gzyva_", token="t", db=db,
        )
    assert ig.ack.call_count == 1


async def test_lost_claims_do_not_repeat_the_paid_question(monkeypatch, ig):
    """Baza yozuvi yoʻqolsa ham (2026-12-06), bitta izoh uchun model bir marta soʻraladi."""
    ig.ai.return_value = {"tur": "jamoa"}
    db = LossyDB()
    for _ in range(5):
        await scan(monkeypatch, db, "Rossiyada ham himoya qiladimi?")
    ig.ai.assert_awaited_once()


async def test_failed_claim_asks_again_only_after_the_pause(monkeypatch, ig):
    """Baza yozmayotgan paytda har 20 soniyada pullik soʻrov ketmaydi, izoh esa yoʻqolmaydi."""
    ig.ai.return_value = {"tur": "fikr", "public": "Rahmat, foydali boʻlsa xursandman."}
    db = FakeDB()
    monkeypatch.setattr(db, "claim_job_run", AsyncMock(side_effect=RuntimeError("database is locked")))
    for _ in range(3):
        await scan(monkeypatch, db, "Foydali video")
    ig.ai.assert_awaited_once()
    ig.ack.assert_not_called()
    monkeypatch.setattr(db, "claim_job_run", AsyncMock(return_value=True))
    comment_ai._ai_retry_at["c1"] = 0  # 10 daqiqa oʻtdi
    await scan(monkeypatch, db, "Foydali video")
    ig.ack.assert_called_once()


async def test_unusable_answer_in_a_thread_reaches_a_person(monkeypatch, ig):
    """Izoh ostida yozgan mijoz yoʻqolmasin: javob yaroqsiz boʻlsa jamoa biladi, oddiy suhbatga aralashilmaydi."""
    comment = {"id": "r1", "text": "Menga ham nom kerak", "from": {"id": "u1"}, "in_thread": True,
               "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S%z")}

    async def answer(cid):
        return await comment_ai.answer_comment(
            media_id="m1", caption="", campaign=None, comment={**comment, "id": cid},
            commenter_name="ali", token="t", db=FakeDB())

    ig.ai.return_value = {"tur": "jamoa"}
    await answer("r1")
    ig.crm.assert_not_called()
    ig.ai.return_value = {"tur": "jamoa", "yaroqsiz": "1"}
    await answer("r2")
    assert ig.crm.call_count == 1 and "qoʻlda javob bering" in ig.crm.call_args[0][4]
    for mock in (ig.ack, ig.dm):
        mock.assert_not_called()


async def test_alert_skipped_when_db_already_has_claim(ig):
    db = FakeDB()
    db.claims.add((comment_ai._ALERT_JOB, "c7"))
    await comment_ai._alert_once(db, "c7", "Instagram izoh", "ali", "u1", "Brand", "note")
    ig.crm.assert_not_called()


def test_every_example_in_the_instruction_can_be_sent():
    """Qoidadagi namuna filtrdan oʻtmasa, odamga tayyor savol ketib qoladi."""
    examples = re.findall(r"(?::|dm) «([^«»]+\?)»", comment_brain._COMMENT_SYSTEM)
    assert len(examples) >= 15
    for example in examples:
        assert comment_brain._first_dm(example) == f"Assalomu alaykum! {example}"


def test_only_our_works_page_may_be_linked_and_only_in_direct():
    answer = "Ha, jonbranding.uz/portfolio sahifasida bor 😊. Oʻzingiz qaysi sohada ishlaysiz?"
    assert comment_brain._first_dm(answer) == (
        "Assalomu alaykum! Ha, jonbranding.uz/portfolio sahifasida bor . Oʻzingiz qaysi sohada ishlaysiz?")
    assert comment_brain.clean_reply("Ishlarimiz jonbranding.uz/portfolio sahifasida.") == ""
    assert comment_brain._first_dm("Mana: boshqa-sayt.uz/portfolio. Qaysi sohada ishlaysiz?") == comment_brain.OPENER


@pytest.mark.asyncio
async def test_model_sees_what_was_already_asked_in_direct(monkeypatch, ig):
    monkeypatch.setenv("INSTAGRAM_LEAD_DIALOG_ENABLED", "0")
    db = FakeDB()
    ig.ai.return_value = {"tur": "lead", "dm": "Logo qaysi biznes uchun kerak?"}
    await scan(monkeypatch, db, "Logo qancha?", uid="u0")
    await scan_thread(monkeypatch, db, OUR_ANSWER, ("r1", "u0", "Baribir qimmat", 10))
    talk = ig.ai.await_args[0][1]["suhbat"]
    assert talk == ["odam: Brand", "biz: " + OUR_ANSWER[2],
                    "biz (Direct): Assalomu alaykum! Logo qaysi biznes uchun kerak?"]


@pytest.mark.parametrize("unreadable", [None, []])  # Meta xato qaytaradi yoki suhbatni boʻsh koʻrsatadi
async def test_unreadable_direct_does_not_block_the_person_or_the_loop(monkeypatch, ig, unreadable):
    """Serverda suhbat yoqilgan, lekin Meta oʻqitmaydi: odam ikkinchi izohiga ham javob oladi, aylanish kutmaydi."""
    monkeypatch.setattr(lead_dialog, "_readable", False)
    ig.ai.return_value = {"tur": "lead", "dm": "Logo qaysi biznes uchun kerak?"}
    db = FakeDB()
    for user in ("u0", "u1", "u2"):
        await scan(monkeypatch, db, "Logo qancha?", cid=f"c-{user}", uid=user)
    assert ig.ack.call_args[0][1].endswith(lead_dialog.COMMENT_PHONE_ASK)  # javobni oʻqiy olmaymiz, raqam shu yerda soʻraladi
    assert ig.crm.call_count == 3 and "odam kutib oladi" in ig.crm.call_args[0][4]  # jamoa javobni kutib oladi
    read = MagicMock(return_value=unreadable)
    monkeypatch.setattr(lead_dialog, "fetch_thread", read)
    for _ in range(3):
        await lead_dialog.poll_dialogs(db, "test-token")
    assert read.call_count == 1  # uchta suhbat uchun ham soatiga bitta soʻrov
    ig.ai.return_value = {"tur": "etiroz", "dm": "Qaysi biri qimmat tuyuldi: nom yoki logo?"}
    await scan_thread(monkeypatch, db, OUR_ANSWER, ("r1", "u0", "Baribir qimmat", 10))
    assert ig.dm.call_args[0][:2] == ("r1", "Qaysi biri qimmat tuyuldi: nom yoki logo?")


async def test_dialog_starts_working_when_meta_lets_us_read(monkeypatch, ig):
    monkeypatch.setattr(lead_dialog, "_readable", False)
    db = await dialog_db()
    assert not await lead_dialog.has_dialog(db, "u1")
    await poll(monkeypatch, db, ("a", False, "Salom", 7200))
    assert lead_dialog.dialog_works() and await lead_dialog.has_dialog(db, "u1")


async def test_old_unreadable_dialogs_are_dropped(monkeypatch, ig):
    db = await dialog_db()
    state = await db.get_state("ig_lead_dialogs")
    state["u1"].update(opened=time.time() - 9 * 86400, seen=time.time() - 9 * 86400)
    await db.set_state("ig_lead_dialogs", state)
    monkeypatch.setattr(lead_dialog, "fetch_thread", MagicMock(return_value=None))
    await lead_dialog.poll_dialogs(db, "test-token")
    assert await db.get_state("ig_lead_dialogs") == {}
