"""Reels kalit soʻz qoidalari: izoh -> DM -> ochiq javob.

Qoida reelning permalink kodi (shortcode) boʻyicha topiladi. Roʻyxatda yoʻq
reellarga umumiy DEFAULT_CAMPAIGN ishlaydi, oddiy postlarga hech narsa.
Har izohga DM koʻpi bilan bir marta uriniladi: holat yuborishdan OLDIN bazaga yoziladi.
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, replace
from typing import Any, Dict, Optional

import requests
import structlog

from src.services.core.instagram.graph_version import graph_base
from src.services.core.instagram.lead_qualifier import QUESTION_MARKERS, _to_latin

logger = structlog.get_logger("InstagramReelCampaigns")

_SHORTCODE = re.compile(r"instagram\.com/(?:[\w.]+/)?(reel|reels|p)/([\w-]+)")
_WORD = re.compile(r"(?:\w|[‘’\u0027])+")
_MAX_DETAILS_CHARS = 60
_CLAIM_JOB = "ig_reel_campaign"
_permalinks: Dict[str, str] = {}  # media_id -> permalink, oʻzgarmaydi


@dataclass(frozen=True)
class ReelCampaign:
    code: str
    first_words: frozenset[str]  # izoh shu soʻz bilan boshlansa
    exact_words: frozenset[str]  # izoh faqat shu soʻzdan iborat boʻlsa
    dm_text: str
    public_ack: str
    facts: str = ""  # shu reeldagi oddiy savollar uchun AI konteksti
    details_dm: str = ""  # kalit soʻzdan keyin maʼlumot boʻlsa; {details} = oʻsha matn
    details_ack: str = ""
    min_detail_words: int = 1
    dm_failed_ack: str = ""  # boʻsh boʻlsa, DM ketmaganda ochiq javob yozilmaydi
    manual_rest: bool = False  # savol va kalit soʻzsiz koʻp soʻzli izoh AI ga emas, odamga


SJ01 = ReelCampaign(
    code="SJ-01",
    first_words=frozenset({"brand", "бранд"}),
    exact_words=frozenset({"brend", "бренд"}),
    dm_text="Assalomu alaykum! Izohingizni koʻrdim. Brend nomi tayyormi yoki hali oʻylayapsizmi?",
    public_ack="Rahmat! Directʼga yozdim.",
    facts=(
        "Video faktlari: brendni YTT yoki MChJ ochmasdan, jismoniy shaxs sifatida oʻz "
        "nomiga roʻyxatdan oʻtkazish mumkin. Keyin firma ochilsa, qayta patentlash shart "
        "emas; zarur boʻlsa, firmaga foydalanish huquqi alohida hujjat bilan beriladi. "
        "Faktlarda yoʻq huquqiy savolga taxmin bilan javob berma: aniqlashtirish "
        "kerakligini ayt."
    ),
)

SJ02 = ReelCampaign(
    code="SJ-02",
    first_words=frozenset({"brand", "бранд", "brend", "бренд"}),
    exact_words=frozenset(),
    dm_text="Assalomu alaykum! Izohingizni koʻrdim. Qaysi nomni tekshiramiz?",
    public_ack="Rahmat! Directʼga yozdim.",
    details_dm="Assalomu alaykum! «{details}» deb yozibsiz. Nom aynan shunday yoziladimi?",
    details_ack="Rahmat! Directʼga yozdim.",
    dm_failed_ack="Rahmat. Expert tekshiruv uchun nom va faoliyat turini Directʼga yozing.",
    manual_rest=True,
)

SJ03 = ReelCampaign(
    code="SJ-03",
    first_words=frozenset({"brand", "бранд"}),
    exact_words=frozenset({"brend", "бренд"}),
    dm_text="Assalomu alaykum! Izohingizni koʻrdim. Brendingiz nomi nima?",
    public_ack="Rahmat! Directʼga yozdim.",
    details_dm="Assalomu alaykum! «{details}» deb yozibsiz. Nomi shu, toʻgʻrimi?",
    details_ack="Rahmat! Directʼga yozdim.",
    min_detail_words=2,
    dm_failed_ack="Rahmat, izohingizni koʻrdim. Menga Directʼda yozing, oʻsha yerda davom ettiramiz.",
    manual_rest=True,
)

# Roʻyxatda yoʻq har qanday reel: faqat kalit soʻz, qolgan izohlar oddiy oqimda.
DEFAULT_CAMPAIGN = replace(SJ01, code="REELS", facts="")

BT02 = ReelCampaign(
    code="BT-02",
    first_words=frozenset({"brand", "бранд"}),
    exact_words=frozenset({"brend", "бренд"}),
    dm_text="Assalomu alaykum! Izohingizni koʻrdim. Qaysi davlatga chiqmoqchisiz va brendingiz nomi nima?",
    public_ack="Rahmat! Directʼga yozdim.",
    facts=(
        "Video faktlari: har davlatda tovar belgisi alohida himoya qilinadi. "
        "PREMIER misolida Qozogʻistondagi sotuvchi nomni oʻz nomiga roʻyxatdan oʻtkazib, "
        "bojxona reyestriga kiritgan; 262 ta kir yuvish mashinasi bojxonada toʻxtagan. "
        "2025-yil sentabrda sud daʼvoni rad etgan, 2026-yil fevralda ikkala roʻyxat bekor "
        "qilingan. Chet elga chiqishdan oldin nomni oʻsha davlatda ham roʻyxatdan oʻtkazish "
        "kerak. Faktlarda yoʻq huquqiy savolga taxmin bilan javob berma."
    ),
)

REEL_CAMPAIGNS: Dict[str, ReelCampaign] = {
    "DgYJeqgtWXb": SJ01,
    # Trial reellar, 2026-12-04 (T01-T10)
    "DgiY0OOMJZi": SJ01,  # T01
    "DgiYT1uMqnv": SJ01,  # T02
    "DgiZC9-s-JQ": SJ01,  # T03
    "DgiYmBKMtxq": SJ02,  # T04
    "DgiaMegsOJm": SJ02,  # T05
    "DgiZWG8MfVh": SJ02,  # T06
    "Dgiat_Qs28i": SJ03,  # T07
    "DgiaZpIs5Ur": SJ03,  # T08
    "DgiXpZ7MCDw": SJ03,  # T09
    "DgibEzhsjnP": SJ03,  # T10
    # BT-02 Trial reellar, 2026-12-13 (A/B/C)
    "Dg5DqrtNVan": BT02,  # A
    "Dg5EwOJtPtW": BT02,  # B
    "Dg5GFKQOsk3": BT02,  # C
}


def shortcode_of(permalink: Optional[str]) -> str:
    match = _SHORTCODE.search(permalink or "")
    return match.group(2) if match else ""


def campaign_for_permalink(permalink: Optional[str]) -> Optional[ReelCampaign]:
    match = _SHORTCODE.search(permalink or "")
    if not match:
        return None
    kind, code = match.groups()
    return REEL_CAMPAIGNS.get(code) or (None if kind == "p" else DEFAULT_CAMPAIGN)


def _words(text: Optional[str]) -> list[str]:
    return [w for w in (m.strip("‘’\u0027") for m in _WORD.findall((text or "").lower())) if w]


def matches_keyword(campaign: ReelCampaign, comment_text: Optional[str]) -> bool:
    words = _words(comment_text)
    if not words:
        return False
    return words[0] in campaign.first_words or (len(words) == 1 and words[0] in campaign.exact_words)


def _is_question(text: str) -> bool:
    words = [_to_latin(w) for w in _words(text)]
    return "?" in text or any(w in QUESTION_MARKERS or w.startswith("narx") for w in words)


def plan_reply(campaign: ReelCampaign, comment_text: Optional[str]) -> Optional[tuple[str, str]]:
    """(DM, ochiq javob). ("", "") odam javob beradi. None: oddiy oqim davom etadi."""
    text = comment_text or ""
    keyword = matches_keyword(campaign, text)
    if campaign.manual_rest and (_is_question(text) or (not keyword and len(_words(text)) > 1)):
        return "", ""
    if not keyword:
        return None
    if campaign.details_dm:
        from src.services.core.instagram.webhook_processor import is_safe_public_reply
        details = " ".join(text[_WORD.search(text).end():].split()).strip(" -–—:;,.!+«»\"()")
        if (
            len(_words(details)) >= campaign.min_detail_words
            and len(details) <= _MAX_DETAILS_CHARS
            and is_safe_public_reply(details)  # havola, @nom va telefon qaytarilmaydi
        ):
            return campaign.details_dm.replace("{details}", details), campaign.details_ack
    return campaign.dm_text, campaign.public_ack


def with_facts(campaign: Optional[ReelCampaign], caption: str) -> str:
    """AI uchun post matniga tasdiqlangan faktlarni qoʻshadi."""
    return f"{campaign.facts}\n\n{caption}".strip() if campaign else caption


def _resolve_db(db: Optional[Any]) -> Optional[Any]:
    if db is not None:
        return db
    try:
        from src.api.routes.state import api_state
        return api_state.db_instance
    except Exception:  # noqa: BLE001
        return None


async def handle_reel_keyword(
    campaign: Optional[ReelCampaign], *, comment_id: str, comment_text: str,
    commenter_id: str, commenter_name: str, access_token: str, db: Optional[Any],
    in_dialog: bool = False,
) -> Optional[str]:
    """None: qoidaga tegishli emas. Aks holda AI javobi yozilmaydi:
    "sent" DM ketdi, "failed" DM ketmadi, "held" mijozga hech narsa yuborilmadi.
    """
    plan = plan_reply(campaign, comment_text) if campaign else None
    if campaign is None or plan is None:
        return None
    dm_text, ack = plan
    db = _resolve_db(db)
    if db is None:
        logger.warning("[META] Reel campaign skipped: no database", comment_id=comment_id)
        return "held"
    try:
        if not await db.claim_job_run(_CLAIM_JOB, comment_id):  # atomar, jarayonlar orasida ham
            return "held"
    except Exception as exc:  # noqa: BLE001 - holat saqlanmasa yubormaymiz, keyingi aylanishda qayta uriniladi
        logger.error("[META] Reel campaign state failed", comment_id=comment_id, error=str(exc))
        return "held"

    from src.services.core.instagram_agent import notify_crm, reply_to_comment, send_ig_private_reply
    sent = bool(dm_text) and await asyncio.to_thread(send_ig_private_reply, comment_id, dm_text, access_token)
    if sent:
        from src.services.core.instagram.lead_dialog import ask_phone_in_comment
        outcome, ack = dm_text, ask_phone_in_comment(ack)
    elif dm_text:
        outcome, ack = "DM YUBORILMADI. Izohga qoʻlda javob bering.", campaign.dm_failed_ack
    else:
        outcome = "AVTOJAVOB YOʻQ. Izohga qoʻlda javob bering."
    if ack and not await asyncio.to_thread(reply_to_comment, comment_id, ack, access_token):
        outcome += "\n\nOCHIQ JAVOB CHIQMADI. Izohga qoʻlda javob bering."
    from src.services.core.instagram.lead_dialog import PHONE_HINT
    if outcome == dm_text and not in_dialog:
        outcome = f"{PHONE_HINT}\n\n{dm_text}"  # boshida: karta matni 300 belgida kesiladi
    if outcome != dm_text:  # DM suhbati ochilsa, jamoaga faqat tayyor lid boradi
        await asyncio.to_thread(
            notify_crm, f"Instagram {campaign.code}", commenter_name, commenter_id, comment_text, outcome,
        )
    if not dm_text:
        return "held"
    return "sent" if sent else "failed"


async def campaign_of_media(media_id: str, access_token: str) -> Optional[ReelCampaign]:
    """Media qaysi kampaniya reeli. Permalink olinmasa LookupError."""
    return campaign_for_permalink(await permalink_of_media(media_id, access_token))


async def permalink_of_media(media_id: str, access_token: str) -> str:
    """Media permalinki (keshlanadi). Olinmasa LookupError."""
    if media_id not in _permalinks:
        try:
            resp = await asyncio.to_thread(
                requests.get, f"{graph_base()}/{media_id}",
                params={"fields": "permalink", "access_token": access_token}, timeout=10,
            )
            if resp.status_code != 200:
                raise LookupError(f"HTTP {resp.status_code}")
            _permalinks[media_id] = resp.json().get("permalink") or ""
        except (requests.RequestException, ValueError) as exc:
            raise LookupError(type(exc).__name__) from None  # exc matnida token boʻlishi mumkin
    return _permalinks[media_id]


async def campaign_for_media(media_id: str, comment_text: str, access_token: str) -> Optional[ReelCampaign]:
    """Webhook uchun: permalink faqat izoh biror qoidaga mos kelsa soʻraladi."""
    if not media_id or not any(plan_reply(c, comment_text) for c in REEL_CAMPAIGNS.values()):
        return None
    campaign = await campaign_of_media(media_id, access_token)
    return campaign if campaign and plan_reply(campaign, comment_text) else None
