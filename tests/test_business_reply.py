"""Mr.Jon Telegram Business javoblari: qoralama/live rejim, jim turish, model zanjiri."""
import pytest

from src.services.core.business_reply import context as ctx_mod
from src.services.core.business_reply import handler, llm


class _FakeBot:
    def __init__(self):
        self.calls = []
        self.read = []

    async def call(self, method, payload):
        self.calls.append((method, payload))
        return {"message_id": 1}

    async def read_business_message(self, connection_id, chat_id, message_id):
        self.read.append((connection_id, chat_id, message_id))


def _message(text="Logotip qachon tayyor boʻladi?"):
    return {
        "business_connection_id": "conn-x",
        "message_id": 10,
        "from": {"id": 77, "first_name": "Aziz"},
        "chat": {"id": 77},
        "text": text,
    }


@pytest.fixture
def wired(monkeypatch):
    from src.api.routes.state import api_state

    monkeypatch.setitem(api_state.business_connections, "conn-x", {"user_id": 42, "rights": {"can_reply": True}})
    monkeypatch.setattr("src.time_utils.is_quiet_hours", lambda *a, **k: False)
    monkeypatch.setattr("src.settings.settings.OWNER_ID", 42, raising=False)
    state = {"ctx": ctx_mod.ClientContext(chat_id=77, name="Aziz", sources=["tarix", "amocrm"]), "draft": None}

    async def _gather(chat_id, **kwargs):
        return state["ctx"]

    async def _generate(block, text):
        return state["draft"]

    async def _not_pulled():
        return False

    async def _latest(chat_id, **kwargs):
        return state["latest"]

    async def _not_personal(_cid):
        return ""

    async def _no_style(_text):
        return []

    state["latest"] = True
    monkeypatch.setenv("MRJON_HANDOFF_ENABLED", "0")
    handler._PENDING_DRAFTS.clear()
    monkeypatch.setattr(ctx_mod, "gather", _gather)
    monkeypatch.setattr(ctx_mod, "still_latest", _latest)
    monkeypatch.setattr(llm, "generate", _generate)
    monkeypatch.setattr(handler, "_kill_switch_pulled", _not_pulled)
    monkeypatch.setattr(handler, "_personal_contact_reason", _not_personal)
    monkeypatch.setattr(handler, "_style_examples", _no_style)
    return state


@pytest.mark.asyncio
async def test_draft_mode_sends_to_owner_not_client(wired):
    wired["draft"] = llm.Draft(text="Juma kuni koʻrsataman.", provider="anthropic")
    bot = _FakeBot()

    result = await handler.process_business_message(_message(), client=bot, mode="draft")

    assert result["status"] == "draft"
    assert len(bot.calls) == 1
    method, payload = bot.calls[0]
    assert payload["chat_id"] == 42 and "business_connection_id" not in payload
    assert "Juma kuni koʻrsataman." in payload["text"]
    assert bot.read == []  # qoralama rejimida xabar oʻqilgan deb belgilanmaydi


@pytest.mark.asyncio
async def test_live_mode_replies_through_business_connection(wired):
    wired["draft"] = llm.Draft(text="Juma kuni koʻrsataman.", provider="anthropic")
    bot = _FakeBot()

    result = await handler.process_business_message(_message(), client=bot, mode="live")

    assert result == {"status": "sent", "provider": "anthropic"}
    assert bot.calls == [("sendMessage", {"business_connection_id": "conn-x", "chat_id": 77, "text": "Juma kuni koʻrsataman."})]
    assert bot.read == [("conn-x", 77, 10)]


@pytest.mark.asyncio
async def test_live_mode_does_not_send_claude_max_by_default(wired, monkeypatch):
    monkeypatch.delenv("MRJON_LIVE_PROVIDERS", raising=False)
    assert "claude_max" not in handler._live_providers()
    assert "anthropic" in handler._live_providers()


@pytest.mark.asyncio
async def test_live_mode_never_sends_reply_that_claims_to_be_human(wired, monkeypatch):
    wired["draft"] = llm.Draft(text="Yoʻq, bot emasman, oʻzim yozyapman.", provider="anthropic")
    bot = _FakeBot()

    result = await handler.process_business_message(_message(), client=bot, mode="live")

    assert result.get("status") != "sent"
    assert not any(call[1].get("chat_id") == 77 for call in bot.calls)


@pytest.mark.asyncio
async def test_live_mode_fallback_model_goes_to_owner(wired, monkeypatch):
    monkeypatch.setenv("MRJON_LIVE_PROVIDERS", "anthropic,gemini")
    wired["draft"] = llm.Draft(text="Бу ном — Goziyev Baxtiyorjon.", provider="groq")
    bot = _FakeBot()

    result = await handler.process_business_message(_message(), client=bot, mode="live")

    assert result["status"] == "draft" and "groq" in result["reason"]
    assert len(bot.calls) == 1
    payload = bot.calls[0][1]
    assert payload["chat_id"] == 42 and "business_connection_id" not in payload
    assert "Бу ном — Goziyev Baxtiyorjon." in payload["text"]


@pytest.mark.asyncio
async def test_live_mode_complaint_goes_to_owner(wired):
    wired["draft"] = llm.Draft(text="Uzr, hozir koʻraman.", provider="gemini")
    bot = _FakeBot()

    result = await handler.process_business_message(_message("Pulimni qaytarib bering"), client=bot, mode="live")

    assert result["status"] == "draft"
    assert all("business_connection_id" not in p for _, p in bot.calls)


@pytest.mark.asyncio
async def test_live_mode_without_reply_right_falls_back_to_draft(wired, monkeypatch):
    from src.api.routes.state import api_state

    monkeypatch.setitem(api_state.business_connections, "conn-x", {"user_id": 42, "rights": {"can_read_messages": True}})
    wired["draft"] = llm.Draft(text="Ha, ertaga.", provider="gemini")
    bot = _FakeBot()

    result = await handler.process_business_message(_message(), client=bot, mode="live")

    assert result["status"] == "draft"
    assert bot.calls[0][1]["chat_id"] == 42


@pytest.mark.asyncio
async def test_all_models_failed_sends_nothing_to_client(wired):
    wired["draft"] = None
    bot = _FakeBot()

    result = await handler.process_business_message(_message(), client=bot, mode="live")

    assert result == {"status": "silent", "reason": "all_models_failed"}
    assert all(p["chat_id"] == 42 for _, p in bot.calls)
    assert not any("texnik muammo" in p["text"] for _, p in bot.calls)


@pytest.mark.asyncio
async def test_no_reply_needed_stays_silent(wired):
    wired["draft"] = llm.Draft(text="", provider="gemini", silent=True)
    bot = _FakeBot()

    result = await handler.process_business_message(_message("rahmat"), client=bot, mode="live")

    assert result["status"] == "silent" and bot.calls == []


@pytest.mark.asyncio
async def test_owner_already_answered_is_skipped(wired):
    wired["ctx"].owner_replied_last = True
    bot = _FakeBot()

    result = await handler.process_business_message(_message(), client=bot, mode="live")

    assert result["reason"] == "owner_already_replied" and bot.calls == []


