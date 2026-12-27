"""Resolve an income to one project using explicit names and compatible services."""
from __future__ import annotations

import re

NAME = "fldF6FAkD12yb4jOr"
SERVICES = "fldxNZ7j2UX0V1kn3"

_SEPARATOR = re.compile(r"\s+[-–—]\s+")
_SERVICE_LINE = re.compile(r"^[^\w\n]*xizmat(?: turi)?[ \t]*:[ \t]*(.+)$", re.IGNORECASE | re.MULTILINE)
_CHANNELS = {"click", "payme", "paynet", "naqd", "p2p", "karta", "bank"}
_ALIASES = {
    "logo": "logo", "logotip": "logo", "logo dizayn": "logo",
    "patent": "patent", "patentlash": "patent",
    "car wrap": "car wrap", "moshina dizayn": "car wrap", "mashina dizayn": "car wrap",
    "moshina dizayni": "car wrap", "mashina dizayni": "car wrap", "avtomobil dizayni": "car wrap",
    "naming check": "naming check", "ekspert tekshiruv": "naming check",
    "ekspert tekshiruvi": "naming check", "expert tekshiruvi": "naming check",
    "naming": "naming", "nom topish": "naming",
    "visual identity": "visual identity", "brand guidelines": "brand guidelines",
    "packaging design": "packaging design", "label design": "label design",
}


def normalize(text: str) -> str:
    """Keep word boundaries and distinguish Uzbek modified letters from plain ones."""
    text = (text or "").casefold()
    text = re.sub(r"[ʼʻ‘’\x27\x60]", "ʻ", text).replace("gʻ", "ğ").replace("oʻ", "ö")
    return " ".join(re.findall(r"[^\W_]+", text))


def _service(value: str) -> str:
    name = normalize(value)
    return _ALIASES.get(name, name)


def _requested(request: dict) -> set[str]:
    # Some cards put a payment channel in the service slot and label the actual work separately.
    body = request.get("caption") or request.get("text") or ""
    values = [request.get("service") or "", *_SERVICE_LINE.findall(body)]
    return {_service(value) for value in values} - _CHANNELS - {""}


def _title_parts(title: str) -> tuple[str, str]:
    parts = _SEPARATOR.split(title, maxsplit=1)
    if len(parts) == 2:
        suffix = _ALIASES.get(normalize(parts[1]))
        return (normalize(parts[0]), suffix) if suffix else (normalize(title), "")
    # Legacy titles occasionally have no dash. Only strip a complete known service suffix.
    name = normalize(title)
    for suffix, service in _ALIASES.items():
        if name.endswith(" " + suffix):
            return name.removesuffix(" " + suffix), service
    return name, ""


def choose(request: dict, projects: list[dict]) -> str | None:
    """Return a record ID only for a unique match. Never infer from amount or free chat."""
    if request.get("category_fixed") or ("service" in request and request["service"] is None):
        return None  # Corrections can supersede the original caption.
    client = str(request.get("client") or "").strip()
    names = {normalize(client)}
    parts = _SEPARATOR.split(client)
    if (len(parts) == 2 and normalize(parts[0]).endswith((" opa", " aka"))
            and normalize(parts[1]) not in _ALIASES):
        names.add(normalize(parts[1]))
    names = {name for name in names if len(name) >= 3}
    wanted = _requested(request)
    if not names or len(wanted) > 1:
        return None

    matches = []
    for row in projects:
        fields = row.get("fields") or {}
        title = fields.get(NAME) or ""
        stem, suffix = _title_parts(title)
        full = normalize(title)
        if stem not in names and full not in names:
            if any(full.startswith(name + " ") for name in names):
                return None  # Use a partial name only to veto, never to select a project.
            continue
        services = {_service(value) for value in fields.get(SERVICES) or []}
        if services and suffix and suffix not in services:
            return None  # Title and typed field disagree. Ask finance to choose.
        if wanted and not services and not suffix:
            return None  # A namesake with no service could be another valid match.
        if not wanted or wanted.issubset(services or {suffix}):
            matches.append(row.get("id"))
    return matches[0] if len(matches) == 1 else None
