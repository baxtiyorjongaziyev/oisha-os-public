"""Pure checks for a verified income card or a finance officer’s explicit reply."""
from __future__ import annotations

import re
from dataclasses import dataclass

from src.services.core.finance import price_store as store
from src.services.core.finance import project_match as pm

_SERVICES = {pm.normalize(name): name for name in (
    "Naming", "Logo", "Visual identity", "Brand Guidelines", "Packaging design", "Label design",
    "Polygraphic", "Social Media Design", "Presentation Design", "Patent", "Telegram ads", "Car wrap",
    "Catalog design", "Billboard", "LED Animation", "Business card", "Sticker pack", "Naming check",
    "3D", "Marketing",
)}
_GENERIC = re.compile(
    r"(?:mijoz|client|customer|loyiha|project|yangi|boshqa|unknown|test|tbd|yoq|yöq|n a|none|"
    r"nomaʻ?lum|noaniq|aniq emas|belgilanmagan|körsatilmagan|korsatilmagan|prj|"
    r"aka|opa|anonim|anonymous|ismi yoq|ismi yöq|hali aniq emas|mavjud emas)(?: |$)"
)
_CLIENT_LABEL = re.compile(r"mijoz(?: nomi| (?:.+ )?loyiha)?|loyiha(?: nomi)?")
_PAYMENT = {"tölov turi", "tolov turi"}
_SERVICE = {"xizmat", "xizmat turi"}


@dataclass(frozen=True)
class Draft:
    client: str
    service: str
    seller: str

    @property
    def title(self) -> str:
        return f"{self.client} — {self.service}"

    @property
    def key(self) -> str:
        # A second seller on the same project must not produce a second creation key.
        return f"{pm.normalize(self.client)}|{pm.normalize(self.service)}"


def _brand(value: str) -> str:
    if not isinstance(value, str) or len(value) > 120 or not value.isprintable():
        return ""
    value = " ".join(value.split())
    parts = pm._SEPARATOR.split(value)
    if len(parts) == 2 and pm.normalize(parts[0]).endswith((" aka", " opa")):
        value = parts[1]
    elif len(parts) > 1:
        return ""
    name = pm.normalize(value)
    if len(name) < 3 or _GENERIC.match(name) or name.endswith((" aka", " opa")):
        return ""
    if pm._service(name) in _SERVICES or name in pm._CHANNELS:
        return ""
    if not re.fullmatch(r"[\w ʻʼ‘’\x27\x60&-]+", value) or not any(c.isalpha() for c in name):
        return ""
    if re.search(r"\d{6,}|(?:^| )(?:www|http|https|t me) ", name):
        return ""
    return value


def make(client: str, service: str, seller: str) -> Draft | None:
    """Canonicalize two separate fields, never infer a service from the amount."""
    name = _brand(client)
    if not name or not store._valid_id(seller) or not isinstance(service, str):
        return None
    if not re.fullmatch(r"[\w ]+", service):
        return None
    choice = _SERVICES.get(pm._service(service))
    return Draft(name, choice, seller) if choice else None


def from_card(text: str, seller: str) -> Draft | None:
    """Caller verifies source, author, payment, seller and absence of later corrections."""
    if not isinstance(text, str) or not text.strip() or len(text) > 4096:
        return None
    header, *lines = text.strip().splitlines()
    if not (re.match(r"^#kirim\b", header, re.IGNORECASE)
            or pm.normalize(header) in {"tölov tasdiqlash", "tolov tasdiqlash"}):
        return None
    if re.search(r"#(?:chiqim|transfer)\b|\b(?:emas\b|bekor|xato|tuzat|adash)", text, re.IGNORECASE):
        return None
    clients, services = [], set()
    for line in lines:
        raw, sep, value = line.partition(":")
        label, value = pm.normalize(raw), value.strip()
        if not sep and (pm._service(label) in _SERVICES or re.match(r"^\s*[+/&,]", line)):
            return None  # A second service may have wrapped onto a separate line.
        if _CLIENT_LABEL.fullmatch(label):
            clients.append(value)
        elif label in _SERVICE | _PAYMENT:
            if label in _PAYMENT and pm.normalize(value) in pm._CHANNELS:
                continue
            if not sep or not re.fullmatch(r"[\w ]+", value):
                return None
            services.add(pm._service(value))
    if len(clients) != 1 or len(services) != 1:
        return None
    return make(clients[0], services.pop(), seller)


def _related(client: str, title: str) -> bool:
    """A partial name or spelling variant may veto creation, never select a record."""
    left, right = client.replace(" ", ""), title.replace(" ", "")
    if left == right or f" {client} " in f" {title} " or (len(right) >= 3 and f" {title} " in f" {client} "):
        return True
    if min(len(left), len(right)) < 4 or abs(len(left) - len(right)) > 1:
        return False
    if len(left) == len(right):
        return sum(a != b for a, b in zip(left, right)) <= 1
    short, long = sorted((left, right), key=len)
    pos = next((i for i, char in enumerate(short) if char != long[i]), len(short))
    return short[pos:] == long[pos + 1:]


def _classify(draft: Draft, fields: dict) -> str:
    title = fields.get(store.NAME)
    if not isinstance(title, str) or not pm.normalize(title):
        return "ask"
    client, full = pm.normalize(draft.client), pm.normalize(title)
    parts = pm._SEPARATOR.split(title.strip())
    stem, suffix = pm._title_parts(title)
    if len(parts) == 2:
        stem, suffix = pm.normalize(parts[0]), pm._service(parts[1])
    exact = client in (full, stem)
    if not exact and not _related(client, stem) and f" {client} " not in f" {full} ":
        return "other"
    choices = fields.get(store.SERVICES)
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], str):
        return "ask"
    service = _SERVICES.get(pm._service(choices[0]))
    if not service or (suffix and _SERVICES.get(suffix) != service):
        return "ask"
    if service != draft.service:
        return "other"
    if not exact:
        return "ask"
    stage = pm.normalize(str(fields.get(store.STAGE) or "")).replace("ö", "o").replace(" ", "")
    if any(word in stage for word in (*store._CLOSED, "closed", "archiv", "yopil")):
        return "ask"
    return "match" if fields.get(store.SELLER) == [draft.seller] else "ask"


def decide(draft: Draft, rows: list[dict]) -> str:
    """Require a complete catalogue. A possible duplicate blocks even a separate exact hit."""
    if make(draft.client, draft.service, draft.seller) != draft or not isinstance(rows, list):
        return "ask"
    match = None
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("fields"), dict):
            return "ask"
        status = _classify(draft, row["fields"])
        if status == "other":
            continue
        if status == "ask" or match or not store._valid_id(row.get("id")):
            return "ask"
        match = row["id"]
    return match or "create"
