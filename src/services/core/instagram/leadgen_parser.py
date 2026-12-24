"""
Leadgen form field parsing and extraction utilities.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Iterable, Optional

from src.services.core.instagram import leadgen_phone
from src.services.core.instagram.leadgen_formatter import clean_form_key
from src.time_utils import get_local_now, get_local_timezone

NAME_KEYS = {
    "full_name", "name", "first_name", "last_name", "ismingizni_yozing",
    "ismingiz_nima", "ismingiz", "ism", "fio", "mijoz_ismi", "client_name", "your_name",
}
PHONE_KEYS = {
    "phone", "phone_number", "telefon", "tel", "mobile_phone",
    "telefon_raqamingizni_kiriting", "telefon_raqamingizni_yozing", "telefon_raqam",
    "telefon_raqamingiz", "telefon_raqamingz", "what_is_your_phone_number", "aloqa_uchun_telefon",
}
EMAIL_KEYS = {"email", "email_address", "e_mail", "pochta", "elektron_pochta"}
# Meta oʻzi profil raqami bilan toʻldiradigan standart savol. Mijoz oʻzi yozgan
# javob (maxsus savol) undan ustun turadi: u aynan shu raqamga qoʻngʻiroq kutadi.
NATIVE_PHONE_KEYS = {"phone", "phone_number"}
# Ikkinchi raqam yoki xato yozilgan javob shu maydonga tushadi (telefon maydoni emas).
EXTRA_PHONE_KEY = "boshqa_raqam"


# Meta standart savollari forma tili rus boʻlsa ruscha nom bilan keladi.
_META_STANDARD_KEYS = {
    "polnoe_imya": "full_name", "imya": "first_name", "familiya": "last_name",
    "nomer_telefona": "phone_number", "telefon": "phone",
    "el_adres": "email", "elektronnaya_pochta": "email", "adres_elektronnoy_pochti": "email",
    "gorod": "city",
}


def _clean_key(value: str) -> str:
    key = clean_form_key(value)
    return _META_STANDARD_KEYS.get(key, key)


def _field_value(item: Dict[str, Any]) -> str:
    values = item.get("values")
    if isinstance(values, list):
        return ", ".join(str(v).strip() for v in values if str(v).strip())
    value = item.get("value")
    return str(value).strip() if value is not None else ""


def parse_form(field_data):
    """Resolve all phone answers before duplicate keys or display joins lose boundaries."""
    fields = {}
    answers = []
    roles = {True: [], False: []}
    phone_key = None
    shaped = []
    for item in field_data or []:
        if not isinstance(item, dict):
            continue
        key = _clean_key(str(item.get("name") or ""))
        if _is_phone_field(key):
            phone_key = phone_key or key
            values = item.get("values")
            own = []
            if isinstance(values, list):
                own.extend(values)
            elif values is not None:
                # A malformed collection is not evidence of a phone.
                own.append({})
            if "value" in item:
                own.append(item["value"])
            answers.extend(own)
            roles[key in NATIVE_PHONE_KEYS].extend(own)
            continue
        value = _field_value(item)
        if key and value:
            fields[key] = value
            shaped.append((key, item))
    if not answers:
        # Savol nomi notanish tilda yoki soʻz bilan kelsa ham, javobi aniq telefon
        # raqami boʻlgan yagona maydon telefon hisoblanadi (masalan "Nomer", "Номер").
        found = [(k, it) for k, it in shaped if _looks_like_phone_answer(k, it)]
        if len(found) == 1:
            key, item = found[0]
            fields.pop(key, None)
            own = list(item.get("values") or []) if isinstance(item.get("values"), list) else [item.get("value")]
            answers.extend(own)
            roles[False].extend(own)
            phone_key = "phone"
    phone, issue = leadgen_phone.select(answers)
    extra = ""
    if issue:
        phone, extra, issue = leadgen_phone.by_role(roles[False], roles[True])
    if issue == "invalid_phone":
        phone, extra, issue = leadgen_phone.missing_country_code(answers) or (phone, extra, issue)
    if phone:
        fields[phone_key] = phone
        if extra:
            fields[EXTRA_PHONE_KEY] = extra
    return fields, issue


_NOT_PHONE_WORDS = ("mablag", "budjet", "byudjet", "budget", "narx", "summa", "price", "cost",
                    "yosh", "age", "sana", "date", "son", "miqdor", "soni")


def _looks_like_phone_answer(key: str, item: dict) -> bool:
    if any(w in key for w in _NOT_PHONE_WORDS):
        return False
    values = item.get("values")
    own = values if isinstance(values, list) else [item.get("value")]
    own = [v for v in own if v is not None and str(v).strip()]
    return bool(own) and all(leadgen_phone.canonical(v) for v in own)


def flatten_field_data(field_data: Iterable[Dict[str, Any]]) -> Dict[str, str]:
    """Display fields never contain an unresolved phone answer."""
    return parse_form(field_data)[0]


def _is_name_field(key: str) -> bool:
    cleaned = _clean_key(key)
    if cleaned in NAME_KEYS:
        return True
    if any(w in cleaned for w in ("brend", "biznes", "brand", "company", "kompaniya", "nomi")):
        return False
    parts = cleaned.split("_")
    return "ism" in parts or "ismingiz" in parts or "fio" in parts or cleaned.startswith("ism")


def _is_phone_field(key: str) -> bool:
    cleaned = _clean_key(key)
    return cleaned in PHONE_KEYS or any(p in ("phone", "tel", "telefon") for p in cleaned.split("_"))


def _is_email_field(key: str) -> bool:
    cleaned = _clean_key(key)
    return cleaned in EMAIL_KEYS or any(p in ("email", "mail", "pochta") for p in cleaned.split("_"))


def _pick_name(fields: Dict[str, str]) -> str:
    for key in ("ismingizni_yozing", "ismingiz", "ism", "full_name", "name", "first_name", "fio", "client_name"):
        if fields.get(key) and fields[key].strip():
            return fields[key].strip()
    for key, val in fields.items():
        if _is_name_field(key) and val and val.strip():
            return val.strip()
    return ""


def _pick_phone(fields: Dict[str, str]) -> str:
    phone, _ = leadgen_phone.select(value for key, value in fields.items() if _is_phone_field(key))
    return phone


def _pick(fields: Dict[str, str], keys: set[str]) -> str:
    for key in keys:
        if fields.get(key):
            return fields[key]
    for key, value in fields.items():
        if key in keys or any(part in keys for part in key.split("_")):
            return value
    return ""


def _excluded_leadgen_keys(fields: Dict[str, str]) -> set[str]:
    return {k for k in fields if _is_name_field(k) or _is_phone_field(k) or _is_email_field(k)}


def resolve_lead_created_at(payload: Dict[str, Any], fallback: Optional[datetime] = None) -> str:
    """Return Meta lead created_time as local ISO-8601 (+05:00), SQLite-safe."""
    local_tz = get_local_timezone()
    raw = (payload or {}).get("created_time")
    parsed: Optional[datetime] = None

    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        if raw > 0:
            try:
                parsed = datetime.fromtimestamp(float(raw), tz=timezone.utc)
            except (OverflowError, OSError, ValueError):
                parsed = None
    elif isinstance(raw, str):
        text = raw.strip()
        if text.isdigit():
            try:
                parsed = datetime.fromtimestamp(int(text), tz=timezone.utc)
            except (OverflowError, OSError, ValueError):
                parsed = None
        elif text:
            normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
            try:
                parsed = datetime.fromisoformat(normalized)
            except ValueError:
                parsed = None

    if parsed is None:
        base = fallback or get_local_now()
        return base.astimezone(local_tz).isoformat() if base.tzinfo else base.replace(tzinfo=local_tz).isoformat()

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(local_tz).isoformat()
