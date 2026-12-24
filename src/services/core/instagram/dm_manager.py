"""
Instagram Direct avto-menejer (Oisha).

Reklamadan Directʼga yozgan mijozning savoliga avval qisqa javob beradi (narxni faqat
egasi tasdiqlagan roʻyxatdan aytadi, 2026-12-21), keyin qisqa savollar bilan ism, telefon, faoliyat
turi, ehtiyoj va taxminiy budjetni aniqlaydi, faoliyatga mos Jon Branding
xizmatini taklif qiladi. Telefon maʼlum boʻlishi bilan amoCRMʼda lid ochadi
(Hunter dedup: telefon va ig:<id>) va CRM guruhiga xabar yuboradi; keyingi maʼlumot
shu lidga izoh boʻlib qoʻshiladi, toʻliq boʻlganda "tayyor lid" xabari ketadi.
Toʻlov qobiliyati past yoki jiddiy boʻlmagan suhbatlar alohida belgilanadi.

Mijozga javob yuborish INSTAGRAM_DM_AUTOREPLY=1 boʻlmaguncha OʻCHIQ (egasi
tasdiqlashi kerak): oʻchiq holatda javob faqat draft boʻlib qoladi.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import structlog

from src.services.core.staff_schedule import WEEKDAY_NAMES
from src.time_utils import get_local_now

from .dm_policy import (  # noqa: F401 - can_send_reply shu yerdan olinadi
    FALLBACK_REPLY, REJECTED, SYSTEM_PROMPT, can_send_reply, crm_reply_mode, parse_lead_data,
)
from .dm_prices import (  # noqa: F401 - PRICE_REPLY va price_reply_for boshqa joylarda shu yerdan olinadi
    PATENT_PRICE_REPLY, PRICE_REPLY, SENTENCE_RE, amounts, drop_price_figures, price_reply_for, split_tag,
)

logger = structlog.get_logger("InstagramDMManager")

FIELDS = ("name", "phone", "activity", "need", "budget")
LOW_BUDGET_USD = 300  # bundan past budjet "toʻlov qobiliyati past" deb belgilanadi
USD_TO_UZS = 12_800

# Faoliyat kalit soʻzi -> mos xizmatlar (taklif uchun).
SERVICE_MAP: Dict[str, str] = {
    "kafe": "naming, logo, menyu va qadoq dizayni",
    "restoran": "naming, logo, menyu va interyer brendingi",
    "fastfood": "logo, qadoq dizayni va menyu",
    "food": "logo, qadoq dizayni va menyu",
    "qandolat": "logo va qadoq dizayni",
    "ishlab chiqarish": "logo, qadoq va brendbuk",
    "it": "naming, logo va brendbuk",
    "startap": "naming, logo va brendbuk",
    "klinika": "naming, logo va brendbuk",
    "stomatolog": "logo va brendbuk",
    "salon": "naming, logo va brendbuk",
    "doʻkon": "logo, brendbuk va qadoq",
    "magazin": "logo, brendbuk va qadoq",
    "kiyim": "naming, logo va qadoq (birka, paket)",
    "taʼlim": "naming, logo va brendbuk",
    "oʻquv": "naming, logo va brendbuk",
    "qurilish": "logo va brendbuk",
}
DEFAULT_SERVICE = "naming, logo va brendbuk"

# Mijoz shuncha marta javob yozmaguncha Oisha telefon raqam soʻramaydi
# (avval suhbat, keyin raqam: egasi, 2026-12-11).
PHONE_ASK_AFTER_TURNS = 2

_PHONE_ASK_RE = re.compile(r"raqam|telefon|qo.ng.iroq|номер|телефон|звон", re.IGNORECASE)
# Mijoz boshlashga tayyor: raqamni suhbat boshida ham soʻrasa boʻladi.
_READY_RE = re.compile(
    r"\bboshla(?:ymiz|ylik|sak)|qanday boshla|(?:buyurtma|zakaz)\s+(?:ber|qil)|shartnoma|kelishdik|\broziman|"
    r"qayer\w* to.?la|to.?lovni qanday|\btel qil|aloqaga chiq|uchrash|\b(?:bor|kel)(?:aman|sam|ay|sak|amiz)\b|"
    r"давайте нач|договор|хо(?:чу|тим) заказать|оплатить|наберите|встре[чт]|приеду|подъеду",
    re.IGNORECASE)
# Narx aytilgandan keyin shunday desa ham tayyor. Narxsiz «biz mebel qilamiz» rozilik emas.
_AGREE_RE = re.compile(
    r"\b(?:qilamiz|qilaylik|qilaver\w*|olaman|olamiz|bo.?pti|mayli|ma.?qul|xo.?p|хорошо|ладно|делаем|беру|соглас\w+|давайте)\b",
    re.IGNORECASE)
_NUMBER_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(mln|million|млн|ming|k|\$|usd|dollar|so.?m|sum)?", re.IGNORECASE)


@dataclass
class DMLead:
    data: Dict[str, str] = field(default_factory=dict)
    serious: bool = True
    callbacks: tuple[str, ...] = ()

    def missing(self) -> List[str]:
        return [f for f in FIELDS if not (self.data.get(f) or "").strip()]

    @property
    def complete(self) -> bool:
        return not self.missing()


# amoCRMʼga oxirgi yozilgan maʼlumot nusxasi (sender -> maydonlar). Yangi maydon chiqsa,
# Hunter shu lidga izoh qoʻshadi (telefon + ig:<id> dedup), yangi lid ochilmaydi.
_synced: Dict[str, tuple] = {}
# "Jiddiy emas" xabari bir marta yuborilgan suhbatlar.
_finalized: Dict[str, str] = {}
# Yigʻilgan maʼlumot (DB tarixida teglar saqlanmaydi; restartdan keyin LLM tarixdan qayta oladi).
_state: Dict[str, DMLead] = {}


def autoreply_enabled() -> bool:
    """Mijozga DM yuborish faqat egasi tasdiqlab envʼni yoqqanda. amoCRM yoʻli yoqilsa, bu yoʻl jim turadi."""
    wanted = os.getenv("INSTAGRAM_DM_AUTOREPLY", "0").strip().lower() in {"1", "true", "yes", "on"}
    return wanted and crm_reply_mode() != "on"


def extract_phone(text: str) -> str:
    """Mahalliy raqam yoki «+» bilan yozilgan chet el raqami. Notoʻgʻri raqamga qoʻngʻiroq qilgandan koʻra boʻsh yaxshi."""
    from .lead_dialog import extract_phone as read

    return read(text or "")


def merge(lead: DMLead, parsed: Optional[dict], user_text: str) -> DMLead:
    """LLM teglari + mijoz matnidagi telefonni yigʻadi; boʻsh qiymat eskisini oʻchirmaydi."""
    if parsed:
        for f in FIELDS:
            val = str(parsed.get(f) or "").strip()
            if val:
                lead.data[f] = val[:200]
        if parsed.get("serious") is False:
            lead.serious = False
    phone = extract_phone(user_text) or extract_phone(lead.data.get("phone", ""))
    if phone:
        lead.data["phone"] = phone
    elif lead.data.get("phone"):
        lead.data.pop("phone")  # LLM oʻylab topgan/notoʻgʻri raqam lid ochmasin
    return lead


def budget_usd(text: str) -> Optional[float]:
    """Taxminiy budjetni USD ga keltiradi; aniqlab boʻlmasa None."""
    m = _NUMBER_RE.search((text or "").replace(" ", ""))
    if not m:
        return None
    value = float(m.group(1).replace(",", "."))
    unit = (m.group(2) or "").lower()
    if unit in {"mln", "million", "млн"}:
        value *= 1_000_000
    elif unit in {"ming", "k"}:
        value *= 1_000
    if unit in {"$", "usd", "dollar"}:
        return value
    if value >= 100_000 or unit.startswith("so") or unit == "sum" or unit in {"mln", "million", "млн"}:
        return value / USD_TO_UZS
    return value  # kichik son, birliksiz — dollar deb olinadi


def quality_of(lead: DMLead) -> str:
    if not lead.serious:
        return "jiddiy emas"
    usd = budget_usd(lead.data.get("budget", ""))
    if usd is not None and usd < LOW_BUDGET_USD:
        return "past budjet"
    return "tayyor"


def status_of(lead: DMLead) -> str:
    """amoCRM manbasi va xabar uchun holat: sifat + toʻliqlik."""
    quality = quality_of(lead)
    if quality == "tayyor" and not lead.complete:
        return "maʼlumot yigʻilmoqda"
    return quality


def suggest_service(activity: str) -> str:
    a = (activity or "").lower()
    for key, service in SERVICE_MAP.items():
        if key in a:
            return service
    return DEFAULT_SERVICE


def summary(lead: DMLead, history: List[Dict[str, str]], last_text: str) -> str:
    d = lead.data
    lines = [
        f"Ism: {d.get('name', '-')}",
        f"Telefon: {d.get('phone', '-')}",
        f"Faoliyat: {d.get('activity', '-')}",
        f"Ehtiyoj: {d.get('need', '-')}",
        f"Budjet: {d.get('budget', '-')}",
        f"Tavsiya xizmat: {suggest_service(d.get('activity', ''))}",
        f"Sifat: {status_of(lead)}",
        "",
        "Suhbat (oxirgi xabarlar):",
    ]
    for h in history[-8:]:
        who = "Mijoz" if h.get("role") == "user" else "Oisha"
        lines.append(f"{who}: {(h.get('content') or '')[:200]}")
    lines.append(f"Mijoz: {last_text[:200]}")
    return "\n".join(lines)


def rebuild_lead(history: List[Dict[str, str]]) -> DMLead:
    """Oldingi Oisha javoblaridagi LEAD_DATA teglaridan holatni tiklaydi (restartga chidamli)."""
    from .dm_phones import phones

    lead = DMLead()
    for h in history:
        if h.get("role") == "assistant":
            merge(lead, parse_lead_data(h.get("content", "")), "")
        elif h.get("role") == "user":
            lead.callbacks = tuple(dict.fromkeys(lead.callbacks + phones(h.get("content", ""))))
    if lead.callbacks:
        lead.data["phone"] = lead.callbacks[0]
    return lead


def user_turns(history: List[Dict[str, str]]) -> int:
    """Oldingi suhbatda mijoz yozgan xabarlar soni (joriy xabar hisobga kirmaydi)."""
    return sum(1 for h in history if h.get("role") != "assistant")


def phone_ask_allowed(history: List[Dict[str, str]], user_text: str, lead: DMLead) -> bool:
    """Raqam soʻrash vaqti keldimi: mijoz yetarli javob berdi yoki oʻzi raqam/qoʻngʻiroq tilasa."""
    if lead.data.get("phone") or extract_phone(user_text):
        return True
    said = [user_text or "", *(h.get("content") or "" for h in history if h.get("role") == "user")]
    if any(_PHONE_ASK_RE.search(text) for text in said):
        return True  # mijozning oʻzi qoʻngʻiroq yoki raqam haqida yozdi (yoki telefon sotadi)
    if _READY_RE.search(user_text or ""):
        return True
    if _AGREE_RE.search(user_text or "") and any(
            amounts(h.get("content") or "") for h in history if h.get("role") == "assistant"):
        return True  # narxni eshitib rozi boʻldi: yakun shu yerda, raqam soʻralmasa imkoniyat ketadi
    return user_turns(history) >= PHONE_ASK_AFTER_TURNS


def drop_early_phone_ask(reply: str) -> str:
    """Erta raqam soʻragan gaplarni olib tashlaydi; LEAD_DATA tegi saqlanadi."""
    body, tag = split_tag(reply)
    kept = [sentence for sentence in SENTENCE_RE.findall(body) if not _PHONE_ASK_RE.search(sentence)]
    return ("".join(kept).strip() or FALLBACK_REPLY) + tag


async def generate_reply(user_text: str, history: List[Dict[str, str]], lead: DMLead, rejected: str = "") -> str:
    """rejected: filtr hozirgina toʻxtatgan javob, model uni takrorlamasin."""
    known = {k: v for k, v in lead.data.items() if v}
    hist = "\n".join(
        f"{'Mijoz' if h.get('role') == 'user' else 'Oisha'}: {(h.get('content') or '')[:600]}" for h in history[-20:]
    )
    hint = ""
    if lead.data.get("activity"):
        hint = f"\nFaoliyatga mos xizmat: {suggest_service(lead.data['activity'])}."
    allowed = phone_ask_allowed(history, user_text, lead)
    missing = ", ".join(f for f in lead.missing() if f != "budget")  # pul haqida mijoz oʻzi gapirsagina yoziladi
    stage = (
        "\nBosqich: raqam yoki qulay vaqtni soʻrash mumkin."
        if allowed
        else "\nBosqich: hali raqam SOʻRAMA. Avval savoliga javob ber va bitta aniqlovchi savol ber."
    )
    now = get_local_now()  # mijoz «ertaga» desa, qaysi kun ekani bilinsin
    prompt = (
        f"Hozir: {WEEKDAY_NAMES[now.weekday()]}, {now:%d.%m.%Y %H:%M} (Toshkent)\n"
        f"Maʼlum maʼlumot: {json.dumps(known, ensure_ascii=False)}\n"
        f"Yetishmayapti: {missing or 'hech narsa'}{hint}{stage}\n\n"
        "Oldingi avtomatik javob yoki savolni takrorlama. Mijozning yangi savoliga javob ber.\n"
        f"Suhbat:\n{hist}\nMijoz: {user_text}\n\n{REJECTED.format(rejected[:600]) if rejected else ''}Oisha javobi:"
    )
    from src.services.core.instagram import astra_sales

    if astra_sales.enabled():
        text = await astra_sales.direct(prompt, history, user_text)
        if not text:
            bad = isinstance(text, astra_sales.Unusable)
            return astra_sales.Unusable.of(text.draft, FALLBACK_REPLY) if bad else FALLBACK_REPLY
        priced = drop_price_figures(text, " ".join([*(h.get("content") or "" for h in history[-4:]), user_text]))
        kept = priced if allowed else drop_early_phone_ask(priced)
        bad = priced != text or kept.startswith(FALLBACK_REPLY)
        return astra_sales.Unusable.of(split_tag(text)[0], kept) if bad else kept
    try:
        from src.services.core.instagram.ai_router import PLATFORM_DATA_PROVIDERS
        from src.services.utils.free_ai_router import get_free_ai_router

        result = await get_free_ai_router().generate_text(
            prompt, system=SYSTEM_PROMPT, max_tokens=300, temperature=0.5,
            providers=PLATFORM_DATA_PROVIDERS,
        )
        text = (result.text or "").strip()
        if text:
            text = drop_price_figures(text, user_text)
            return text if allowed else drop_early_phone_ask(text)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[DM-MANAGER] LLM fallback", error=type(exc).__name__)
    return FALLBACK_REPLY


async def handle_dm(
    sender_id: str,
    text: str,
    history: List[Dict[str, str]],
) -> tuple[str, DMLead, Optional[str]]:
    """Bitta DMʼni qayta ishlaydi.

    Qaytaradi: (Oisha javobi teglar bilan, lid holati, natija):
    natija = "created" (telefon bilan lid ochildi) | "updated" (shu lidga izoh qoʻshildi)
    | "not_serious" | None (oʻzgarish yoʻq).
    """
    lead = _state.get(sender_id) or rebuild_lead(history)
    _state[sender_id] = lead
    reply = await generate_reply(text, history, lead)
    from .dm_phones import phones

    merge(lead, parse_lead_data(reply), text)
    lead.callbacks = tuple(dict.fromkeys(lead.callbacks + phones(text)))
    if lead.callbacks:
        lead.data["phone"] = lead.callbacks[0]

    if not lead.data.get("phone"):
        if not lead.serious and sender_id not in _finalized:
            _finalized[sender_id] = "not_serious"
            await asyncio.to_thread(notify_lead, sender_id, lead, history, text, None)
            return reply, lead, "not_serious"
        return reply, lead, None

    # Telefon bor: lid darhol ochiladi; ism va qolgan maydonlar keyin shu lidga izoh boʻladi.
    snapshot = tuple(lead.data.get(f, "") for f in FIELDS) + (lead.callbacks, lead.serious)
    previous = _synced.get(sender_id)
    if previous == snapshot:
        return reply, lead, None

    from src.services.core.instagram.lead_qualifier import sync_lead_to_amocrm

    lead_id = await sync_lead_to_amocrm(
        name=lead.data.get("name") or "Instagram mijozi",
        phone=lead.data["phone"],
        details=summary(lead, history, text),
        source=f"Instagram Direct ({status_of(lead)})",
        ig_user_id=sender_id,
        callbacks=lead.callbacks,
    )
    if previous is None:
        from .direct_recovery import save_notice
        await asyncio.to_thread(save_notice, sender_id, lead, lead_id is not None)
    if lead_id is None:
        logger.warning("[DM-MANAGER] amoCRM lead not synced yet", sender_id=sender_id)
        return reply, lead, None
    _synced[sender_id] = snapshot
    became_complete = lead.complete and previous is not None and "" in previous[: len(FIELDS)]
    became_not_serious = not lead.serious and previous is not None and previous[-1] is True
    if previous is None or became_complete or became_not_serious:
        await asyncio.to_thread(notify_lead, sender_id, lead, history, text, lead_id)
    return reply, lead, "created" if previous is None else "updated"


def notify_lead(
    sender_id: str,
    lead: DMLead,
    history: List[Dict[str, str]],
    last_text: str,
    lead_id: Optional[int],
    ready: bool = False,
) -> None:
    """CRM guruhiga yangi / tayyor / past sifatli lid xabari. ready: raqam olindi, sotuvchi qoʻngʻiroq qilsa boʻladi."""
    import html

    from src.services.core.instagram_agent import post_crm_message

    esc = html.escape
    quality = quality_of(lead)
    if quality == "jiddiy emas":
        title = "🚫 INSTAGRAM DIRECT: jiddiy boʻlmagan suhbat"
    elif ready or lead.complete:
        title = "✅ INSTAGRAM DIRECT: tayyor lid"
    else:
        title = "🆕 INSTAGRAM DIRECT: yangi lid (maʼlumot yigʻilmoqda)"
    if quality == "past budjet":
        title += " ⚠️ toʻlov qobiliyati past"
    d = lead.data
    body = (
        f"<b>{title}</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 <b>Ism:</b> {esc(d.get('name', '-'))}\n"
        f"📞 <b>Telefon:</b> {esc(d.get('phone', '-'))}\n"
        f"🏢 <b>Faoliyat:</b> {esc(d.get('activity', '-'))}\n"
        f"🎯 <b>Ehtiyoj:</b> {esc(d.get('need', '-'))}\n"
        f"💰 <b>Budjet:</b> {esc(d.get('budget', '-'))}\n"
        f"🧩 <b>Tavsiya:</b> {esc(suggest_service(d.get('activity', '')))}\n"
        f"🆔 <b>IG ID:</b> <code>{esc(sender_id)}</code>\n"
    )
    if lead_id:
        body += f"📋 <b>amoCRM lid:</b> <code>{lead_id}</code>\n"
    body += f"💬 <b>Oxirgi xabar:</b> <i>{esc(last_text[:300])}</i>"
    post_crm_message(body)
