"""Chek, izoh va tuzatishdan bitta qoralama yigʻadi. Tarmoqqa chiqmaydi.

Aniq oʻqilmagan qiymat taxmin qilinmaydi: maydon None qoladi va moliyachidan soʻraladi.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

from src.services.core.finance.payment_card import CATEGORIES as INCOME_RULES
from src.services.core.finance.payment_card import ACCOUNTS, MIN_UZS, category_for, parse_request
from src.services.core.finance.receipts import transfer
from src.services.core.finance.receipts.transfer import IN, MOVE, OUT

UZS, USD = "UZS", "USD"
SUM_ONLY = ("nbu", "tbc", "bank", "korp")  # bu hisoblar soʻmda, dollar faqat naqd boʻladi
MAX_AGE_DAYS = 370
OLD_DAYS = 3  # dam olish kunlaridan keyin yuborilgan chek ogohlantirilmaydi
UNKNOWN_ACCOUNTS = ["nbu", "tbc", "bank"]

# Airtable "Moliya kategoriyalari". Qoidalar moliyachining oldingi yozuvlariga mos; birinchi mosi olinadi.
OUT_CATEGORIES: Dict[str, str] = {
    "Patent davlat boji va notarius (chiqim)": "recsFOG79B2sZWrE6",
    "Soliq va majburiy toʻlovlar": "rec50qW7WZtuY1BKJ",
    "Bank komissiyasi": "reczfc6iVZO91lj63",
    "Dasturiy taʼminot": "recDWpJmRkjThxuvT",
    "Ish haqi — bonus": "recqRggeyraUQ4kj1",
    "Freelancer va ishlab chiqarish": "recyZ9ckXhhwPcgTO",
    "Marketing va reklama": "recNKIyQ0x3Rn52Vn",
    "Ish haqi — oklad": "recvV3OaKFbNvOSKo",
    "Ofis va ijara": "recBVKl2bmaRp50LF",
    "Transport va xizmat safari": "recPGwCN9AdAOrB74",
    "Boshqa xarajat": "recCHI6bwdkPqAj2v",
}
IN_CATEGORIES: Dict[str, str] = {
    **{name: record_id for _, name, record_id in INCOME_RULES},
    "Branding loyiha daromadi": "recGLyiTJBay9T7lt",
}
_OUT_RULES = [(re.compile(pattern), name) for pattern, name in (
    (r"davlat bo[jg]|notarius", "Patent davlat boji va notarius (chiqim)"),
    (r"soli[qg]", "Soliq va majburiy toʻlovlar"),
    (r"komissiya|uslugasi", "Bank komissiyasi"),
    # Moliyachi telefon raqamiga toʻlovni ham shu yerga yozadi; "bonent" imlo xatosini ham oladi.
    (r"bonent|(?<!\d)(?:998 ?)?\d{2} ?\d{3} ?\d{2} ?\d{2} raqami|obuna|internet|gpt|claude|amocrm|moizvonki|paynet|domen|xosting|hosting|\bai\b",
     "Dasturiy taʼminot"),
    (r"bonus|\bkpi", "Ish haqi — bonus"),
    (r"dizayner|frilans|freelanc|namer|naming", "Freelancer va ishlab chiqarish"),
    (r"target|reklama|marketing|kurs|tushlik|obed|uchrashuv|trening|training|outsours|outsourc",
     "Marketing va reklama"),
    (r"oylik|oylig|avans|maosh", "Ish haqi — oklad"),
    (r"ijara|ofis|arenda", "Ofis va ijara"),
    (r"taksi|transport|yolkira|yol pul|benzin", "Transport va xizmat safari"),
)]
_TAG_RE = re.compile(r"#[ \t]*[\w.]+")
_DATE_RE = re.compile(r"(\d{1,2})[./-](\d{1,2})(?:[./-](\d{4}|\d{2}))?")
_AMOUNT_RE = re.compile(r"(?P<num>\d[\d\s.,]*)(?P<mln>mln|million|млн)?\s*(?:som|sum|uzs|сум)?", re.IGNORECASE)
_LABEL_RE = re.compile(
    r"^(?:(summa|sana|maqsad|izoh|hisob|karta|kategoriya|turi|mijoz|loyiha|sotuvchi|kirim|chiqim)\s*[:\-—]"
    r"|(summa|sana|maqsad|kategoriya)\s)\s*(.+)$", re.IGNORECASE)
_USD_RE = re.compile(r"\$|\busd\b|\bdollar\b")
_SUM_RE = re.compile(r"\b(?:som|sum|uzs|сум)\b")
_PLACE_RE = re.compile(r"tushdi\s*:\s*(.+)", re.IGNORECASE)
_USD_AMOUNT_RE = re.compile(r"(?:(?:\$|usd|dollar)\s*)?(\d[\d\s.,]*(?:mln|million|млн)?)\s*(?:(?:\$|usd|dollar)\s*)*")
_ACCOUNT_RE = (("korp", r"\bkorp(?:orativ)?\b"), ("tbc", r"\btbc\b"), ("nbu", r"\bnbu\b|\bmilliy\b|national bank"), ("bank", r"\bbank\b|\bfirma"),
               ("usd", _USD_RE.pattern), ("naqd", r"\bnaqd\b"))  # karta yozilgan boʻlsa, dollar belgisi uni yashirmaydi


def plain(text: Any) -> str:
    """Kichik harf, apostrofsiz: "Toʻlov", "tòlov" -> "tolov"."""
    lowered = re.sub(r"[ʻʼ‘’`´']", "", str(text or "").lower())
    return " ".join(lowered.translate(str.maketrans({"ò": "o", "ö": "o", "ğ": "g", "ş": "sh", "ç": "ch"})).split())


def number(value: Any) -> Optional[float]:
    """ "2 758 671,76" -> 2758671.76, "6.760.000" -> 6760000.0. Tiyin saqlanadi."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return round(float(value), 2) if 0 < value < 1e12 else None
    match = _AMOUNT_RE.fullmatch(plain(value))
    if not match:
        return None
    raw = re.sub(r"\s+", "", match.group("num"))
    if match.group("mln"):
        try:
            return round(float(raw.replace(",", ".")) * 1_000_000, 2)
        except ValueError:
            return None
    tail = re.search(r"[.,](\d{1,2})$", raw)
    whole = re.sub(r"\D", "", raw[:tail.start()] if tail else raw)
    amount = float(f"{whole or 0}.{tail.group(1) if tail else 0}")
    return amount if 0 < amount < 1e12 else None


