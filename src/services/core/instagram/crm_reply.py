"""Instagram Directʼda suhbatni Oisha menejergacha yoki uchrashuvgacha olib boradi. Javobni amoCRM yetkazadi (`crm_deal.py`).

INSTAGRAM_CRM_REPLY: test (standart) faqat mijoz «oisha sinov» deb yozgan suhbatga javob beradi, 1 hammaga, 0 oʻchiq.
"""
from __future__ import annotations

import asyncio
import html
import logging
import re
import time
from dataclasses import dataclass, replace

from ..business_reply.pricing import is_deferral
from ..crm.amocrm_pipeline_config import SALES_CLOSING_STATUS_ID
from ..crm.privacy_exclusions import is_private_chat, is_private_contact
from . import crm_deal as deals
from . import crm_inbox as inbox
from . import dm_manager as sales
from . import start_offer
from .dm_policy import crm_reply_mode as mode
from .dm_prices import is_russian
from .lead_qualifier import _to_latin
from .promise_filter import PHONE_LIKE

log = logging.getLogger(__name__)
ONLY_TEXT = "Ovozli xabar va rasmni hozircha koʻra olmayman. Savolingizni shu yerga yozib yuborasizmi?"
ONLY_TEXT_RU = "Голосовые и фото пока не вижу. Напишите, пожалуйста, вопрос текстом?"
_TYPING_PAUSE = 20  # odam ketma-ket yozayotgan boʻlishi mumkin
_HUMAN_WAIT = 900  # jamoadan odam yozishayotgan boʻlsa, unga beriladigan vaqt
_WINDOW = 23 * 3600  # Meta 24 soat beradi, bir soat zaxira
_RETRY = 600
_NO_DEAL_RETRY = 60  # amoCRM bitimni biroz kechikib ochishi mumkin
_NO_DEAL_WAIT = 180
_GIVE_UP = 1800
_PAUSE_AFTER_SILENCE = 1800
_WHEN = re.compile(  # raqam bergan mijoz qoʻngʻiroq vaqtini aytdi; «2 ta doʻkonim bor» bunga kirmaydi
    r"\bsoat\s*\d|\b\d{1,2}[:.]\d\d\b|\b\d{1,2}\s*(?:da|larda?|dan\s+keyin|gacha)\b|ertaga|bugun|indin|ertalab|kechqurun|"
    r"tush(?:dan|lik)|kunduz|istalgan|^\W*hozir\W*$|hozir\s+(?:tel|qo.?ng|gaplash|bo.?sh)|shanba|\bjuma\b|"
    r"завтра|сегодня|сейчас|\bутр|\bвечер|"
    r"после (?:обеда|работы)|\bв\s*\d{1,2}\b|понедельник|вторник|\bсред|четверг|пятниц|суббот", re.IGNORECASE)
_LEAVE_ME = re.compile(  # «yozmang, qoʻngʻiroq qiling», «ruscha yozmang» va «почему вы не пишите?» bunga kirmaydi
    r"^(?!.*(?:\d|\?|qo.?ng.?iroq|telefon|tel qil|звон|\bnega|nimaga|nima uchun|почему|ruscha|o.?zbekcha|по-русски))"
    r".*(?:^\W*yozmang|\b(?:menga|boshqa|endi|iltimos)\s+(?:\w+\s+)?yozmang|bezovta qilmang|не пишите|не беспокойте|отстань)",
    re.IGNORECASE)
_PROMISED = re.compile(  # «jamoamiz hisoblab beradi»; «aniqlab aytamiz» turidagilarni is_deferral taniydi
    r"(?:aniqlab|aniqlashtirib|hisoblab)\s+(?:ayt|ber|yoz|chiq)|(?:рас|по)счита(?:ет|ют)|уточн(?:ит|ят)", re.IGNORECASE)
_MEETING = re.compile(  # «vaqtni jamoamiz tasdiqlaydi»; «natija tasdiqlangach» esa toʻlov haqida
    r"(?:jamoa|vaqt|menejer|uchrashuv)\w*\s+(?:\S+\s+){0,5}tasdiqla(?:ydi|yman|ymiz|shadi|b\b)|подтверд(?:ит|им|ят)", re.IGNORECASE)
_MANAGER = re.compile(  # «davomini menejerimiz kelishib oladi»: raqam oldin berilgan boʻlsa ham menejer bilsin
    r"menejer\w*\s+(?:\S+\s+){0,6}(?:kelish|bog.?lan|qo.?ng.?iroq|yoz)|"
    r"менеджер.{0,40}(?:позвон|свяж|соглас|напиш)|(?:позвон|свяж|напиш).{0,30}менеджер", re.IGNORECASE)