@pytest.mark.asyncio
async def test_handle_business_message_rejects_without_owner_id(monkeypatch):
    monkeypatch.setenv("MRJON_BUSINESS_MODE", "draft")
    monkeypatch.setattr("src.settings.settings.OWNER_ID", 0, raising=False)
    result = await handler.handle_business_message(_message())
    assert result == {"handled": False, "reason": "unauthorized_connection"}


@pytest.mark.asyncio
async def test_handle_business_message_off_mode(monkeypatch):
    monkeypatch.setenv("MRJON_BUSINESS_MODE", "off")
    result = await handler.handle_business_message(_message())
    assert result == {"handled": False, "reason": "business_mode_off"}


def test_default_mode_is_draft(monkeypatch):
    monkeypatch.delenv("MRJON_BUSINESS_MODE", raising=False)
    assert handler.business_mode() == "draft"
    monkeypatch.setenv("MRJON_BUSINESS_MODE", "nonsense")
    assert handler.business_mode() == "draft"


def test_parse_markers():
    assert llm.parse("JIM", "x").silent is True
    owner = llm.parse("EGAGA: narx kelishuvi\nBaxtiyorjon oʻzi yozadi.", "x")
    assert owner.owner_reason == "narx kelishuvi" and owner.text == "Baxtiyorjon oʻzi yozadi."
    assert llm.parse("Ha, ertaga yuboraman.", "x").text == "Ha, ertaga yuboraman."
    assert llm.parse("**Ertaga** soat 15:00 — koʻrishamiz.", "x").text == "Ertaga soat 15:00, koʻrishamiz."


def test_claude_is_primary_provider_by_default(monkeypatch):
    monkeypatch.delenv("MRJON_REPLY_PROVIDERS", raising=False)
    providers = llm._providers()
    assert providers[0] == "anthropic"
    assert "claude_max" not in providers
    assert "gemini" in providers
    assert not any("haiku" in model for model, _ in llm.CLIENT_MODELS)  # mijozga arzon model yozmaydi


def test_prompt_never_lets_assistant_claim_to_be_human():
    prompt = llm.system_prompt()
    assert "ROSTGOʻYLIK" in prompt
    assert "Hech qachon oʻzingni tirik odam" in prompt


@pytest.mark.parametrize("text", [
    "Yoʻq, bot emasman.", "Men odamman, xavotir olmang", "Я не бот", "Я живой человек", "I'm human",
])
def test_denies_ai_catches_human_claims(text):
    assert llm.denies_ai(text)


@pytest.mark.parametrize("text", [
    "Men Baxtiyorjonning sunʼiy intellekt yordamchisiman.", "Ertaga soat 11 da gaplashamiz.",
    "Bu loyiha odamlar uchun",
])
def test_denies_ai_ignores_honest_replies(text):
    assert not llm.denies_ai(text)
    assert "Oʻzingni faqat" not in llm.system_prompt()


@pytest.mark.asyncio
async def test_generate_uses_claude_max_first_then_falls_back(monkeypatch):
    monkeypatch.setenv("MRJON_REPLY_PROVIDERS", "claude_max,anthropic,gemini")
    monkeypatch.setattr(llm, "system_prompt", lambda: "sys")
    monkeypatch.setattr(llm, "RETRY_DELAY", 0)
    tried = []

    async def _router(provider, prompt, system, probe=False):
        tried.append(provider)
        if provider == "claude_max":
            return "Salom, guruhdagi variantni koʻrdim, juma kuni gaplashamiz."
        return "boshqa"

    monkeypatch.setattr(llm, "_router", _router)
    draft = await llm.generate("ctx", "salom")
    assert draft is not None
    assert draft.provider == "claude_max"
    assert tried == ["claude_max"]

    tried_fail = []

    async def _router_fallback(provider, prompt, system, probe=False):
        tried_fail.append(provider)
        if provider == "claude_max":
            raise RuntimeError("cli unavailable")
        return "Yaxshi, ertaga yozaman."

    async def _anthropic_fail(prompt, system):
        raise RuntimeError("401")

    monkeypatch.setattr(llm, "_router", _router_fallback)
    monkeypatch.setattr(llm, "_anthropic", _anthropic_fail)
    monkeypatch.setenv("MRJON_REPLY_PROVIDERS", "claude_max,anthropic,gemini")
    draft2 = await llm.generate("ctx", "salom")
    assert draft2 is not None
    assert draft2.provider == "gemini"
    assert tried_fail == ["claude_max", "gemini"]


@pytest.mark.asyncio
async def test_generate_falls_through_providers(monkeypatch):
    monkeypatch.setenv("MRJON_REPLY_PROVIDERS", "anthropic,gemini")
    monkeypatch.setattr(llm, "system_prompt", lambda: "sys")

    async def _anthropic(prompt, system):
        raise RuntimeError("401")

    async def _router(provider, prompt, system, probe=False):
        return "Salom, ertaga koʻrishamiz."

    monkeypatch.setattr(llm, "_anthropic", _anthropic)
    monkeypatch.setattr(llm, "_router", _router)

    draft = await llm.generate("ctx", "salom")
    assert draft.provider == "gemini" and draft.text == "Salom, ertaga koʻrishamiz."


@pytest.mark.asyncio
async def test_generate_returns_none_when_everything_fails(monkeypatch):
    monkeypatch.setenv("MRJON_REPLY_PROVIDERS", "gemini")
    monkeypatch.setattr(llm, "system_prompt", lambda: "sys")

    async def _router(provider, prompt, system, probe=False):
        raise RuntimeError("429")

    monkeypatch.setattr(llm, "_router", _router)
    monkeypatch.setattr(llm, "RETRY_DELAY", 0)
    assert await llm.generate("ctx", "salom") is None


@pytest.mark.asyncio
async def test_gather_without_sources_uses_memory(monkeypatch):
    monkeypatch.setattr("src.services.api_server.helpers._get_amocrm_instance", lambda: None)
    monkeypatch.setattr("src.services.api_server.helpers._get_db_instance", lambda: None)
    ctx_mod._MEMORY.pop(91, None)
    ctx_mod.record_message(91, "Mijoz", "Salom, logo kerak edi", 1_700_000_000)

    ctx = await ctx_mod.gather(91, owner_id=0, name="Ali")

    assert "xotira" in ctx.sources
    assert "Salom, logo kerak edi" in ctx.to_prompt()


@pytest.mark.asyncio
async def test_draft_approve_button_sends_and_clears(wired):
    wired["draft"] = llm.Draft(text="Ertaga soat 11 da gaplashamiz.", provider="claude_max")
    bot = _FakeBot()

    res = await handler.process_business_message(_message(), client=bot, mode="draft")
    draft_id = res["draft_id"]
    assert draft_id
    assert len(bot.calls) == 1 and bot.calls[0][1]["chat_id"] == 42
    assert bot.read == []
    markup = bot.calls[0][1]["reply_markup"]["inline_keyboard"][0]
    assert markup[0]["callback_data"] == f"bizdraft:send:{draft_id}"

    # Boshqa foydalanuvchi tasdiqlay olmaydi (qoralama saqlanib qoladi)
    denied = await handler.execute_draft_action("send", draft_id, actor_id=999, client=bot)
    assert denied["ok"] is False

    # Egasi tasdiqlaganda mijozga yuboriladi va oʻqilgan deb belgilanadi
    bot.calls.clear()
    approved = await handler.execute_draft_action("send", draft_id, actor_id=42, client=bot)
    assert approved["ok"] is True and approved["status"] == "sent"
    assert bot.calls == [
        ("sendMessage", {"business_connection_id": "conn-x", "chat_id": 77, "text": "Ertaga soat 11 da gaplashamiz."})
    ]
    assert bot.read == [("conn-x", 77, 10)]

    # Qayta bosilganda ikkinchi marta yubormaydi (atomar claim)
    bot.calls.clear()
    second_click = await handler.execute_draft_action("send", draft_id, actor_id=42, client=bot)
    assert second_click["ok"] is False and bot.calls == []


