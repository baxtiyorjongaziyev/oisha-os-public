"""Match internal actions to short drills. No network, writes, or customer text in outputs."""
from __future__ import annotations

import re
from collections import Counter

from src.services.core.academy_program import lesson, released_day
from src.services.core.crm.non_client_filter import is_text_marked_as_non_client
from src.services.core.crm.privacy_exclusions import is_private_contact
from src.services.core.crm.quiet_tag import is_quiet_lead

# Stage ids match pipelines_catalog. Unsorted, archive and closed statuses stay out.
_STEPS = {
    11162698: {
        89067962: (26, "Soʻrov sababini va xizmat qaysi mahsulot uchun kerakligini aniqlang."),
        87609518: (62, "Aloqa tarixi va kelishilgan vaqtni tekshiring. Takroriy urinishlarni koʻpaytirmang."),
        87609522: (27, "Nima oʻzgarishi kerakligini soʻrang. Javob va keyingi kelishuvni qayd qiling."),
        87609526: (54, "Uchrashuv maqsadi, qatnashchilar, vaqt va bitta mos misolni tayyorlang."),
        89380154: (55, "Uchrashuvdan qolgan ochiq savol, masʼul va javob sanasini tekshiring."),
        88871066: (39, "Taklif hajmi, qaror beruvchi va kelishilgan sanani tekshiring. Toʻlovga dalil kerak."),
    },
    10123318: {
        80215334: (14, "Brifdagi maqsad, topshiriladigan fayllar va muddatni masʼul bilan tekshiring."),
        80215338: (6, "Joriy bosqich natijasi va keyingi tekshiruv sanasini qayd qiling."),
        80215342: (28, "Tuzatishlarni brif bilan solishtiring. Yangi talabni alohida qayd qiling."),
        80215438: (39, "Tasdiqlangan maket, formatlar, foydalanish shartlari va qabul qiluvchini tekshiring."),
        86306514: (39, "Qoldiqni kelishuv va toʻlov dalillari bilan tekshiring. Taxminiy summa yozmang."),
        86076834: (24, "Topshirilgan natijani va foydalanishda qolgan muammoni qayd qiling."),
    },
    10947042: {
        86076846: (13, "Oldingi rad sababini, aloqa cheklovi va rozilikni tekshiring. Roziliksiz yozmang."),
        86076850: (17, "Oxirgi javobdan ehtiyoj oʻzgarganini tekshiring. Javob yoʻqligi rozilik bermaydi."),
        86076854: (23, "Yangilangan ehtiyoj va mijozning oʻzi aytgan muddatni qayd qiling."),
        86076858: (53, "Qiziqish paydo boʻlishiga sabab va uchrashuvdan kutilgan natijani aniqlang."),
        86076862: (14, "Bitta masʼulga avvalgi toʻsiq, yangi talab va kelishuvni topshiring."),
    },
    10427390: {
        82391146: (24, "0–10 tavsiya bahosini va sababini alohida qayd qiling. Javob boʻlmasa ball qoʻymang."),
        86076838: (33, "Keys, loyiha nomi yoki sharhni ishlatish uchun alohida rozilik borligini tekshiring."),
        82391150: (38, "Avval ochiq muammoni tekshiring. Qoʻshimcha taklifni faqat ehtiyojga bogʻlang."),
        82391154: (24, "Oxirgi foydalanish tajribasi va kelgusi ehtiyojni qayd qiling."),
    },
    10947046: {
        86076870: (23, "Hamkor auditoriyasi va ikkala tomon uchun foydani aniqlang."),
        86076874: (5, "Kichik sinov, uning mezoni va tekshirish vaqtini kelishing."),
        86076878: (39, "Kim nimani bajarishi va natijani qachon tekshirishini yozib oling."),
    },
}

# First specific match wins. Content is never interpolated into a task or prompt.
_SIGNALS = (
    (50, r"\b(?:avans|oldindan tolov|предоплат)"),
    (49, r"\b(?:salbiy (?:fikr|sharh)|yomon sharh|плох\w* отзыв)"),
    (48, r"\b(?:chegirma|skidka|скидк|чегирма)"),
    (45, r"\b(?:pul\w* yoq|mablag\w* yoq|byudjet yet|budjet yet|нет денег|пулим й[уў]қ)"),
    (46, r"\b(?:maslahatlash|sherigi?m? bilan|посоветую|маслаҳатлаш)"),
    (44, r"\b(?:oylab|oylanib|подума|[уў]йлаб)"),
    (47, r"\b(?:qimmat|arzonroq|дорого|дешевле|қиммат)"),
    (51, r"\b(?:savdolash|muddatni qisqar|торгова)"),
    (42, r"\b(?:ishonmay|shubha|сомнева|не доверя)"),
    (43, r"\b(?:hozir emas|keyinroq|не сейчас|кейинроқ)"),
    (52, r"\b(?:ikkilan|tanlay olmay|не могу выбрать)"),
    (41, r"\b(?:xavotir|ulgurmay|пережива)"),
    (40, r"\b(?:etiroz|mos kelma|возражен|эътироз)"),
)
_STOP = re.compile(
    r"\b(?:tinch qoy|bezovta qilma|aloqa qilma|yozma|qongiroq qilma|boglanma|aloqani toxtat|"
    r"rad etdi|butunlay rad|rad qildi|voz kech|qiziqma|kerak emas|spam\b|dublikat|arxiv|"
    r"не (?:звони|писа|пиши|беспокои|связыва)|отказ|тинч қ[ўу]й|ёзманг|боғланманг|dnc\b|do not contact)"
)
_TRACKS = {
    "salomlashish": (16, 26, 29, 62),
    "ehtiyojlar": (23, 24, 27, 28, 30, 31),
    "qiymat": (32, 33, 34, 35, 36, 38),
    "etirozlar": tuple(range(40, 53)),
    "yakunlash": (37, 39, 53, 54, 55, 61, 64),
    "muloqot_sifati": (7, 9, 15, 17, 18, 25, 59),
}


