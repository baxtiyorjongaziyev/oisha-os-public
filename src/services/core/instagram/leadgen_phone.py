"""Choose at most one structurally valid phone from a Meta form."""
from __future__ import annotations

import re
import unicodedata

from ..crm.amocrm.phone_format import UZ_PHONE_PREFIXES, has_phone_syntax, normalize_amocrm_phone

_PHONE = re.compile(r"\+?(?:[0-9]|\(\+?[0-9]+\))(?:[ \u00a0\u202f-]*(?:[0-9]|\([0-9]+\)))*")


def canonical(value):
    """Validate a single answer before removing any formatting."""
    if type(value) not in (str, int):
        return ""
    # Telefon klaviaturasi qoʻshadigan koʻrinmas belgilar (masalan \u200f) raqam emas.
    raw = "".join(ch for ch in str(value) if unicodedata.category(ch) != "Cf")
    raw = raw.strip(" \u00a0\u202f")
    if not raw or len(raw) > 64 or not has_phone_syntax(raw):
        return ""
    # Only an exact integer spreadsheet suffix is disposable. A decimal
    # or other annotation must never contribute digits to a contact.
    raw = re.sub(r"^(\+?[0-9]+)\.0+$", r"\1", raw)
    if not _PHONE.fullmatch(raw) or "(0)" in raw:
        return ""
    original = re.sub(r"[^0-9]", "", raw)
    if "+" in raw and (original.startswith("0") or (original.startswith("8998") and len(original) == 13)):
        return ""
    if re.fullmatch(r"[0-9]{7,}[ \u00a0\u202f-]+[0-9]{7,}", raw):
        return ""
    value = normalize_amocrm_phone(raw)
    digits = re.sub(r"[^0-9]", "", value)
    if digits.startswith("00") and "+" not in raw:
        digits = digits[2:]
    if digits.startswith("998") and len(digits) != 12:
        return ""
    if digits.startswith("0") or not 10 <= len(digits) <= 15:
        return ""
    return "+" + digits


def select(answers):
    """Multiple equivalent spellings are one answer. Never join fragments."""
    numbers = set()
    incomplete = unsafe = False
    for value in answers:
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        number = canonical(value)
        if number:
            numbers.add(number)
        elif (type(value) in (str, int) and has_phone_syntax(value)
              and len(re.sub(r"[^0-9]", "", str(value))) < 9):
            incomplete = True
        else:
            unsafe = True
    if len(numbers) > 1:
        return "", "phone_conflict"
    if unsafe or (incomplete and not numbers):
        return "", "invalid_phone"
    return next(iter(numbers), ""), None


def _shown(value):
    """Short, single-line copy of an answer for the sales team (never used as a phone)."""
    text = " ".join(str(value).split())
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    return text[:80]


def _numbers(group):
    return [n for n in (canonical(v) for v in group if type(v) in (str, int)) if n]


def by_role(typed, native):
    """Resolve a form that asked twice: the customer's own answer, then Meta's prefill.

    Returns (phone, extra, issue). The lead stays held (issue) only when neither role
    has exactly one usable number. Every other number and unreadable answer is kept in
    ``extra`` for a seller to check — nothing else is written to the contact.
    """
    typed_phone, typed_issue = select(typed)
    native_phone, native_issue = select(native)
    phone = typed_phone or native_phone
    if not phone:
        return "", "", typed_issue or native_issue or "invalid_phone"
    notes = [n for n in _numbers(typed) + _numbers(native) if n != phone]
    for value in [*typed, *native]:
        if type(value) in (str, int) and str(value).strip() and not canonical(value):
            notes.append(f"xato yozilgan: {_shown(value)}")
    return phone, "; ".join(dict.fromkeys(notes)), None


def missing_country_code(answers):
    """"+90 123 45 67" kabi 998siz yozilgan oʻzbek raqami: 998 qoʻshib yuboriladi va belgilanadi.

    Faqat bitta shunday javob boʻlsa va boshqa yaroqli raqam boʻlmasa. Natija
    (phone, extra, None) yoki None — None boʻlsa lid avvalgidek ushlanadi.
    """
    guesses = {}
    for value in answers:
        if type(value) not in (str, int):
            continue
        raw = "".join(ch for ch in str(value) if unicodedata.category(ch) != "Cf").strip()
        if not raw:
            continue
        digits = re.sub(r"[^0-9]", "", raw)
        if (re.fullmatch(r"\+[0-9 ()\-]+", raw) and len(digits) == 9
                and digits[:2] in UZ_PHONE_PREFIXES and not digits.startswith("998")):
            guesses["+998" + digits] = raw
        elif not canonical(value):
            continue
        else:
            return None
    if len(guesses) != 1:
        return None
    phone, raw = next(iter(guesses.items()))
    return phone, f"xato yozilgan: {_shown(raw)} (998 qoʻshildi)", None