@pytest.mark.asyncio
async def test_personal_folder_contact_is_never_auto_sent_in_live_mode(wired, monkeypatch):
    async def _personal(_cid):
        return "shaxsiy papkadagi kontakt"

    monkeypatch.setattr(handler, "_personal_contact_reason", _personal)
    wired["draft"] = llm.Draft(text="Salom!", provider="anthropic")
    bot = _FakeBot()

    result = await handler.process_business_message(_message(), client=bot, mode="live")
    assert result["status"] == "draft"
    assert "shaxsiy papka" in result["reason"]
    assert all("business_connection_id" not in p for _, p in bot.calls)


@pytest.mark.asyncio
async def test_personal_folder_check_fails_closed_without_userbot(monkeypatch):
    from src.context import app_ctx

    monkeypatch.setattr(app_ctx, "client", None)
    monkeypatch.setattr("src.entrypoint.filters._folder_exclusion_enabled", lambda: True)
    reason = await handler._personal_contact_reason(77)
    assert reason == "shaxsiy papka tekshirilmadi"


@pytest.mark.asyncio
async def test_personal_folder_check_rejects_non_callable_client(monkeypatch):
    from src.context import app_ctx

    monkeypatch.setattr(app_ctx, "client", object())
    monkeypatch.setattr("src.entrypoint.filters._folder_exclusion_enabled", lambda: True)
    monkeypatch.setitem(handler_filters()._EXCLUDED_FOLDER_USER_CACHE, "expires_at", 0.0)
    reason = await handler._personal_contact_reason(77)
    assert reason == "shaxsiy papka tekshirilmadi"


def handler_filters():
    import src.entrypoint.filters as filters_mod

    return filters_mod


@pytest.mark.asyncio
async def test_folder_guard_does_not_cache_empty_set_on_failure(monkeypatch):
    from src.context import app_ctx

    filters_mod = handler_filters()
    monkeypatch.setitem(filters_mod._EXCLUDED_FOLDER_USER_CACHE, "expires_at", 0.0)
    monkeypatch.setitem(filters_mod._EXCLUDED_FOLDER_USER_CACHE, "retry_after", 0.0)
    monkeypatch.setitem(filters_mod._EXCLUDED_FOLDER_USER_CACHE, "user_ids", {42})

    # Klient yoʻq: oxirgi maʼlum roʻyxat qaytadi, kesh "yangi" deb belgilanmaydi.
    monkeypatch.setattr(app_ctx, "client", object())
    assert await filters_mod._excluded_folder_user_ids() == {42}
    assert filters_mod._EXCLUDED_FOLDER_USER_CACHE["expires_at"] == 0.0

    calls = []

    async def _boom(_req):
        calls.append(1)
        raise RuntimeError("telegram down")

    monkeypatch.setattr(app_ctx, "client", _boom)
    assert await filters_mod._excluded_folder_user_ids() == {42}
    assert filters_mod._EXCLUDED_FOLDER_USER_CACHE["expires_at"] == 0.0
    assert filters_mod._EXCLUDED_FOLDER_USER_CACHE["retry_after"] > 0.0
    # Tanaffus davomida Telegramga qayta soʻrov yuborilmaydi.
    assert await filters_mod._excluded_folder_user_ids() == {42}
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_folder_guard_times_out_hung_lookup(monkeypatch):
    import asyncio

    from src.context import app_ctx

    filters_mod = handler_filters()
    monkeypatch.setitem(filters_mod._EXCLUDED_FOLDER_USER_CACHE, "expires_at", 0.0)
    monkeypatch.setitem(filters_mod._EXCLUDED_FOLDER_USER_CACHE, "retry_after", 0.0)
    monkeypatch.setitem(filters_mod._EXCLUDED_FOLDER_USER_CACHE, "user_ids", set())
    monkeypatch.setattr(filters_mod, "_FOLDER_LOOKUP_TIMEOUT_SECS", 0.05)

    async def _hang(_req):
        await asyncio.sleep(10)

    monkeypatch.setattr(app_ctx, "client", _hang)
    assert await asyncio.wait_for(filters_mod._excluded_folder_user_ids(), 2) == set()
    assert not filters_mod._EXCLUDED_FOLDER_CACHE_LOCK.locked()
    assert filters_mod._EXCLUDED_FOLDER_USER_CACHE["retry_after"] > 0.0

@pytest.mark.asyncio
async def test_amocrm_uncached_call_recording_is_transcribed_on_demand(monkeypatch):
    from src.services.core.business_reply import calls as calls_mod

    calls_mod._TRANSCRIPT_CACHE.clear()
    fetched_urls = []

    class _FakeAnalyzer:
        max_audio_mb = 19
        db = None
        free_ai_router = None

        def __init__(self, amocrm=None, db=None):
            self.amocrm = amocrm

        def _is_excluded_phone(self, _p):
            return False

        def _looks_like_call_note(self, note):
            return note.get("note_type") in ("call_in", "call_out")

        def _find_audio_url(self, payload):
            if isinstance(payload, dict):
                return payload.get("link") or (payload.get("params") or {}).get("link")
            return None

        def _extract_call_duration_seconds(self, note):
            return int((note.get("params") or {}).get("duration") or 0)

        def _extract_call_id(self, note, lead_id, url):
            return str((note.get("params") or {}).get("uniq") or note.get("id") or url)

        def _extract_phone_from_note(self, note):
            return str((note.get("params") or {}).get("phone") or "")

        async def _fetch_audio_bytes(self, url):
            fetched_urls.append(url)
            return b"fake-mp3-bytes", "audio/mpeg"

        async def _transcribe_inline(self, audio_bytes, mime_type, caller_phone=""):
            return "[00:04] Menejer: Juma soat 15:00 da Zoom qilamiz.\n[00:09] Mijoz: Boʻldi, kelishdik."

        async def _transcribe_openai(self, *_a):
            return None

    monkeypatch.setattr("src.services.core.call_analyzer.CallAnalyzer", _FakeAnalyzer)
    crm_notes = [
        {
            "id": 501,
            "note_type": "call_out",
            "created_at": 1_733_470_000,
            "params": {
                "uniq": "call-501",
                "duration": 95,
                "phone": "+998901234567",
                "link": "https://jonbrandingagency.moizvonki.ru/records/501.mp3",
            },
        }
    ]

    rows = await calls_mod.load_call_context(
        db=None, amo=object(), phone="998901234567", lead_ids=[1001], crm_notes=crm_notes
    )
    assert len(rows) == 1
    assert "Juma soat 15:00 da Zoom qilamiz" in rows[0]
    assert fetched_urls == ["https://jonbrandingagency.moizvonki.ru/records/501.mp3"]

    # Ikkinchi chaqiruv keshdan olinadi, qayta yuklanmaydi
    rows2 = await calls_mod.load_call_context(
        db=None, amo=object(), phone="998901234567", lead_ids=[1001], crm_notes=crm_notes
    )
    assert len(rows2) == 1 and len(fetched_urls) == 1