_retry_at: dict[str, float] = {}


@dataclass
class Draft:
    raw: str  # tegi bilan, bazada shunday turadi
    body: str  # mijoz koʻradigan matn
    state: sales.DMLead
    history: list[dict]  # tegsiz
    new_phone: bool  # birinchi yoki oʻzgargan raqam
    ok: bool  # avtomatik yuborsa boʻladi
    person: str  # jamoadan odam kerak boʻlsa, sababi
    joke: bool  # hazil yoki spam: javob ham, ogohlantirish ham kerak emas
    personal: bool = False  # xizmatga aloqasiz gap: matni guruhga chiqarilmaydi


async def run_once(crm) -> int:
    """Javob kutayotgan suhbatlar bir martadan koʻriladi. Yuborilgan javoblar soni."""
    now = time.time()
    stuck = await _check_delivery(now)
    talks = await asyncio.to_thread(inbox.waiting, now, pause=_TYPING_PAUSE, human_wait=_HUMAN_WAIT, window=_WINDOW)
    talks = [talk for talk in talks if time.monotonic() >= _retry_at.get(talk.message, 0) and _in_scope(talk)]
    if not talks:
        return 0
    trouble = "Oisha javoblari mijozlarga yetmayapti. Mijozga siz javob bering." if stuck else ""
    try:
        target = None if stuck else await deals.setup(crm)
    except Exception as exc:  # noqa: BLE001 - sozlama yoʻq yo amoCRM jim: model bekorga soʻralmaydi
        log.warning("[IG-CRM] not ready: %s", exc if isinstance(exc, LookupError) else type(exc).__name__)
        trouble = "amoCRM sozlamasi ishlamayapti (maydon, bot yoki xabar hodisasi). Mijozga siz javob bering."
    sent = 0
    for talk in talks:
        try:
            sent += await (_later(talk, trouble) if trouble else _answer(talk, crm, target))
        except Exception as exc:  # noqa: BLE001 - bitta suhbat qolganlarini toʻxtatmasin
            deals.forget_setup()
            log.warning("[IG-CRM] deferred: %s %s", type(exc).__name__, exc if isinstance(exc, deals.NotSent) else "")
            await _later(talk, "Oisha javobini amoCRM yubormadi. Mijozga siz javob bering.")
    return sent


async def _check_delivery(now: float) -> bool:
    """Yetgani tasdiqlanmagan javob haqida jamoa biladi. True: ketma-ket ikkitasi yetmadi, Oisha yarim soat yozmaydi."""
    late = await asyncio.to_thread(inbox.unconfirmed, now)
    stuck = await asyncio.to_thread(inbox.stuck, now, _PAUSE_AFTER_SILENCE)
    for talk in late:
        log.error("[IG-CRM] unconfirmed stuck=%s", stuck)
        pause = " Ketma-ket ikkinchi marta, shu sabab Oisha yarim soat yozmay turadi." if stuck else ""
        await _tell_team("javob yetmagan boʻlishi mumkin", talk,
                         f"Mijozga yetgani tasdiqlanmadi. Directʼni koʻring.{pause}", draft=talk.text)
    return stuck


def _in_scope(talk: inbox.Talk) -> bool:
    if is_private_chat(talk.chat, talk.name) or is_private_contact(contact_id=talk.contact, lead_id=talk.lead or None):
        return False
    said = [talk.text, *(turn["content"] for turn in talk.history if turn["role"] == "user")]
    return mode() == "on" or _start(talk) or any(map(inbox.TRIAL.search, said))


def _start(talk: inbox.Talk) -> bool:
    """START deb yozdi va shu javobni hali olmagan."""
    return start_offer.wanted(talk.text, time.time()) and all(
        inbox.plain(turn["content"]) != inbox.plain(start_offer.TEXT) for turn in talk.history)


