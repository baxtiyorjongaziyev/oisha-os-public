"""Sotuv guruhidagi "TOʻLOV TASDIQLASH" kartasini Airtable uchun aniq maydonlarga ajratadi.

Aniq oʻqilmagan qiymat taxmin qilinmaydi: maydon None qoladi va moliyachiga koʻrsatiladi.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

_FIELD_RE = re.compile(r"^[^\w]*(?P<label>[^:\n]+?)\s*:\s*(?P<value>.*?)\s*$")
_NUMBER = r"\d(?:[\d\s.,]*\d)?"
_MLN = r"(?:\s*(?P<mln>mln|million|млн))?"
_AMOUNT_RE = re.compile(rf"(?P<num>{_NUMBER}){_MLN}", re.IGNORECASE)
_DUTY_RE = re.compile(
    rf"(?P<num>{_NUMBER}){_MLN}\s*(?:s\w?.?m\s*)?davlat\s+boji"
    rf"|davlat\s+boji\s*[:\-—]\s*(?P<num2>{_NUMBER})(?:\s*(?P<mln2>mln|million|млн))?",
    re.IGNORECASE,
)
_DATE_RE = re.compile(r"(\d{1,2})[./-](\d{1,2})[./-](\d{4})")
_USD_RE = re.compile(r"\$|usd|dollar", re.IGNORECASE)
MAX_AGE_DAYS = 90
MIN_UZS = 1000

# Tugma kaliti -> (yorliq, Airtable "Hisoblar" yozuvi, valyuta)
ACCOUNTS: Dict[str, tuple[str, str, str]] = {
    "nbu": ("NBU karta", "recNtlN2Sj7LDtkMG", "UZS"),
    "tbc": ("TBC karta", "recq0KsnYhoiDqLIR", "UZS"),
    "naqd": ("Naqd soʻm", "recTZ8GgVFBdZGf8s", "UZS"),
    "bank": ("Firma hisobi", "recHVOcCQkisfitiD", "UZS"),
    "korp": ("Korporativ karta", "rec2nqxFmK0Iu0eB8", "UZS"),
    "usd": ("Naqd dollar", "recseGjV7hF4L1vl7", "USD"),
}
# Birinchi mos kelgani olinadi.
CATEGORIES: List[tuple[re.Pattern[str], str, str]] = [
    (re.compile(r"patent|davlat boji"), "Patentlash xizmati", "rechBLlFskeWEy9Sb"),
    (re.compile(r"e[kx]s?pert|tekshiruv"), "Ekspert tekshiruv daromadi", "rec6Iu3VDsLiZu8RF"),
    (re.compile(r"naming|nom topish"), "Naming loyiha daromadi", "recZfiahYoNRbLxrM"),
]
DEFAULT_CATEGORY = ("Branding loyiha daromadi", "recGLyiTJBay9T7lt")


def parse_number(raw: str, mln: Optional[str] = None) -> Optional[int]:
    """ "6.760.000" -> 6760000, "18892785,27" -> 18892785, "1,5" + mln -> 1500000."""
    text = re.sub(r"\s+", "", raw or "")
    if mln:
        try:
            return round(float(text.replace(",", ".")) * 1_000_000)
        except ValueError:
            return None
    text = re.sub(r"[.,]\d{1,2}$", "", text)
    digits = re.sub(r"\D", "", text)
    return int(digits) if digits else None


def _amount(value: str) -> Optional[int]:
    match = _AMOUNT_RE.search(value)
    return parse_number(match.group("num"), match.group("mln")) if match else None


def _duty(text: str, amount: Optional[int]) -> Optional[int]:
    for line in text.splitlines():
        match = _DUTY_RE.search(line)
        if match:
            value = parse_number(match.group("num") or match.group("num2"),
                                 match.group("mln") or match.group("mln2"))
            return value if value and amount and value <= amount else None
    return None


def _date(value: str, today: date) -> Optional[date]:
    match = _DATE_RE.search(value)
    if not match:
        return None
    try:
        parsed = date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
    except ValueError:
        return None
    return parsed if today - timedelta(days=MAX_AGE_DAYS) <= parsed <= today else None


def _account_options(where: str, currency: str) -> List[str]:
    if currency == "USD":
        return ["usd"]
    lowered = where.lower()
    if "tbc" in lowered:
        return ["tbc"]
    if "nbu" in lowered:
        return ["nbu"]
    if "naqd" in lowered:
        return ["naqd"]
    if re.search(r"bank|firma|hisob", lowered):
        return ["bank"]
    if re.search(r"p2p|kart", lowered):
        return ["nbu", "tbc"]  # qaysi karta ekani yozilmagan: moliyachi tanlaydi
    return ["nbu", "tbc", "naqd", "bank"]


def category_for(service: str) -> tuple[str, str]:
    lowered = service.lower()
    for pattern, name, record_id in CATEGORIES:
        if pattern.search(lowered):
            return name, record_id
    return DEFAULT_CATEGORY


def parse_request(text: str, today: date) -> Dict[str, Any]:
    """Karta matni -> JSONʼga saqlanadigan soʻrov (karta ekanini chaqiruvchi tekshiradi)."""
    fields: Dict[str, str] = {}
    currency = "UZS"
    for line in (text or "").splitlines():
        match = _FIELD_RE.match(line)
        if not match or not match.group("value"):
            continue
        label, value = match.group("label").lower(), match.group("value")
        if "summa" in label:
            fields["amount"] = value
            currency = "USD" if _USD_RE.search(label + value) else "UZS"
        elif "sana" in label:
            fields["date"] = value
        elif "tushdi" in label:
            fields["where"] = value
        elif "mijoz" in label or "loyiha" in label:
            fields["client"] = value
        elif "turi" in label:
            fields["service"] = value
        elif "sotuvchi" in label:
            fields["seller"] = value
    amount = _amount(fields.get("amount", ""))
    if amount is not None and currency == "UZS" and amount < MIN_UZS:
        amount = None
    paid_on = _date(fields.get("date", ""), today)
    service = fields.get("service", "")
    where = fields.get("where") or service
    return {
        "text": text,
        "amount": amount,
        "currency": currency,
        "date": paid_on.isoformat() if paid_on else None,
        "client": fields.get("client"),
        "service": service,
        "seller": fields.get("seller"),
        "duty": _duty(text or "", amount) if currency == "UZS" else None,
        "accounts": _account_options(where, currency),
        "category": list(category_for(service)),
    }


def missing_fields(request: Dict[str, Any]) -> List[str]:
    """Bularsiz Airtableʼga yozib boʻlmaydi."""
    labels = {"amount": "summa", "date": "sana", "client": "mijoz"}
    return [label for key, label in labels.items() if not request.get(key)]