@pytest.mark.asyncio
async def test_gather_resolves_phone_from_chat_and_loads_groups_and_contact_calls(monkeypatch):
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from src.services.core.business_reply import calls as calls_mod

    class _FakeTelethon:
        async def get_me(self):
            return SimpleNamespace(id=42)

        async def get_entity(self, _cid):
            return SimpleNamespace(phone=None, username="aziz_agro", first_name="Aziz", last_name="Karimov")

        async def get_messages(self, target, limit=40, from_user=None):
            if target == 77:
                # Eski javobimiz (kechagi) yangi xabarni skip qildirib yubormasligi kerak
                return [
                    SimpleNamespace(
                        id=100,
                        out=True,
                        message="Ertaga yozaman",
                        media=None,
                        reply_to=None,
                        date=datetime.fromtimestamp(1_733_300_000, timezone.utc),
                    ),
                    SimpleNamespace(
                        id=99,
                        out=False,
                        message="Mening raqamim +998 90 000 10 29",
                        media=None,
                        reply_to=None,
                        date=datetime.fromtimestamp(1_733_299_000, timezone.utc),
                    ),
                ]
            if from_user:
                return []
            return [
                SimpleNamespace(
                    id=55,
                    out=False,
                    sender_id=500,
                    sender=SimpleNamespace(first_name="Kappanboy", last_name=""),
                    message="Logotip 2-variantni tashladim",
                    media=SimpleNamespace(),
                    file=SimpleNamespace(name="agro_logo_v2.pdf"),
                    date=datetime.fromtimestamp(1_733_460_000, timezone.utc),
                )
            ]

        async def __call__(self, _req):
            return SimpleNamespace(
                chats=[
                    SimpleNamespace(
                        id=9001, title="Aziz Agro x Jon Branding", participants_count=5, megagroup=False, broadcast=False
                    )
                ]
            )

    class _FakeAmo:
        async def find_contacts_by_phone_async(self, phone):
            assert phone == "998900001029"
            return [{"id": 301, "name": "Aziz Karimov", "_embedded": {"leads": [{"id": 701}]}}]

        async def get_lead(self, lead_id):
            return {"id": lead_id, "name": "Agro Brending", "price": 15000000, "status_id": 111}

        async def get_lead_open_tasks(self, _lead_id):
            return [{"text": "Shartnoma loyihasini yuborish"}]

        async def get_lead_notes(self, _lead_id):
            return []

        async def get_notes(self, entity_type, *, entity_id=None, limit=25):
            assert entity_type == "contacts" and entity_id == 301
            return [{"id": 88, "note_type": "call_in", "created_at": 1_733_465_000, "params": {"duration": 60, "link": "https://rec/88.mp3"}}]

    async def _fake_load_calls(**kwargs):
        assert kwargs["phone"] == "998900001029"
        assert len(kwargs["crm_notes"]) == 1
        return ["[06.12 11:00] amoCRM zapis transkript: Mijoz agro_logo_v2 boʻyicha fikr bildirdi."]

    from src.context import app_ctx

    monkeypatch.setattr(app_ctx, "client", _FakeTelethon())
    monkeypatch.setattr("src.services.api_server.helpers._get_amocrm_instance", lambda: _FakeAmo())
    monkeypatch.setattr("src.services.api_server.helpers._get_db_instance", lambda: None)
    monkeypatch.setattr(calls_mod, "load_call_context", _fake_load_calls)

    ctx = await ctx_mod.gather(
        77, owner_id=42, name="Aziz", message_id=10, message_date=1_733_470_000, client_text="Salom, nima boʻldi?"
    )

    assert ctx.owner_replied_last is False
    assert ctx.phone == "998900001029"
    prompt = ctx.to_prompt()
    assert "+998900001029" in prompt
    assert "Aziz Agro x Jon Branding" in prompt
    assert "Kappanboy: [fayl: agro_logo_v2.pdf] Logotip 2-variantni tashladim" in prompt
    assert "Shartnoma loyihasini yuborish" in prompt
    assert "Mijoz agro_logo_v2 boʻyicha fikr bildirdi" in prompt


@pytest.mark.asyncio
async def test_bridge_is_silent_on_business_channel_failure(monkeypatch):
    import src.openclaw_bridge as bridge

    async def _boom(*a, **k):
        raise RuntimeError("down")

    monkeypatch.setattr(bridge, "_get_orchestrator", _boom)
    monkeypatch.setattr("src.services.core.systematizer.observations.record_observation", lambda *a, **k: None)
    reply = await bridge.handle_openclaw_message(text="salom", channel="telegram_business", persona="mrjon")
    assert reply == ""


@pytest.mark.asyncio
async def test_live_send_skipped_when_conversation_moved_on(wired):
    wired["draft"] = llm.Draft(text="Ha.", provider="gemini")
    wired["latest"] = False
    bot = _FakeBot()

    result = await handler.process_business_message(_message(), client=bot, mode="live")

    assert result["reason"] == "conversation_moved_on" and bot.calls == []


@pytest.mark.asyncio
async def test_kill_switch_forces_draft(wired, monkeypatch):
    async def _pulled():
        return True

    monkeypatch.setattr(handler, "_kill_switch_pulled", _pulled)
    wired["draft"] = llm.Draft(text="Ha.", provider="gemini")
    bot = _FakeBot()

    result = await handler.process_business_message(_message(), client=bot, mode="live")

    assert result["status"] == "draft" and bot.calls[0][1]["chat_id"] == 42


def test_owner_id_reads_bot_api_user_object(monkeypatch):
    monkeypatch.setattr("src.settings.settings.OWNER_ID", 0, raising=False)
    assert handler._owner_id({"user": {"id": 555}, "user_chat_id": 555}) == 555
    assert handler._owner_id({"user_id": 42}) == 42


@pytest.mark.asyncio
async def test_foreign_business_connection_is_rejected(wired, monkeypatch):
    from src.api.routes.state import api_state

    monkeypatch.setattr("src.settings.settings.OWNER_ID", 42, raising=False)
    monkeypatch.setitem(api_state.business_connections, "conn-x", {"user": {"id": 999}, "rights": {"can_reply": True}})
    wired["draft"] = llm.Draft(text="Ha.", provider="gemini")
    bot = _FakeBot()

    result = await handler.process_business_message(_message(), client=bot, mode="live")

    assert result["reason"] == "unauthorized_connection" and bot.calls == []


@pytest.mark.asyncio
async def test_kill_switch_fails_closed_without_db(monkeypatch):
    monkeypatch.setattr("src.services.api_server.helpers._get_db_instance", lambda: None)
    assert await handler._kill_switch_pulled() is True