def amount_in(text: Any) -> tuple[Optional[float], Optional[str]]:
    """Summa va aytilgan valyuta: "400$" -> (400, USD), "400 soʻm emas 400$" -> (400, USD), "500 000" -> (500000, None)."""
    value = re.split(r"\bemas\b", plain(text))[-1].strip(" ,.:")
    dollars, sums = bool(_USD_RE.search(value)), bool(_SUM_RE.search(value) or re.search(r"\d(?:som|sum|uzs|сум)\b", value))
    if dollars and sums:
        return None, None
    if dollars:  # "400$ 500$" bitta summaga qoʻshilib ketmasin
        match = _USD_AMOUNT_RE.fullmatch(value)
        value = match.group(1).strip() if match else ""
    amount = number(value)
    return amount, (USD if dollars else UZS if sums else None) if amount else None


def currency_of(draft: Dict[str, Any]) -> str:
    return str(draft.get("currency") or UZS)  # eski kartalarda valyuta saqlanmagan


def money(value: float, currency: str = UZS) -> str:
    text = f"{value:,.2f}".replace(",", " ").replace(".", ",").removesuffix(",00")
    return f"${text}" if currency == USD else f"{text} soʻm"


def day(value: Any, today: date) -> Optional[str]:
    """ISO yoki kun.oy[.yil]; kelajak va juda eski sana qabul qilinmaydi."""
    text = str(value or "").strip()
    try:
        parsed = date.fromisoformat(text)
    except ValueError:
        match = _DATE_RE.fullmatch(text)
        if not match:
            return None
        year = int(match.group(3) or today.year)
        try:
            parsed = date(year + 2000 if year < 100 else year, int(match.group(2)), int(match.group(1)))
        except ValueError:
            return None
    return parsed.isoformat() if today - timedelta(days=MAX_AGE_DAYS) <= parsed <= today else None


