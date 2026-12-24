"""Claude API kaliti (`ANTHROPIC_API_KEY`) orqali zaxira matn generatsiyasi.

Obuna (`claude_max`) ishlamaganda chaqiriladi va Console hisobidagi kreditdan toʻlanadi.
"""

from __future__ import annotations

import os
from typing import Any, Optional

API_URL = "https://api.anthropic.com/v1/messages"
DEFAULT_MODEL = "claude-haiku-5-5"
# Eski ish maydoni kaliti, shaxsiy kalit va boshqa turlar bir xil boshlanadi; bular esa API kalit emas.
_NOT_API_KEYS = ("sk-ant-oat", "sk-ant-admin")


def _key() -> str:
    """Faqat haqiqiy API kalit: namuna matn va obuna tokeni (`sk-ant-oat`) oʻtmaydi."""
    key = os.getenv("ANTHROPIC_API_KEY", "").strip()
    return key if key.startswith("sk-ant-") and not key.startswith(_NOT_API_KEYS) else ""


def is_available() -> bool:
    return bool(_key())


async def generate(
    request: Any, prompt: str, system: Optional[str], max_tokens: int, settings: Any = None,
) -> dict[str, Any]:
    """`request` — routerning `_request` metodi (hisob daftari va xato holati oʻsha yerda)."""
    own = getattr(settings, "ANTHROPIC_TEXT_MODEL", None)
    model = (own if isinstance(own, str) else os.getenv("ANTHROPIC_TEXT_MODEL", "")).strip() or DEFAULT_MODEL
    body: dict[str, Any] = {
        "model": model,
        "max_tokens": int(max_tokens),
        "messages": [{"role": "user", "content": prompt}],
    }
    # Oʻylash `max_tokens` ga kiradi; kichik chegarada javob boʻsh qolmasin.
    # Katta modellarda uni oʻchirib boʻlmaydi (400), shuning uchun kuchi pasaytiriladi.
    if "haiku" in model:
        body["thinking"] = {"type": "disabled"}
    else:
        body["output_config"] = {"effort": "low"}
    if system:
        body["system"] = system
    headers = {"x-api-key": _key(), "anthropic-version": "2023-06-01"}
    data = (await request("POST", API_URL, headers=headers, json=body)).json()
    stop_reason = str(data.get("stop_reason") or "")
    text = "".join(b.get("text", "") for b in data.get("content") or [] if b.get("type") == "text").strip()
    if stop_reason == "refusal" or not text:
        raise ValueError(f"anthropic: no usable text (stop_reason={stop_reason or 'unknown'})")
    usage = data.get("usage") or {}
    return {
        "text": text,
        "model": model,
        "tokens_in": int(usage.get("input_tokens") or 0),
        "tokens_out": int(usage.get("output_tokens") or 0),
        "finish_reason": stop_reason,
    }