@pytest.mark.asyncio
async def test_memory_freshness_rejects_newer_client_message():
    ctx_mod._MEMORY.pop(321, None)
    ctx_mod.record_message(321, "Mijoz", "birinchi", 1.0)
    ctx_mod.record_message(321, "Mijoz", "ikkinchi", 2.0)
    assert await ctx_mod.still_latest(321, owner_id=0, message_id=1, expected_text="birinchi") is False
    assert await ctx_mod.still_latest(321, owner_id=0, message_id=2, expected_text="ikkinchi") is True


def test_duplicate_update_is_claimed_once():
    handler._seen.clear()
    msg = _message()
    assert handler._claim(msg) is True
    assert handler._claim(msg) is False


def test_username_search_requires_exact_match():
    contact = {"name": "Aziz", "custom_fields_values": [{"values": [{"value": "https://t.me/Aziz_Brand"}]}]}
    assert ctx_mod._mentions_username(contact, "aziz_brand")
    assert not ctx_mod._mentions_username({"name": "aziz_brand", "custom_fields_values": []}, "aziz_brand")


def test_memory_cache_is_bounded(monkeypatch):
    monkeypatch.setattr(ctx_mod, "MAX_CHATS", 3)
    ctx_mod._MEMORY.clear()
    for chat in range(5):
        ctx_mod.record_message(chat, "Mijoz", "salom", 1.0)
    assert list(ctx_mod._MEMORY) == [2, 3, 4]


@pytest.mark.asyncio
async def test_call_rows_as_dicts_are_read_by_column(monkeypatch):
    class _Cursor:
        async def fetchall(self):
            return [{"analyzed_at": "2026-12-01T10:00", "summary": "logo kelishildi", "outcome": "ok", "next_steps": "eskiz", "transcript": ""}]

    class _Conn:
        def execute(self, *a):
            return _Cursor()

    class _Db:
        def get_connection(self):
            return _Conn()

    monkeypatch.setattr("src.services.api_server.helpers._get_db_instance", lambda: _Db())
    ctx = ctx_mod.ClientContext(chat_id=1, phone="998901234567")
    await ctx_mod._load_calls(ctx, [5])
    assert "logo kelishildi" in ctx.calls[0]


def test_memory_keeps_arrival_order_within_same_second():
    ctx_mod._MEMORY.pop(654, None)
    ctx_mod.record_message(654, "Men", "javob", 10.7)
    ctx_mod.record_message(654, "Mijoz", "yangi savol", 10.0)
    assert [row[1] for row in ctx_mod._memory_rows(654)] == ["Men", "Mijoz"]


@pytest.mark.asyncio
async def test_busy_queue_still_records_message(wired, monkeypatch):
    handler._seen.clear()
    ctx_mod._MEMORY.pop(77, None)
    monkeypatch.setattr(handler, "MAX_PENDING", 0)
    result = await handler.handle_business_message(_message("bekor qiling"))
    assert result["reason"] == "busy"
    assert ctx_mod._memory_rows(77)[-1][2] == "bekor qiling"


@pytest.mark.asyncio
async def test_unknown_connection_is_fetched_then_authorized(monkeypatch):
    from src.api.routes.state import api_state

    monkeypatch.setattr("src.settings.settings.OWNER_ID", 42, raising=False)
    api_state.business_connections.pop("conn-new", None)

    class _Bot:
        async def call(self, method, payload):
            assert method == "getBusinessConnection"
            return {"id": "conn-new", "user": {"id": 42}, "is_enabled": True}

    conn = await handler._resolve_connection("conn-new", _Bot())
    assert handler._authorized(conn)
    assert handler._authorized({}) is False
    api_state.business_connections.pop("conn-new", None)


@pytest.mark.asyncio
async def test_lagging_history_is_not_fresh(monkeypatch):
    class _Msg:
        id, out, message, media, date = 5, False, "eski", None, None

    class _Client:
        async def get_messages(self, chat_id, limit):
            return [_Msg()]

    async def _client(owner_id):
        return _Client()

    monkeypatch.setattr(ctx_mod, "_owner_client", _client)
    assert await ctx_mod.still_latest(77, owner_id=42, message_id=9) is False
    assert await ctx_mod.still_latest(77, owner_id=42, message_id=5) is True


def test_username_match_rejects_url_suffix():
    contact = {"custom_fields_values": [{"values": [{"value": "https://evil.example/t.me/aziz_brand"}]}]}
    assert not ctx_mod._mentions_username(contact, "aziz_brand")


@pytest.mark.parametrize("text", ["Rahmat katta", "Хоп", "ok!", "👍", "Рахмат ака", ""])
def test_short_acks_are_skipped(text):
    from src.services.core.business_reply import filters

    assert filters.skip_reason({"from": {"id": 77}, "text": text}) == "short_ack"


def test_real_question_is_not_skipped():
    from src.services.core.business_reply import filters

    assert filters.skip_reason({"from": {"id": 77}, "text": "Logo qachon tayyor?"}) == ""


def test_bots_and_team_are_skipped():
    from src.services.core.business_reply import filters

    assert filters.skip_reason({"from": {"id": 5, "username": "AvtotestPulBot"}, "text": "Obuna boʻling"}) == "bot"
    assert filters.skip_reason({"from": {"id": 9, "username": "jb_moliya"}, "text": "Kanalga qoʻshing"}) == "team_member"
    assert filters.is_staff_phone("998930001050")


@pytest.mark.asyncio
async def test_generate_retries_once_after_failure(monkeypatch):
    monkeypatch.setenv("MRJON_REPLY_PROVIDERS", "gemini")
    monkeypatch.setattr(llm, "system_prompt", lambda: "sys")
    calls, sleeps, probes = [], [], []

    async def _sleep(delay):
        sleeps.append(delay)

    async def _router(provider, prompt, system, probe=False):
        calls.append(provider)
        probes.append(probe)
        if len(calls) == 1:
            raise RuntimeError("429")
        return "Ertaga yozaman."

    monkeypatch.setattr(llm.asyncio, "sleep", _sleep)
    monkeypatch.setattr(llm, "_router", _router)
    draft = await llm.generate("ctx", "salom")
    assert draft.text == "Ertaga yozaman." and len(calls) == 2
    assert sleeps == [llm.RETRY_DELAY] and probes == [False, True]


@pytest.mark.asyncio
async def test_ack_is_recorded_but_not_queued(wired):
    handler._seen.clear()
    ctx_mod._MEMORY.pop(77, None)
    result = await handler.handle_business_message(_message("Rahmat katta"))
    assert result["reason"] == "short_ack"
    assert ctx_mod._memory_rows(77)[-1][2] == "Rahmat katta"


def test_style_pairs_skip_acks_and_old_messages():
    from datetime import datetime, timedelta, timezone

    from src.services.core.business_reply import style_memory

    now = datetime.now(timezone.utc)

    class M:
        def __init__(self, text, out, days_ago):
            self.message, self.out, self.date = text, out, now - timedelta(days=days_ago)

    msgs = [
        M("eski savol", False, 2000), M("eski javob", True, 2000),
        M("Logo narxi qancha?", False, 3), M("Paketga qarab, ertaga taqdimot tashlayman", True, 3),
        M("Rahmat", False, 2), M("Xop", True, 2),
    ]
    pairs = style_memory.pair_messages(msgs, now - timedelta(days=365 * 3))
    assert [(c, r) for c, r, _ in pairs] == [("Logo narxi qancha?", "Paketga qarab, ertaga taqdimot tashlayman")]