def account_in(text: Any) -> Optional[str]:
    lowered = plain(text)
    hits = [key for key, pattern in _ACCOUNT_RE if re.search(pattern, lowered)]
    return hits[0] if hits else None


def kind_of(caption: str, topic_id: Optional[int], in_topic: int, out_topic: int) -> Optional[str]:
    tags = " ".join(plain(t).replace(" ", "") for t in _TAG_RE.findall(caption or ""))
    if transfer.TAG_RE.search(tags):
        return MOVE
    if re.search(r"#kiri?m", tags):
        return IN
    if "#chiqim" in tags:
        return OUT
    return {in_topic: IN, out_topic: OUT}.get(topic_id or 0)


def purpose_in(caption: str) -> str:
    return " ".join(_TAG_RE.sub(" ", caption or "").split())[:200]


def categorize(kind: str, text: str) -> List[str]:
    if kind == MOVE:
        return list(transfer.CATEGORY)
    if kind == IN:
        return list(category_for(text))
    name = next((n for pattern, n in _OUT_RULES if pattern.search(plain(text))), "Boshqa xarajat")
    return [name, OUT_CATEGORIES[name]]


def build(kind: str, caption: str, receipt: Optional[Dict[str, Any]], today: date) -> Dict[str, Any]:
    """Moliyachi izohi maqsad va hisobda, chek esa summa va sanada ustun."""
    receipt = receipt or {}
    paid, fee = number(receipt.get("amount")), number(receipt.get("commission")) or 0.0
    draft: Dict[str, Any] = {
        "kind": IN if kind == IN else OUT, "caption": caption or "", "date": day(receipt.get("date"), today), "commission": 0.0,
        "currency": UZS, "receipt_no": re.sub(r"[^A-Za-z0-9-]", "", str(receipt.get("receipt_no") or ""))[:40],
        "client": None, "service": None, "seller": None, "duty": None, "to": None, "fee": 0.0, "notes": [],
    }
    tagged = account_in(" ".join(_TAG_RE.findall(caption or "")))
    if kind != IN:
        total = number(receipt.get("total"))
        # Hisobdan komissiya bilan birga yechiladi: qoldiq mos kelishi uchun jami yoziladi.
        if paid and not (total and paid <= total <= paid * 1.1 + 10_000):
            total = round(paid + fee, 2)
        draft["amount"] = total
        draft["commission"] = round(total - paid, 2) if paid and total else 0.0
        draft["purpose"] = purpose_in(caption) or str(receipt.get("purpose") or receipt.get("recipient") or "")[:200]
        _set_account(draft, tagged, account_in(receipt.get("bank")))
    else:
        _build_income(draft, caption, receipt, paid, tagged, today)
    _settle_currency(draft, receipt, paid, tagged)
    if str(receipt.get("status") or "").lower() == "failed":
        draft["notes"].append("Chekda toʻlov oʻtmagan deb koʻrsatilgan, tekshirib tasdiqlang.")
    age = (today - date.fromisoformat(draft["date"])).days if draft["date"] else 0
    if age > OLD_DAYS:  # soliq talabnomasi yoki shartnoma sanasi toʻlov sanasi deb oʻqilgan boʻlishi mumkin
        draft["notes"].append(f"Sana {age} kun oldingi. Pul shu kuni oʻtganini tekshiring.")
    transfer.settle(draft, kind, receipt.get("own_transfer") is True, kind_of(caption, None, -1, -2), plain(caption))
    draft["category"] = categorize(draft["kind"], draft["service"] or draft["purpose"])
    return draft


