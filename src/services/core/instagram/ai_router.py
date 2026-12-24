"""Mijozga koʻrinadigan Instagram javoblari uchun model tanlovi.

2026-12-04 dry-run: umumiy roʻyxat oxiridagi Llama 8B «Menga nom kerak» degan
izohga «Ha, boʻladi» deb yozdi, whisper turbo esa nutqni inglizchaga burib
takrorladi. Shu sabab bu yerda faqat sinalgan modellar. Umumiy Oisha
sozlamalari oʻzgarmaydi.
"""
from __future__ import annotations

from functools import lru_cache
from typing import Any

from src.services.utils.free_ai_router import FreeAIProviderRouter
from src.settings import settings

TEXT_PROVIDERS = ("groq", "gemini")

# Instagram mijozining matni (Direct, izoh) faqat shu xizmatlarga boradi.
# Roʻyxat Metaʼga berilgan maʼlumot bayonotiga mos: kengaytirsangiz, bayonotni ham yangilang.
PLATFORM_DATA_PROVIDERS = ("anthropic", "gemini", "groq")

# Codex toʻxtaganda mijozga shu yozadi: Max obunasidagi oylik API krediti (egasi qarori, 2026-12-23).
# Kredit tugasa soʻrov rad etiladi, qoʻshimcha pul yechilmaydi (avtomatik toʻldirish oʻchiq).
BACKUP_PROVIDERS = ("anthropic",)


def channel_limits(channel: str) -> dict[str, Any]:
    """`generate_text` uchun qoʻshimcha: Meta kanallarida faqat ruxsat etilgan xizmatlar."""
    return {"providers": PLATFORM_DATA_PROVIDERS} if channel in ("instagram", "facebook", "messenger") else {}


class _InstagramSettings:
    GROQ_TEXT_MODEL = "openai/gpt-oss-120b"
    GROQ_WHISPER_MODEL = "whisper-large-v3"
    ANTHROPIC_TEXT_MODEL = "claude-opus-5-6"  # mijoz oʻqiydigan matn: arzon model emas

    def __getattr__(self, name: str) -> Any:
        return getattr(settings, name)


@lru_cache(maxsize=1)
def get_instagram_router() -> FreeAIProviderRouter:
    return FreeAIProviderRouter(_InstagramSettings())
