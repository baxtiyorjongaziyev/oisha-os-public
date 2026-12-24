"""Knowledge layer data model: facts, sensitivity rules and secret redaction."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

ENTITY_TYPES = frozenset(
    {"owner", "client", "lead", "team", "project", "product", "finance", "business"}
)
DOMAINS = frozenset(
    {"hr", "marketing", "finance", "sales", "production", "quality", "it", "legal", "admin", "general"}
)
SENSITIVITY_ORDER = {"public": 0, "internal": 1, "secret": 2}
# Moliya va jamoa haqidagi faktlar doim faqat egaga koʻrinadi.
_FORCED_SECRET_TYPES = frozenset({"finance", "team"})

_SECRET_PATTERNS = [
    re.compile(r"(?i)\b(parol|password|passwd|token|api[_ -]?key|secret|session|login code)\b"),
    re.compile(r"\b(?:\d[ -]?){16}\b"),  # karta raqami
    re.compile(r"\b[A-Za-z0-9_\-]{32,}\b"),  # uzun kalit/token
]


def contains_secret(text: str) -> bool:
    """Matnda parol/token/karta kabi saqlab boʻlmaydigan narsa bormi."""
    return any(p.search(text or "") for p in _SECRET_PATTERNS)


def _norm_key(value: str) -> str:
    key = re.sub(r"[^a-z0-9_]+", "_", (value or "").strip().lower())
    return key.strip("_")[:80]


@dataclass
class Fact:
    entity_type: str
    entity_id: str
    fact_key: str
    fact_value: str
    source: str
    source_ref: str
    entity_name: str = ""
    confidence: float = 0.6
    sensitivity: str = "internal"
    domain: str = "general"
    extra: dict[str, Any] = field(default_factory=dict)


def fact_from_llm(item: dict[str, Any], source: str, source_ref: str) -> Fact | None:
    """LLM qaytargan obyektni tekshirib Fact ga aylantiradi; yaroqsiz boʻlsa None."""
    if not isinstance(item, dict):
        return None
    etype = str(item.get("entity_type", "")).strip().lower()
    eid = str(item.get("entity_id", "")).strip()
    key = _norm_key(str(item.get("fact_key", "")))
    value = str(item.get("fact_value", "")).strip()
    if etype not in ENTITY_TYPES or not eid or not key or len(value) < 2:
        return None
    if contains_secret(value) or contains_secret(key):
        return None
    try:
        conf = float(item.get("confidence", 0.6))
    except (TypeError, ValueError):
        conf = 0.6
    sens = str(item.get("sensitivity", "internal")).strip().lower()
    if sens not in SENSITIVITY_ORDER:
        sens = "internal"
    domain = str(item.get("domain", "general")).strip().lower()
    if domain not in DOMAINS:
        domain = "general"
    if etype in _FORCED_SECRET_TYPES or domain in ("finance", "hr"):
        sens = "secret"
    return Fact(
        entity_type=etype,
        entity_id=eid[:120],
        entity_name=str(item.get("entity_name", "")).strip()[:200],
        fact_key=key,
        fact_value=value[:1000],
        confidence=max(0.0, min(1.0, conf)),
        sensitivity=sens,
        domain=domain,
        source=source,
        source_ref=source_ref[:300],
    )