def _stated_usd(caption: str) -> tuple[bool, Optional[float]]:
    """Izohdagi "Summa" qatori dollardami va qancha."""
    for line in caption.splitlines():
        label, colon, value = line.partition(":")
        if colon and "summa" in label.lower() and _USD_RE.search(plain(f"{label} {value}")):
            return True, amount_in(value)[0]
    return False, None


def _settle_currency(draft: Dict[str, Any], receipt: Dict[str, Any], paid: Optional[float], tagged: Optional[str]) -> None:
    """Dollar faqat naqd dollar hisobiga yoziladi. Boshqa holda soʻmdagi summa soʻraladi, taxmin qilinmaydi."""
    on_receipt = str(receipt.get("currency") or UZS).upper()
    said, stated = _stated_usd(draft["caption"]) if draft["kind"] == IN else (False, None)
    if said or tagged == "usd" or (on_receipt == USD and tagged == "naqd"):
        place = _PLACE_RE.search(draft["caption"])
        where = plain(place.group(1)) if place else ""
        if tagged in SUM_ONLY or (not tagged and (account_in(where) in SUM_ONLY or re.search(r"p2p|kart", where))):
            draft["amount"] = None
            draft["notes"].append("Summa dollarda, hisob esa soʻmda. Hisobga soʻmda qancha tushganini yozing.")
            return
        seen = paid if on_receipt == USD else None
        if draft["kind"] == OUT and seen:
            seen = draft["amount"]  # komissiya bilan birga yechilgani build() da hisoblangan
        else:
            draft["commission"] = 0.0
        draft.update(currency=USD, accounts=["usd"], amount=stated or seen, duty=None)
        if stated and paid and (on_receipt != USD or abs(stated - paid) >= 0.01):
            draft["notes"].append(f"Izohda {money(stated, USD)}, chekda {money(paid, on_receipt)}.")
    elif on_receipt != UZS:
        draft["amount"] = None
        draft["notes"].append("Chek soʻmda emas. Hisobdan soʻmda qancha yechilganini yozing.")
    elif draft["kind"] == IN and draft["amount"] and draft["amount"] < MIN_UZS:
        draft["notes"].append(f"Kirim {money(draft['amount'])} juda kam. Dollarmi yoki soʻm, summani qayta yozing.")
        draft["amount"] = None


def _set_account(draft: Dict[str, Any], tagged: Optional[str], seen: Optional[str]) -> None:
    """Izohdagi hisob ustun. Faqat chekda koʻrinsa, moliyachi tugmadan tanlaydi, chekdagisi birinchi turadi:
    eski cheklar sinovida 11 tadan 3 tasida chekdagi bank Airtableʼdagi hisobga mos kelmagan."""
    if not tagged:
        draft["accounts"] = sorted(UNKNOWN_ACCOUNTS, key=lambda key: key != seen)
        return
    draft["accounts"] = [tagged]
    cards = ("nbu", "tbc")
    if seen and seen != tagged and seen in cards and tagged in cards:
        draft["notes"].append(f"Izohda {tagged.upper()}, chekda {seen.upper()}. Hisobni tekshiring.")


def _build_income(draft: Dict[str, Any], caption: str, receipt: Dict[str, Any], paid: Optional[float],
                  tagged: Optional[str], today: date) -> None:
    card = parse_request(caption or "", today)
    draft.update({key: card[key] for key in ("client", "service", "seller", "duty")})
    draft["purpose"] = " ".join(f"{card['client'] or ''} {card['service'] or ''}".split()) or \
        purpose_in(caption) or str(receipt.get("purpose") or "")[:200]
    draft["amount"] = paid or (float(card["amount"]) if card["amount"] else None)
    draft["date"] = draft["date"] or card["date"]
    draft["accounts"] = [tagged] if tagged else [a for a in card["accounts"] if a != "usd"] or list(UNKNOWN_ACCOUNTS)
    if paid and card["amount"] and card["currency"] == UZS and abs(paid - card["amount"]) >= 1:
        draft["notes"].append(f"Izohda {money(card['amount'])}, chekda {money(paid)}.")