def test_style_pairs_reset_after_long_gap_and_drop_acks():
    from datetime import datetime, timedelta, timezone

    from src.services.core.business_reply import style_memory

    now = datetime.now(timezone.utc)

    class M:
        def __init__(self, text, out, hours_ago):
            self.message, self.out, self.date = text, out, now - timedelta(hours=hours_ago)

    msgs = [
        M("Logo qancha turadi?", False, 100), M("Yaxshi kun koʻrishga", True, 50),
        M("Rahmat", False, 5), M("Banner kerak edi", False, 4), M("Ertaga maket tashlayman", True, 3),
    ]
    pairs = style_memory.pair_messages(msgs, now - timedelta(days=30))
    assert [(c, r) for c, r, _ in pairs] == [("Banner kerak edi", "Ertaga maket tashlayman")]


@pytest.mark.asyncio
async def test_style_examples_rank_similar_and_mask(monkeypatch):
    from collections import Counter

    from src.services.core.business_reply import style_memory

    monkeypatch.setattr(style_memory, "_index", [])
    monkeypatch.setattr(style_memory, "_df", Counter())
    style_memory._add_to_index("Logotip narxi qancha boʻladi?", "5 000 000 dan boshlanadi, @manager yozadi")
    style_memory._add_to_index("Qachon uchrashamiz?", "Ertaga soat 3 da")
    found = await style_memory.examples("logotip narxi")
    assert len(found) == 1 and "[raqam]" in found[0] and "@[username]" in found[0]
    assert "Logotip" not in found[0]  # mijozning eski matni promptga bormaydi


def test_secret_like_pairs_are_not_saved():
    from src.services.core.business_reply import style_memory

    assert style_memory._SECRET.search("parolim: qwerty")
    assert style_memory._SECRET.search("sk_live_" + "a" * 40)
    assert not style_memory._SECRET.search("Ertaga soat 3 da uchrashamiz")


def test_question_marks_are_not_acks():
    from src.services.core.business_reply import filters

    assert not filters.is_ack("???")
    assert filters.skip_reason({"from": {"id": 77}, "text": "?"}) == ""


def test_owner_reply_to_team_is_not_learned(monkeypatch):
    learned = []
    monkeypatch.setattr(handler, "_learn_from_owner", lambda chat_id, text, ts=None: learned.append(text))
    monkeypatch.setattr(handler, "_authorized", lambda conn: True)
    msg = {"business_connection_id": "c", "chat": {"id": 7100000006, "username": "jb_moliya"}, "text": "Xop, qilaman"}
    handler.record_business_message(msg, owner=True)
    assert learned == []
    handler.record_business_message({**msg, "chat": {"id": 555, "username": "client1"}}, owner=True)
    assert learned == ["Xop, qilaman"]


class _SqliteMemDb:
    def __init__(self):
        import sqlite3

        self.conn = sqlite3.connect(":memory:")
        self.conn.execute(
            "CREATE TABLE call_analyses ("
            "call_id TEXT, lead_id INTEGER, audio_url TEXT, analyzed_at TEXT, "
            "caller_phone TEXT, summary TEXT, outcome TEXT, next_steps TEXT, transcript TEXT)"
        )

    def get_connection(self):
        return self.conn


@pytest.mark.asyncio
async def test_draft_db_persistence_guards_and_restore(wired, monkeypatch):
    from src.services.core.business_reply import drafts

    db = _SqliteMemDb()
    monkeypatch.setattr("src.services.api_server.helpers._get_db_instance", lambda: db)
    wired["draft"] = llm.Draft(text="Kelishdik, juma.", provider="claude_max")
    bot = _FakeBot()

    res = await handler.process_business_message(_message(), client=bot, mode="draft")
    draft_id = res["draft_id"]
    # Restart simulatsiyasi: xotira boʻshaldi, qoralama DB dan olinadi
    drafts._PENDING_DRAFTS.clear()

    # Kill-switch yoqilganda yuborilmaydi va qoralama qayta tiklanadi
    async def _pulled():
        return True

    async def _not_pulled():
        return False

    monkeypatch.setattr(handler, "_kill_switch_pulled", _pulled)
    blocked = await handler.execute_draft_action("send", draft_id, actor_id=42, client=bot)
    assert blocked["ok"] is False and blocked["status"] == "blocked"
    monkeypatch.setattr(handler, "_kill_switch_pulled", _not_pulled)

    # Yuborishda tarmoq xatosi boʻlsa, qoralama tiklanadi va keyin bekor qilish mumkin
    class _FailBot:
        async def call(self, _m, _p):
            raise RuntimeError("network")

    failed = await handler.execute_draft_action("send", draft_id, actor_id=42, client=_FailBot())
    assert failed["ok"] is False and failed["status"] == "failed"

    dropped = await handler.execute_draft_action("drop", draft_id, actor_id=42, client=bot)
    assert dropped == {"ok": True, "status": "dropped", "message": "Qoralama bekor qilindi."}

    # Eskirgan suhbatda qoralama bekor qilinadi
    res2 = await handler.process_business_message(_message(), client=bot, mode="draft")
    wired["latest"] = False
    stale = await handler.execute_draft_action("send", res2["draft_id"], actor_id=42, client=bot)
    assert stale["ok"] is False and stale["status"] == "stale"


def test_untrusted_audio_urls_rejected_by_ssrf_guard(monkeypatch):
    from src.services.core.business_reply import calls as calls_mod

    monkeypatch.setenv("MOIZVONKI_DOMAIN", "pbx.company.uz")
    assert calls_mod.is_trusted_audio_url("https://jon.amocrm.ru/rec/1.mp3") is True
    assert calls_mod.is_trusted_audio_url("https://sub.kommo.com/rec/2.mp3") is True
    assert calls_mod.is_trusted_audio_url("https://pbx.company.uz/rec/3.mp3") is True
    assert calls_mod.is_trusted_audio_url("http://jon.amocrm.ru/rec/1.mp3") is False
    assert calls_mod.is_trusted_audio_url("https://evil.example/amocrm.ru/1.mp3") is False
    assert calls_mod.is_trusted_audio_url("https://169.254.169.254/latest/meta-data") is False