def _normal(text: str) -> str:
    plain = re.sub(r"['\x60´ʻʼ‘’]", "", str(text).casefold())
    return " ".join(plain.replace("ö", "o").replace("ğ", "g").split())


def _objection(text: str) -> int | None:
    return next((d for d, pattern in _SIGNALS if re.search(pattern, text)), None)


def _eligible(lead: dict, action: str, text: str) -> bool:
    if not action.strip() or "Amaliyot · " in action or _STOP.search(text):
        return False
    flags = ("closed_at", "is_deleted", "is_closed", "no_contact", "do_not_contact", "is_private", "_skip_drill")
    if any(lead.get(key) for key in flags) or is_quiet_lead(lead):
        return False
    if is_private_contact(lead_id=lead.get("id")):
        return False
    embedded = lead.get("_embedded") or {}
    contacts = [*(embedded.get("contacts") or []), *(lead.get("contacts") or [])]
    if any(is_private_contact(contact_id=c.get("id")) for c in contacts):
        return False
    tags = [*list(embedded.get("tags") or []), *list(lead.get("tags") or [])]
    labels = [str(t.get("name") if isinstance(t, dict) else t) for t in tags]
    labels.extend([lead.get("name") or "", action])
    return not any(_STOP.search(_normal(v)) or is_text_marked_as_non_client(v)[0] for v in labels)


def _reference(day: int) -> str:
    return f"#PS_{day:02d} · " if day <= released_day() else ""


def crm_hint(lead: dict, task_text: str, *, summary: str = "") -> str:
    """Coach an existing task, never select a recipient, deadline or state transition."""
    if not isinstance(lead, dict) or not isinstance(task_text, str):
        return ""
    try:
        pipeline, status = int(lead["pipeline_id"]), int(lead["status_id"])
        day, action = _STEPS[pipeline][status]
        text = _normal(f"{task_text} {summary or ''}")
        if not _eligible(lead, task_text, text):
            return ""
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return ""
    if pipeline == 11162698 and status not in (89067962, 87609518):
        match = _objection(text)
        if match:
            day, action = match, lesson(match).exercise
        elif "patent" in text or "tovar belgi" in text:
            day, action = 63, "Belgi va faoliyat turini aniqlang. Dastlabki tekshiruv bilan roʻyxatga olishni ajrating."
        elif status == 87609522 and any(k in text for k in ("brend", "logo", "qadoq", "identik")):
            day, action = 27, "Qayerda ishlatiladi? Hozirgi koʻrinish nimaga toʻsqinlik qilyapti? Bittadan soʻrang."
    return f"Amaliyot · {_reference(day)}{action}"


def reply_drill(message: str) -> str:
    text = _normal(message)
    if _STOP.search(text):
        return "Aloqa cheklovini hurmat qiling. Yangi murojaat taklif qilmang."
    day = _objection(text)
    return lesson(day).exercise if day else ""


def stage_drill(stage: str, index: int = 0) -> str:
    """Offer a rotating practice from a measured stage; no unpublished channel links."""
    track = _TRACKS.get(stage)
    if not track:
        return ""
    available = tuple(d for d in track if d <= released_day()) or track
    day = available[index % len(available)]
    return f"{_reference(day)}{lesson(day).exercise}"


def weekly_card(card: str, diagnosis, now) -> str:
    if not getattr(diagnosis, "has_diagnosis", False):
        return card
    stage = getattr(diagnosis, "growth_stage", None)
    drill = stage_drill(stage, now.isocalendar().week)
    if not drill:
        return card
    text = f"{card}\n\nAcademy · {drill}\nOisha bilan shaxsiy chatda /academy"
    return text if len(text) <= 3900 else card


def weekly_review(report: str, diagnoses) -> str:
    """A single team exercise on a repeated bottleneck. No individual exam scores."""
    from src.services.core.metasell.constants import STAGE_LABELS_UZ

    counts = Counter(d.growth_stage for d in diagnoses if getattr(d, "has_diagnosis", False)
                     and getattr(d, "growth_stage", None) in _TRACKS)
    if not counts:
        return report
    stage, count = counts.most_common(1)[0]
    if count < 2:
        return report
    text = (f"{report}\n\nJamoa mashqi · {STAGE_LABELS_UZ[stage]} ({count} ta kartada)\n"
            f"{stage_drill(stage)} Keyingi haftada shu bosqich oʻrtacha bahosi va "
            "kelishilgan keyingi qadamlar ulushini oldingi hafta bilan solishtiring.")
    return text if len(text) <= 3900 else report