def missing(draft: Dict[str, Any]) -> List[str]:
    labels = {"amount": "summa", "date": "sana", "purpose": "maqsad"}
    if draft["kind"] == MOVE:
        labels["to"] = "qabul qiluvchi hisob"
    return [label for key, label in labels.items() if not draft.get(key)]


def _find_category(kind: str, text: str) -> Optional[List[str]]:
    names = IN_CATEGORIES if kind == IN else OUT_CATEGORIES
    wanted = plain(text)
    for name, record_id in names.items():
        if wanted and wanted in plain(name):
            return [name, record_id]
    guess = categorize(kind, text)
    default = "Branding loyiha daromadi" if kind == IN else "Boshqa xarajat"
    return guess if guess[0] != default else None


def _correct_amount(draft: Dict[str, Any], value: str) -> Optional[str]:
    amount, currency = amount_in(value)
    if not amount:
        return f"Summani tushunmadim: {value}"
    currency = currency or currency_of(draft)
    accounts = draft["accounts"]
    if currency == USD:
        if draft["kind"] == MOVE:
            return transfer.NO_USD
        if len(accounts) == 1 and accounts[0] in SUM_ONLY:
            return f"{ACCOUNTS[accounts[0]][0]} soʻmda yuritiladi. Soʻmdagi summani yozing yoki naqd boʻlsa: hisob: naqd dollar"
        draft.update(accounts=["usd"], duty=None)
    elif draft["kind"] == IN and amount < MIN_UZS:
        return f"Kirim {money(amount)} juda kam. Dollar boʻlsa, {value.strip()}$ deb yozing."
    elif accounts == ["usd"]:
        draft["accounts"] = ["naqd"]
    draft.update(amount=amount, currency=currency, commission=0.0, fee=0.0)
    return None


def _correct_account(draft: Dict[str, Any], value: str) -> Optional[str]:
    account = account_in(value)
    if not account:
        return "Hisob: NBU, TBC, bank, korporativ, naqd yoki naqd dollar boʻlishi kerak."
    if draft["kind"] == MOVE:
        return transfer.apply(draft, plain(value), "")
    if account == "naqd" and currency_of(draft) == USD and not _SUM_RE.search(plain(value)):
        account = "usd"
    currency = ACCOUNTS[account][2]
    if currency != currency_of(draft):  # 400 soʻm 400 dollarga oʻzi aylanmaydi: summa qayta soʻraladi
        draft.update(currency=currency, amount=None, commission=0.0, duty=None)
    draft["accounts"] = [account]
    return None


def _correct_line(draft: Dict[str, Any], label: str, value: str, today: date) -> Optional[str]:
    """Bitta qiymatni qoʻyadi; tushunilmasa xato matnini qaytaradi."""
    if label == "transfer" or (label in ("turi", "kategoriya") and transfer.is_request(plain(value))):
        return transfer.apply(draft, plain(value), plain(draft["caption"]))
    if label == "summa":
        return _correct_amount(draft, value)
    if label in ("hisob", "karta"):
        return _correct_account(draft, value)
    if label in ("kirim", "chiqim"):  # "Kirim: 400$"
        return _correct_line(draft, "turi", label, today) or _correct_amount(draft, value)
    if label == "sana":
        parsed = day(value, today)
        if not parsed:
            return f"Sanani tushunmadim: {value}"
        draft["date"] = parsed
    elif label == "kategoriya" and draft["kind"] == MOVE:
        return "Ichki oʻtkazmaning kategoriyasi oʻzgarmaydi. Xarajat boʻlsa, turi: chiqim deb yozing."
    elif label == "kategoriya":
        found = _find_category(draft["kind"], value)
        if not found:
            names = IN_CATEGORIES if draft["kind"] == IN else OUT_CATEGORIES
            return "Bunday kategoriya yoʻq. Borlari: " + ", ".join(names)
        draft.update(category=found, category_fixed=True)
    elif label == "turi":
        kind = {"kirim": IN, "chiqim": OUT}.get(plain(value))
        if not kind:
            return "Turi: kirim, chiqim yoki transfer boʻlishi kerak."
        if draft["kind"] == MOVE:
            transfer.leave(draft, kind)
        if kind != draft["kind"]:
            draft.update(kind=kind, category_fixed=False)
    elif label in ("mijoz", "loyiha", "sotuvchi"):
        draft["seller" if label == "sotuvchi" else "client"] = value
        if label != "sotuvchi" and draft["kind"] == IN:
            draft["purpose"] = f"{value} {draft['service'] or ''}".strip()
    elif label in ("maqsad", "izoh"):
        draft["purpose"] = value[:200]
        draft["service"] = None
    else:  # taxmin qilib maqsadga yozilmaydi: shu sabab dollar tuzatishi yoʻqolib ketgan edi
        return f"Tushunmadim: {value}\nBu toʻlov maqsadi boʻlsa, boshiga maqsad: deb yozing."
    return None