async def write(text: str, turns: list[dict]) -> Draft | None:
    """Keyingi javob. None: modellar jim, keyinroq qayta soʻraladi."""
    history = [{**turn, "content": inbox.TRIAL.sub("", _visible(turn["content"])).strip()} for turn in turns]
    if inbox.TRIAL.search(text):
        text = inbox.TRIAL.sub("", text).strip(" /") or "Salom"
    state = sales.rebuild_lead(turns)
    known = (sales.extract_phone(turn["content"]) for turn in reversed(turns) if turn["role"] == "user")
    before = next(filter(None, known), state.data.get("phone"))  # tuzatilgan boʻlsa, oxirgisi
    if before:
        state.data["phone"] = before
    if text:
        raw = await _ask(text, history, state)
        if raw is None:
            return None
        sales.merge(state, sales.parse_lead_data(raw), text)
    else:
        russian = is_russian(" ".join(turn["content"] for turn in history if turn["role"] == "user"))
        raw = f'{ONLY_TEXT_RU if russian else ONLY_TEXT} [LEAD_DATA: {{"service_request": true, "serious": true}}]'
    data, body, phone = sales.parse_lead_data(raw) or {}, _visible(raw), state.data.get("phone")
    person = str(data.get("odam") or "").strip()[:80] or ("" if raw else "Oisha yaroqli javob topa olmadi")
    fits = len(body.encode()) <= 1000  # Instagram bitta xabarda shuncha baytgacha oladi
    alone = not person and not _has_number(text)  # raqam yoki odam soʻralgan gap jimgina qolmaydi
    return Draft(raw, body, state, history, bool(phone) and phone != before,
                 fits and sales.can_send_reply(raw, body, history), person,
                 data.get("serious") is False and alone, data.get("service_request") is False and alone)


async def _ask(text: str, history: list[dict], state: sales.DMLead) -> str | None:
    """Filtr toʻxtatgan yoki narxi olib tashlangan matn darhol yana bir marta soʻraladi, model nimasi yaroqsizligini biladi.

    Boʻsh: ikkalasi ham yaroqsiz. None: modellar jim. Ikkalasida ham narx notoʻgʻri boʻlsa, narxsiz matn ketadi."""
    from .astra_sales import Unusable

    spare = rejected = ""
    for _ in range(2):
        raw = await sales.generate_reply(text, history, state, rejected)
        silent = raw.startswith(sales.FALLBACK_REPLY)
        if not isinstance(raw, Unusable):
            return (spare or None) if silent else raw
        spare, rejected = spare if silent else raw, raw.draft
    return spare


def _visible(text: str) -> str:
    return text.partition("[LEAD_DATA:")[0].strip()


async def _answer(talk: inbox.Talk, crm, target: tuple[int, int]) -> bool:
    if _only_emoji(talk):
        return await _skip(talk, "nothing to answer")
    try:
        lead = await deals.find(talk, crm)
    except deals.NoDeal as exc:
        if _start(talk):
            return await _hold_start(talk)
        if str(exc) or time.time() - talk.since < _NO_DEAL_WAIT:
            return await _later(talk, str(exc), _NO_DEAL_RETRY)
        return await _skip(talk, "no open deal")  # mavjud mijoz: ishini jamoa olib boryapti
    except deals.Person as exc:
        return await _hold(talk, str(exc))
    except deals.Quiet as exc:
        await _skip(talk, str(exc))
        if isinstance(exc, deals.Private):
            await asyncio.to_thread(inbox.forget, talk.chat)
        return False
    talk = replace(talk, lead=lead["id"])
    if _start(talk):
        return await _hold_start(talk)
    if lead["status_id"] == SALES_CLOSING_STATUS_ID:
        return await _hold(talk, "Bitim kelishuv bosqichida, narx va shartni siz aytgansiz. Javobni ham siz yozing.")
    if _LEAVE_ME.search(talk.text) or _LEAVE_ME.search(_to_latin(talk.text.lower())):
        return await _hold(talk, "Yozmaslikni soʻraganga oʻxshaydi, Oisha javob bermadi. Oʻqib koʻring.")
    if await asyncio.to_thread(inbox.too_many, talk.chat, time.time()):  # modeldan oldin: kredit umumiy
        return await _hold(talk, "Juda koʻp yozdi, bot boʻlishi mumkin. Suhbatni koʻring.")
    draft = await write(talk.text, talk.history)
    if not draft:
        return await _later(talk, "Oisha javob yoza olmadi. Mijozga siz javob bering.")
    if not draft.ok:
        if draft.joke:
            return await _skip(talk, "not serious")
        if draft.personal:
            note = "Shaxsiy gap yoki buyurtma haqida boʻlishi mumkin, Oisha javob bermadi. amoCRMʼda koʻring."
            return await _hold(talk, note, said="")
        note = draft.person or ("Oisha bunga oʻzi javob bermadi" if talk.text else "Yana ovoz yoki rasm yubordi, koʻring")
        return await _hold(talk, note, draft.body)
    if not await asyncio.to_thread(inbox.claim, talk, draft.raw, time.time()):
        return False  # mijoz yana yozdi, keyingi aylanishda birga javob beriladi
    sent = False
    try:
        await deals.send(lead, draft.body, crm, target)
        sent = True
        log.info("[IG-CRM] answered phone=%s", bool(draft.state.data.get("phone")))
    except deals.NotSent:
        await asyncio.to_thread(inbox.release, talk)
        raise
    finally:  # yuborish yiqilsa ham, berilgan raqam jamoaga borsin
        if not await _pass_number(talk, draft, crm) and sent:
            await _pass_on(talk, draft)
    return True


