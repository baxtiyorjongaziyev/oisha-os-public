"""Nom soʻrovi matnini oʻqish: nom(lar) va faoliyat.

Sotuvchilar har xil yozadi: `#tekshiruv Nom`, “Brend nom: …”, nom alohida qatorda, bir nechta
nom ustma-ust. “Faoliyat: …” qatori hech qachon nom deb olinmaydi.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable, List, Optional
from src.private_identity import real_text

TAG_RE = re.compile(r"#tekshiruv\b[ \t:—-]*", re.IGNORECASE)
MENTION_RE = re.compile(r"@\w+")
_NAME_LABEL_RE = re.compile(
    r"^\W*(?:(?:brend|brand|бренд)(?:\s+(?:nom|name|ном)\w*)?|nom|nomi|nomlar|nomlari|название|номи|ном)"
    r"\s*[:\-—]\s*(?P<v>.*)$",
    re.IGNORECASE,
)
_ACTIVITY_RE = re.compile(
    r"^\W*(?:(?:faoliyat|фаолият)\w*(?:\s+turi)?\s*[:\-—]?|xizmat(?:lar)?i?\s*[:\-—])\s*(?P<v>.*)$", re.IGNORECASE,
)
_SKIP_LINE_RE = re.compile(
    real_text(r"^\W*(assal|ассал|salom|салом|ekspert\s*:|expert\s*:|ekspert$|эксперт|kappan\s+aka|каппан\s+ака)"), re.IGNORECASE,
)
# Oishaning savoliga yoki suhbatga javob: nom emas
_ACK_RE = re.compile(
    r"^(?:[hx]o.?p(?:\s+bo.?ladi)?|хоп|ok|okay|ha|ҳа|ха|aha|axa|аха|yo.?q|mayli|rahmat|рахмат|раҳмат|"
    r"bo.?l(?:di|adi)|hozir|xozir|tushunarli|logo|лого)\W*$",
    re.IGNORECASE,
)
MAX_NAME = 80
MAX_ACTIVITY = 60


@dataclass
class RequestText:
    names: List[str] = field(default_factory=list)  # aniq yozilgan nomlar
    guess: Optional[str] = None  # nomga oʻxshagan birinchi qator, aniq emas
    activity: Optional[str] = None


def clean(value: str, limit: int = MAX_NAME) -> str:
    return MENTION_RE.sub("", value or "").strip(" \t.,:;-—\"«»“”")[:limit].strip()


def is_ack(text: str) -> bool:
    return bool(_ACK_RE.match(MENTION_RE.sub("", text or "").strip()))


def _add(names: List[str], value: str) -> None:
    value = clean(value)
    # “Nom” — yoʻriqnomadagi namuna, nom emas
    if value and value.casefold() != "nom" and value.casefold() not in {n.casefold() for n in names}:
        names.append(value)


def read_request(text: str) -> RequestText:
    """Matndan nom(lar), taxminiy nom va faoliyatni ajratadi."""
    result, labelled, free, tagged_free = RequestText(), [], [], []
    tagged, mode = bool(TAG_RE.search(text or "")), None
    for raw in (text or "").splitlines():
        match = TAG_RE.search(raw)
        line = MENTION_RE.sub("", raw[match.end():] if match else raw).strip()
        if not line:
            mode = mode if mode == "names" and not labelled else None
            continue
        label, activity = _NAME_LABEL_RE.match(line), _ACTIVITY_RE.match(line)
        if label:
            _add(labelled, label.group("v"))
            mode = None if clean(label.group("v")) else "names"
        elif activity:
            result.activity = result.activity or clean(activity.group("v"), MAX_ACTIVITY) or None
            mode = "activity"
        elif _SKIP_LINE_RE.match(line) or is_ack(line):
            continue
        elif mode == "names":
            _add(labelled, line)
        elif mode == "activity":  # “Faoliyat:” ning davomi
            result.activity = result.activity or clean(line, MAX_ACTIVITY) or None
        else:
            _add(tagged_free if match or not result.activity else free, line)
    # Hashtag yoki “Faoliyat:” bilan yozilgan xabarda undan oldingi birinchi qator aniq nom
    if labelled:
        result.names = labelled
    elif tagged_free and (tagged or result.activity):
        result.names = tagged_free[:1]
    result.guess = next(iter(result.names or tagged_free or free), None)
    return result


def merge_texts(texts: Iterable[str]) -> RequestText:
    """Boʻlingan soʻrov: aniq nom birinchi topilgan qismdan, faoliyat ham."""
    parts = [read_request(t) for t in texts]
    return RequestText(
        names=next((p.names for p in parts if p.names), []),
        guess=next((p.guess for p in parts if p.guess), None),
        activity=next((p.activity for p in parts if p.activity), None),
    )