def _guess_label(line: str) -> Optional[str]:
    if _DATE_RE.fullmatch(line):
        return "sana"
    if amount_in(line)[0]:
        return "summa"
    if re.fullmatch(r"(p2p |karta |hisob ){0,2}(tbc|nbu|bank|korporativ|naqd|dollar|usd)( karta(?:ga)?| hisob| dollar| usd| som)?", plain(line)):
        return "hisob"
    if transfer.is_request(plain(line)):
        return "transfer"
    return "turi" if plain(line) in ("kirim", "chiqim") else None


def _split(line: str) -> tuple[Optional[str], str]:
    match = _LABEL_RE.match(line)
    return ((match.group(1) or match.group(2)).lower(), match.group(3).strip()) if match else (_guess_label(line), line)


def correct(draft: Dict[str, Any], text: str, today: date) -> tuple[Dict[str, Any], List[str]]:
    """ "500 000", "400$", "sana 21.12", "kategoriya: ijara", "maqsad: ...". Xato boʻlsa eskisi qoladi."""
    updated, errors = {**draft, "notes": []}, []
    lines = [_split(raw.strip()) for raw in (text or "").splitlines() if raw.strip()]
    for label, value in sorted(lines, key=lambda item: item[0] not in ("hisob", "karta")):  # summa hisobga qarab tekshiriladi
        error = _correct_line(updated, label or "", value, today)
        if error:
            errors.append(error)
    if not updated.get("category_fixed"):
        updated["category"] = categorize(updated["kind"], updated["service"] or updated["purpose"])
    if not errors and not changes(draft, updated):
        errors.append("Kartada allaqachon shunday yozilgan. Toʻgʻri boʻlsa, Tasdiqlash tugmasini bosing.")
    return (draft if errors else updated), errors


def changes(old: Dict[str, Any], new: Dict[str, Any]) -> List[str]:
    """Nima oʻzgargani: moliyachi tuzatishi toʻgʻri tushunilganini shu yerda koʻradi."""
    def shown(draft: Dict[str, Any]) -> Dict[str, str]:
        return {
            "Turi": transfer.title(draft["kind"]),
            "Summa": money(draft["amount"], currency_of(draft)) if draft.get("amount") else "",
            "Sana": draft.get("date") or "", "Maqsad": draft.get("purpose") or "",
            "Hisob": " yoki ".join(ACCOUNTS[key][0] for key in draft["accounts"]),
            "Qayerga": ACCOUNTS[draft["to"]][0] if draft.get("to") else "",
            "Kategoriya": draft["category"][0], "Mijoz": draft.get("client") or "",
            "Sotuvchi": draft.get("seller") or "",
        }

    before, after = shown(old), shown(new)
    return [f"{key}: {before[key] or 'boʻsh'} → {after[key] or 'boʻsh'}" for key in after if before[key] != after[key]]