@pytest.mark.asyncio
async def test_calls_gemini_quota_falls_back_to_openai_and_persists_separately(monkeypatch):
    from src.services.core.business_reply import calls as calls_mod

    calls_mod._TRANSCRIPT_CACHE.clear()
    db = _SqliteMemDb()
    db.conn.execute(
        "INSERT INTO call_analyses VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("call-old", 100, "", "2026-12-01 10:00", "998901234567", "Qisqa xulosa", "ok", "qoʻngʻiroq", ""),
    )
    fetched = []

    class _QuotaErr(Exception):
        pass

    class _FakeAnalyzer:
        max_audio_mb = 19
        free_ai_router = None

        def __init__(self, amocrm=None, db=None):
            self.amocrm, self.db = amocrm, db

        def _is_excluded_phone(self, _p):
            return False

        def _looks_like_call_note(self, n):
            return n.get("note_type") in ("call_in", "call_out")

        def _find_audio_url(self, p):
            return p.get("link") if isinstance(p, dict) else None

        def _extract_call_duration_seconds(self, n):
            return int((n.get("params") or {}).get("duration") or 0)

        def _extract_call_id(self, n, _lid, url):
            return str((n.get("params") or {}).get("uniq") or n.get("id") or url)

        def _extract_phone_from_note(self, n):
            return str((n.get("params") or {}).get("phone") or "")

        async def _fetch_audio_bytes(self, url):
            fetched.append(url)
            return b"mp3", "audio/mpeg"

        async def _transcribe_inline(self, *_a, **_k):
            raise _QuotaErr("GeminiQuotaCooldownError")

        async def _transcribe_openai(self, *_a):
            return "[00:03] Mijoz: Ertaga shartnomani imzolaymiz."

    monkeypatch.setattr("src.services.core.call_analyzer.CallAnalyzer", _FakeAnalyzer)
    notes = [
        {
            "id": 1,
            "note_type": "call_in",
            "created_at": 1_733_470_000,
            "_source_lead_id": 100,
            "params": {"uniq": "call-old", "duration": 45, "phone": "+998901234567", "link": "https://jon.amocrm.ru/ok.mp3"},
        },
        {
            "id": 2,
            "note_type": "call_in",
            "created_at": 1_733_470_100,
            "params": {"uniq": "call-evil", "duration": 45, "link": "https://evil.example/steal.mp3"},
        },
    ]

    rows = await calls_mod.load_call_context(db=db, amo=object(), phone="998901234567", lead_ids=[0, 100], crm_notes=notes)
    assert fetched == ["https://jon.amocrm.ru/ok.mp3"]
    assert any("Ertaga shartnomani imzolaymiz." in r for r in rows)
    assert any("Qisqa xulosa" in r for r in rows)

    # Kesh tozalangandan keyin ham mrjon_call_transcripts dan oʻqiydi va qayta yuklamaydi
    calls_mod._TRANSCRIPT_CACHE.clear()
    rows2 = await calls_mod.load_call_context(db=db, amo=object(), phone="998901234567", lead_ids=[100], crm_notes=notes)
    assert len(fetched) == 1
    assert any("Ertaga shartnomani imzolaymiz." in r for r in rows2)


def test_crm_lead_ordering_and_history_phone_guards():
    from src.services.core.business_reply import crm_context

    contacts = [{"id": 1, "_embedded": {"leads": [{"id": 10}, {"id": 30}, {"id": 50}, {"id": 20}]}}]
    assert crm_context._ordered_lead_ids(contacts, linked_lid=20) == [20, 50, 30]

    ctx = ctx_mod.ClientContext(chat_id=1, name="Aziz Karimov", username="aziz_uz")
    assert crm_context._allow_history_phone_contact(
        {"name": "Aziz Karimov", "custom_fields_values": [{"values": [{"value": "@other"}]}]}, ctx, True
    ) is False
    assert crm_context._allow_history_phone_contact(
        {"name": "Dilshod Tursunov", "custom_fields_values": []}, ctx, True
    ) is False
    assert crm_context._allow_history_phone_contact(
        {"name": "Aziz Karimov", "custom_fields_values": [{"values": [{"value": "@aziz_uz"}]}]}, ctx, False
    ) is True


def test_groups_excludes_internal_with_or_without_minus100_prefix(monkeypatch):
    from types import SimpleNamespace
    from src.services.core.business_reply import groups

    monkeypatch.setattr("src.settings.settings.TEAM_GROUP_ID", -1001234567890, raising=False)
    monkeypatch.setattr("src.settings.settings.CRM_GROUP_ID", 0, raising=False)
    monkeypatch.setattr("src.settings.settings.HISOBCHI_FINANCE_GROUP_ID", 0, raising=False)
    monkeypatch.setattr("src.settings.settings.TASKS_GROUP_ID", 0, raising=False)
    internal = groups._internal_group_ids()
    assert groups.is_internal_group(SimpleNamespace(id=1234567890), internal) is True
    assert groups.is_internal_group(SimpleNamespace(id=-1001234567890), internal) is True
    assert groups.rank_group(SimpleNamespace(id=1234567890, title="Team"), "Aziz", internal) == (3, 999999)


def test_subsecond_followup_detected_via_message_id():
    from datetime import datetime, timezone
    from types import SimpleNamespace

    same_dt = datetime.fromtimestamp(1_733_500_000, timezone.utc)
    ctx = ctx_mod.ClientContext(chat_id=77)
    top = SimpleNamespace(id=201, date=same_dt, out=False, message="ikkinchi xabar")
    ctx_mod._compute_freshness(ctx, top, message_id=200, message_date=1_733_500_000, client_text="birinchi xabar")
    assert ctx.history_verified is True
    assert ctx.newer_incoming is True
    assert ctx.owner_replied_last is False


def test_register_business_draft_callbacks_ignores_plain_namespace():
    from types import SimpleNamespace

    handler.register_business_draft_callbacks(SimpleNamespace(name="dispatcher"))


@pytest.mark.asyncio
async def test_harvest_stops_quietly_when_userbot_disconnects(monkeypatch):
    from src.services.core.business_reply import style_memory

    class _Client:
        def is_connected(self):
            return False

        async def iter_dialogs(self, limit=None):
            yield object()

    style_memory._harvest_started = True
    await style_memory._run_harvest(_Client())
    assert style_memory._harvest_started is False


@pytest.mark.asyncio
async def test_harvest_resumes_until_marked_done(monkeypatch):
    from src.services.core.business_reply import style_memory

    spawned = []

    async def _load():
        style_memory._index = []
        return []

    monkeypatch.setattr(style_memory, "_load_index", _load)
    monkeypatch.setattr(style_memory, "spawn", lambda coro: (spawned.append(coro), coro.close()))
    for done, expected in ((False, 1), (True, 1)):
        async def _done(value=done):
            return value

        monkeypatch.setattr(style_memory, "_harvest_done", _done)
        style_memory._harvest_started = False
        await style_memory.ensure_harvest(object())
        assert len(spawned) == expected


@pytest.mark.asyncio
async def test_harvest_not_marked_done_when_a_chat_read_fails(monkeypatch):
    from types import SimpleNamespace
    from src.services.core.business_reply import style_memory

    marked = []

    async def _mark():
        marked.append(True)

    async def _no_sleep(_):
        return None

    monkeypatch.setattr(style_memory, "_mark_done", _mark)
    monkeypatch.setattr(style_memory.asyncio, "sleep", _no_sleep)

    class _Client:
        def is_connected(self):
            return True

        async def iter_dialogs(self, limit=None):
            yield SimpleNamespace(id=5, is_user=True, entity=SimpleNamespace(id=5, bot=False, is_self=False, username=""))

        def iter_messages(self, *_a, **_k):
            raise OSError("uzildi")

    with pytest.raises(ConnectionError):
        await style_memory.harvest(_Client())
    assert marked == []