async def _pass_number(talk: inbox.Talk, draft: Draft, crm) -> bool:
    """Mijoz raqam berdi yoki raqamga oʻxshash narsa yozdi: javob ketgan-ketmaganiga qaramay jamoaga boradi."""
    phone = draft.state.data.get("phone")
    if draft.new_phone and await _first(f"raqam:{talk.chat}:{phone}"):
        await _first(f"vaqt:{talk.message}")  # shu gapning oʻzi ikkinchi xabar boʻlib bormasin
        await _hand_over(talk, draft, crm)
        return True
    unread = _number_topic(talk) if not sales.extract_phone(talk.text) else ""
    if not unread or not await _first(unread):
        return False
    await _tell_team("raqamni koʻring", talk, "Mijoz raqam yozganga oʻxshaydi, Oisha oʻqiy olmadi.", talk.text)
    return True


async def _pass_on(talk: inbox.Talk, draft: Draft) -> None:
    """Oisha javobi ketdi, lekin jamoadan ham ish kutiladi. Har birining mavzusi alohida: `_hold` xabari yutilmaydi."""
    phone, chat = draft.state.data.get("phone"), talk.chat
    if draft.person:
        if await _first(f"odam:{chat}"):
            await _tell_team("odam kerak", talk, f"{draft.person}. Oisha javob berdi, siz ham yozing.", talk.text, draft.body)
    elif _MEETING.search(draft.body):
        if await _few(f"uchrashuv:{chat}"):
            await _tell_team("uchrashuvni tasdiqlang", talk, f"Vaqtini jamoa tasdiqlaydi dedik. Raqami: {phone or 'yoʻq'}.",
                             talk.text, draft.body)
    elif _MANAGER.search(draft.body):
        if await _few(f"menejer:{chat}"):
            await _tell_team("mijoz tayyor", talk, f"Davomini menejer kelishadi dedik. Raqami: {phone or 'yoʻq'}.",
                             talk.text, draft.body)
    elif is_deferral(draft.body) or _PROMISED.search(draft.body):
        if await _first(f"vaʼda:{chat}"):
            await _tell_team("aniqlab aytish kerak", talk, "Oisha mijozga aniqlab aytamiz dedi. Javobini siz yozing.",
                             talk.text, draft.body)
    elif phone and (_WHEN.search(talk.text) or _WHEN.search(_to_latin(talk.text.lower()))):
        if await _first(f"vaqt:{talk.message}") and await _few(f"vaqt:{chat}"):
            await _tell_team("raqam bergan mijoz yana yozdi", talk,
                             f"Raqami {phone}. Qulay vaqtini aytgan boʻlishi mumkin.", talk.text)


async def _few(topic: str) -> bool:
    """3 soatda koʻpi bilan uch marta: mijoz vaqtni oʻzgartirsa ham jamoa bilsin."""
    for number in range(3):
        if await _first(f"{topic}:{number}"):
            return True
    return False


def _has_number(text: str) -> bool:
    return bool(sales.extract_phone(text)) or any(len(re.sub(r"\D", "", found)) >= 9 for found in PHONE_LIKE.findall(text))


def _number_topic(talk: inbox.Talk) -> str:
    """Gapda raqam bor: bu haqdagi xabar shu suhbatning oldingi xabari tufayli yutilib qolmasin."""
    return f"raqam:{talk.chat}:{sales.extract_phone(talk.text) or '?'}" if _has_number(talk.text) else ""


