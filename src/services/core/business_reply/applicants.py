"""Ish soʻrab yozgan nomzod mijoz emas: unga xizmat taklif qilinmaydi, suhbat egasida qoladi.

Aniq iboralar shu yerda ushlanadi, qolganini model "EGAGA: ishga nomzod" deb belgilaydi.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

REASON = "job_applicant"
_LETTERS = str.maketrans({"ö": "o", "ğ": "g", **dict.fromkeys("\u0027`´ʻʼ‘’")})

# Faqat ish qidirayotgan odam aytadigan gaplar.
_SEEKS = re.compile(
    r"\bvakansiya(?:si|ngiz)?\w* (?:boyicha|yuzasidan)|\bishga (?:kir(?:moqchi|sam\b|ish uchun)|joylash|topshirmoqchi)|"
    r"\bish (?:qidir|izla)(?:a?yap|moqda|i?b yur)|\b(?:rezyume|rezume)m|\bnomzod(?:man|im)|"
    r"\b(?:вакансия\w* бўйича|ишга (?:кирмоқчи|жойлаш|топширмоқчи)|иш (?:қидир|изла)яп)|"
    r"\bпо (?:вашей )?вакансии|\bищу работу|\bустроиться (?:к вам|на работу)|\bмо[её] резюме", re.I)
# Mijoz ham aytishi mumkin (masalan, eʼlon dizayni kerak): xizmat nomi boʻlsa, model hal qiladi.
_MENTIONS = re.compile(r"\b(?:vakansiya|rezyume|rezume|вакансия|вакансии|резюме)", re.I)
_SERVICE = re.compile(
    r"\b(?:logo|brend|dizayn|neyming|naming|qadoq|patent|buyurtma|лого|бренд|дизайн|нейминг|упаковк|қадоқ|заказ)", re.I)
# Eʼlondagi uch savolning javoblari: nima sotgan, eng yaxshi oyi, qachondan boshlaydi.
_ANSWERS = tuple(re.compile(pattern, re.I) for pattern in (
    r"\b(?:sotganman|sotardim|(?:oxirgi|avvalgi|oldingi) ish(?:im|joyim)|сотганман|охирги ишим|продавала?\b|последн\w+ работ)",
    r"\beng yaxshi oy|\bэнг яхши ой|\bлучш\w+ месяц",
    r"\b(?:boshlay olaman|boshlashim mumkin|ishga chiqa olaman|бошлай оламан|(?:могу|готова?) (?:начать|приступить|выйти))",
))


def _applies(text: str) -> bool:
    text = " ".join(text.translate(_LETTERS).split())
    answers = sum(bool(pattern.search(text)) for pattern in _ANSWERS)
    if _SEEKS.search(text) or answers == len(_ANSWERS):
        return True
    return not _SERVICE.search(text) and bool(_MENTIONS.search(text) or answers >= 2)


def is_applicant(text: str, history: Iterable[str] = ()) -> bool:
    """Shu xabar yoki suhbatdagi oldingi gaplari nomzodniki. Keyin xizmat soʻrasa, u yana mijoz."""
    if _applies(text):
        return True
    if _SERVICE.search(text.translate(_LETTERS)):
        return False
    said = [row.split("Mijoz:", 1)[1] for row in history if "Mijoz:" in row]
    return bool(said) and _applies("\n".join([*said, text]))


def marked(draft: Any) -> bool:
    """Model nomzodni taniganmi."""
    return bool(draft and re.search(r"\bnomzod", draft.owner_reason or "", re.I))