@pytest.mark.asyncio
async def test_ensure_harvest_resets_latch_when_done_query_fails(monkeypatch):
    from src.services.core.business_reply import style_memory

    async def _load():
        style_memory._index = []
        return []

    async def _boom():
        raise RuntimeError("db yoʻq")

    monkeypatch.setattr(style_memory, "_load_index", _load)
    monkeypatch.setattr(style_memory, "_harvest_done", _boom)
    style_memory._harvest_started = False
    await style_memory.ensure_harvest(object())
    assert style_memory._harvest_started is False


def test_index_ignores_replayed_duplicates(monkeypatch):
    from collections import Counter
    from src.services.core.business_reply import style_memory

    monkeypatch.setattr(style_memory, "_index", [])
    monkeypatch.setattr(style_memory, "_df", Counter())
    style_memory._add_to_index("narxi qancha", "500 dan boshlanadi")
    style_memory._add_to_index("narxi qancha", "500 dan boshlanadi")
    assert len(style_memory._index) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("content", ["synthetic brief", ""])
async def test_media_reply_guard(wired, monkeypatch, content):
    from unittest.mock import AsyncMock

    bot = _FakeBot()
    msg = dict(_message("caption"), voice={"file_id": "synthetic"})
    monkeypatch.setattr(handler.media, "read", AsyncMock(return_value=content))
    generate = AsyncMock(return_value=llm.Draft(text="OK", provider="gemini"))
    monkeypatch.setattr(llm, "generate", generate)
    result = await handler.process_business_message(msg, client=bot, mode="draft")
    if content:
        assert content in generate.await_args.args[0]
        assert generate.await_args.args[1] == "caption"
        assert result["status"] == "draft"
    else:
        generate.assert_not_called()
        assert result["reason"] == "attachment_unreadable"


@pytest.mark.asyncio
async def test_live_reply_at_night(wired, monkeypatch):
    monkeypatch.setattr("src.time_utils.is_quiet_hours", lambda: True)
    wired["draft"] = llm.Draft(text="Qaysi hajmda?", provider="gemini")
    wired["latest"] = True
    result = await handler.process_business_message(_message("Qadoq dizayni kerak"), client=_FakeBot(), mode="live")
    assert result["status"] == "sent"
    result = await handler.process_business_message(_message("Salom"), client=_FakeBot(), mode="live")
    assert result["status"] == "sent"


@pytest.mark.asyncio
async def test_inbound_autonomy_no_approval_and_sales_handoff(wired, monkeypatch):
    from unittest.mock import AsyncMock
    monkeypatch.setenv("OISHA_INBOUND_NEGOTIATION", "1")
    monkeypatch.setattr(handler.handoff, "active_for_chat", AsyncMock(return_value=None))
    monkeypatch.setattr(handler.handoff, "resolve", AsyncMock())
    monkeypatch.setattr(handler, "_queue_handoff", AsyncMock(return_value={"status": "scheduled"}))
    monkeypatch.setattr(handler.negotiation, "history", AsyncMock(return_value=""))
    bot = _FakeBot()
    wired["draft"] = llm.Draft(text="Logotip qaysi soha uchun kerak?", provider="openai-codex")
    result = await handler.process_business_message(_message("Logotip kerak"), client=bot, mode="live")
    assert result["status"] == "sent"
    assert len(bot.calls) == 1 and bot.calls[0][1]["chat_id"] == 77
    wired["draft"] = llm.Draft(text="99 mln", provider="openai-codex")
    result = await handler.process_business_message(_message("Logo narxi qancha?"), client=bot, mode="live")
    assert result["provider"] == "catalog" and "99" not in bot.calls[-1][1]["text"]
    result = await handler.process_business_message(_message("Logo uchun chegirma bormi?"), client=bot, mode="live")
    assert result["status"] == "handoff" and len(bot.calls) == 2
    assert not handler._PENDING_DRAFTS
    wired["latest"] = False
    result = await handler.process_business_message(_message("Logo kerak"), client=bot, mode="live")
    assert result["reason"] == "conversation_moved_on"


@pytest.mark.asyncio
async def test_inbound_owner_private_never_enters_sales(wired, monkeypatch):
    from unittest.mock import AsyncMock
    monkeypatch.setenv("OISHA_INBOUND_NEGOTIATION", "1")
    monkeypatch.setenv("MRJON_HANDOFF_ENABLED", "1")
    write = AsyncMock()
    monkeypatch.setattr(handler.handoff, "on_client_message", write)
    monkeypatch.setattr(handler.handoff, "active_for_chat", AsyncMock(return_value={"state": "pending"}))
    monkeypatch.setattr(handler, "_queue_handoff", write)
    monkeypatch.setattr(handler.negotiation, "history", AsyncMock(return_value=""))
    wired["ctx"].lead_ids = [999]
    wired["draft"] = llm.Draft(text="Synthetic", provider="openai-codex", owner_reason="oilaviy masala")
    bot = _FakeBot()
    result = await handler.process_business_message(dict(_message("Salom"), date=1234), client=bot, mode="live")
    assert result["reason"] == "private_matter"
    assert not bot.calls
    write.assert_not_awaited()


def test_naming_word_and_explicit_provider_restriction(monkeypatch):
    from src.services.core.business_reply.automatic import response
    draft = llm.Draft(text="Naming qaysi soha uchun kerak?", provider="openai-codex")
    monkeypatch.delenv("MRJON_LIVE_PROVIDERS", raising=False)
    assert response("Naming", draft, "") == draft.text
    monkeypatch.setenv("MRJON_LIVE_PROVIDERS", "gemini")
    assert response("Naming", draft, "") is None
    assert response("Naming", llm.Draft(text="100 ming", provider="gemini"), "") is None


def test_private_markers_at_word_boundaries():
    assert not handler._is_private_matter("Отлично, нужен логотип")
    assert not handler._is_private_matter("Можно оплатить наличными?")
    assert handler._is_private_matter("По личному вопросу")
    assert handler._is_private_matter("Это семейное дело")


@pytest.mark.asyncio
async def test_automatic_claimed_seller_coaching_only_after_checks(wired, monkeypatch):
    from unittest.mock import AsyncMock
    monkeypatch.setenv("OISHA_INBOUND_NEGOTIATION", "1")
    monkeypatch.setenv("MRJON_HANDOFF_ENABLED", "1")
    coach = AsyncMock(return_value="claimed")
    monkeypatch.setattr(handler.handoff, "on_client_message", coach)
    monkeypatch.setattr(handler.handoff, "active_for_chat", AsyncMock(return_value={"state": "claimed"}))
    monkeypatch.setattr(handler.negotiation, "history", AsyncMock(return_value=""))
    bot = _FakeBot()
    text = "Отлично, нужен логотип"
    wired["draft"] = llm.Draft(text="Synthetic", provider="openai-codex", owner_reason="личное дело")
    await handler.process_business_message(_message(text), client=bot, mode="live")
    coach.assert_not_awaited()
    wired["draft"] = llm.Draft(text="Synthetic", provider="openai-codex")
    result = await handler.process_business_message(_message(text), client=bot, mode="live")
    assert result["reason"] == "seller_has_chat"
    coach.assert_awaited_once_with(77, text)
    assert not bot.calls
