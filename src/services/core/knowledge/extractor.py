"""LLM fact extraction: document text -> validated Fact list."""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Awaitable, Callable

from src.private_identity import real_text
from src.services.core.knowledge.models import Fact, contains_secret, fact_from_llm

logger = logging.getLogger(__name__)

LLMCall = Callable[[str, str], Awaitable[str]]

SYSTEM = "Faqat valid JSON array qaytaring. Taxmin qoʻshmang."
PROMPT = real_text("""Jon Branding agentligi uchun quyidagi manbadan aniq, amaliy faktlarni chiqar.

MANBA: {source} ({source_ref})
MATN:
{text}

Har fakt JSON obyekt:
- "entity_type": owner|client|lead|team|project|product|finance|business
- "entity_id": barqaror identifikator (masalan "amocrm_lead:123", "team:tetamura")
- "entity_name": oʻqiladigan nom
- "fact_key": snake_case kalit (masalan "budget", "need", "preferred_channel")
- "fact_value": 1-2 jumla, faqat matnda aniq aytilgan narsa
- "domain": hr|marketing|finance|sales|production|quality|it|legal|admin|general
- "confidence": 0.0-1.0
- "sensitivity": public|internal|secret (pul, shaxsiy maʼlumot = secret)

Parol, token, karta raqami yozilmaydi. Fakt boʻlmasa: []""")


def parse_facts(raw: str, source: str, source_ref: str) -> list[Fact]:
    text = (raw or "").strip()
    match = re.search(r"\[.*\]", text, re.DOTALL)
    if not match:
        return []
    try:
        items = json.loads(match.group(0))
    except json.JSONDecodeError:
        return []
    if not isinstance(items, list):
        return []
    facts = [fact_from_llm(it, source, source_ref) for it in items]
    return [f for f in facts if f is not None]


async def _default_llm(prompt: str, system: str) -> str:
    from src.services.utils.free_ai_router import get_free_ai_router

    result = await get_free_ai_router().generate_text(prompt, system=system, max_tokens=1500)
    return getattr(result, "text", "") or ""


async def extract_facts(
    text: str, source: str, source_ref: str, llm: LLMCall | None = None
) -> list[Fact]:
    """Matndan fakt chiqaradi. Maxfiy narsa bor qatorlar LLM ga yuborilmaydi."""
    clean = "\n".join(line for line in (text or "").splitlines() if not contains_secret(line))
    if len(clean.strip()) < 20:
        return []
    prompt = PROMPT.format(source=source, source_ref=source_ref, text=clean[:6000])
    try:
        raw = await (llm or _default_llm)(prompt, SYSTEM)
    except Exception as exc:  # noqa: BLE001 — LLM xatosi ingestni toʻxtatmasin
        logger.warning("[KNOWLEDGE] extract failed for %s: %s", source_ref, exc)
        return []
    return parse_facts(raw, source, source_ref)