def _only_emoji(talk: inbox.Talk) -> bool:
    """👍 yoki ❤️ va oxirgi gapimiz savol emas: suhbat tugagan. «?» va «+» esa javob kutadi."""
    ours = next((_visible(turn["content"]) for turn in reversed(talk.history) if turn["role"] == "assistant"), "")
    return bool(talk.text and ours) and not ours.endswith("?") and not re.search(r"[\w?+]", talk.text)


async def _first(topic: str) -> bool:
    return await asyncio.to_thread(inbox.first, topic, time.time())


async def _later(talk: inbox.Talk, note: str, wait: int = _RETRY) -> bool:
    """Keyinroq qayta uriniladi. Mijoz yarim soatdan beri kutayotgan boʻlsa, odam chaqiriladi."""
    if len(_retry_at) > 3000:
        _retry_at.clear()
    _retry_at[talk.message] = time.monotonic() + wait
    return time.time() - talk.since > _GIVE_UP and await _hold(talk, note)


async def _skip(talk: inbox.Talk, why: str) -> bool:
    """Javob ham, ogohlantirish ham kerak emas."""
    await asyncio.to_thread(inbox.hold, talk, time.time(), True)
    log.info("[IG-CRM] held: %s", why)
    return False


async def _hold_start(talk: inbox.Talk) -> bool:
    """amoCRM bu javobni chiqaradi, lekin Instagram rad etadi (2113) va xatosi bizga koʻrinmaydi (2026-12-25)."""
    return await _hold(talk, f"{start_offer.INTEREST}. Oisha javobi Instagramʼga yetmayapti: tayyor matnni "
                             "Instagramʼning oʻzidan yuboring.", start_offer.TEXT)


async def _hold(talk: inbox.Talk, note: str, draft: str = "", said: str | None = None) -> bool:
    """Oisha yozmaydi, jamoa biladi. Bitta suhbat (yoki undagi raqam) boʻyicha 3 soatda bitta xabar."""
    log.info("[IG-CRM] held: person needed")
    if await asyncio.to_thread(inbox.hold, talk, time.time()) and await _first(_number_topic(talk) or talk.chat):
        await _tell_team("odam kerak", talk, note, (talk.text or "(ovoz yoki rasm)") if said is None else said, draft)
    return False


async def _tell_team(title: str, talk: inbox.Talk, note: str, said: str = "", draft: str = "") -> None:
    """Sotuv guruhiga. Matn mijozdan keladi: HTML belgilari tozalanadi, havola boʻlib qolmaydi."""
    from src.services.core.instagram_agent import post_crm_message
    from src.settings import settings

    name = html.escape(talk.name or "Mijoz")
    if talk.lead:
        name = f'<a href="https://{settings.AMOCRM_SUBDOMAIN}.amocrm.ru/leads/detail/{talk.lead}">{name}</a>'
    rows = [f"📩 <b>INSTAGRAM DIRECT: {title}</b>", f"👤 {name}", f"👉 {html.escape(note)}"]
    if said:
        rows.append(f"💬 Mijoz: <i>{html.escape(said[:500])}</i>")
    if draft:
        rows.append(f"✍️ Oisha: <i>{html.escape(draft)}</i>")
    await asyncio.to_thread(post_crm_message, "\n".join(rows))


async def _hand_over(talk: inbox.Talk, draft: Draft, crm) -> None:
    """Raqam berildi: kontaktga yoziladi va sotuvchiga tayyor mijoz boʻlib boradi."""
    state = draft.state
    if deals.hidden_phone(state.data["phone"]):
        return
    log.info("[IG-CRM] phone saved=%s", await deals.save_phone(talk, talk.lead, state.data["phone"], crm))
    state.data.setdefault("name", talk.name)
    await asyncio.to_thread(
        sales.notify_lead, f"crm-{talk.contact}", state, draft.history, talk.text, talk.lead, ready=True)


async def loop() -> None:
    from .direct_intake import _LIMIT, DirectCRM, _subscribe
    from .leadgen_router import _amocrm_instance

    await asyncio.sleep(40)
    clean_at = 0.0
    while True:
        try:
            if time.monotonic() >= clean_at:
                clean_at = time.monotonic() + 3600
                await asyncio.to_thread(inbox.clean, time.time())
            if mode():
                crm = DirectCRM(_amocrm_instance(), limiter=_LIMIT, max_retries=0)
                await _subscribe(crm)
                await run_once(crm)
        except Exception as exc:  # noqa: BLE001 - aylanish toʻxtamasin
            log.warning("[IG-CRM] cycle deferred: %s", type(exc).__name__)
        await asyncio.sleep(5 if mode() else 60)
