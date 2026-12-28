"""Stateless types, provider configs, and response parsers for FreeAIProviderRouter."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Optional

logger = logging.getLogger(__name__)


class AllProvidersUnavailableError(RuntimeError):
    pass


@dataclass(frozen=True)
class ProviderResult:
    text: str
    provider: str
    model: str
    tokens_in: int = 0
    tokens_out: int = 0
    finish_reason: str = ""


def _clean_llm_text(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE).strip()
    idx = text.lower().find("<think>")
    if idx != -1:
        text = text[:idx].strip()
    marker = "<|channel|>final<|message|>"
    if marker in text:
        text = text.split(marker, 1)[1].split("<|return|>", 1)[0].strip()
    if "<|channel|>" in text:
        return ""

    # Token/phrase repetition halqasini tozalash (masalan: "foydalanilsa, oʻzi foydalanilsa...")
    # 1. Ketma-ket 3 yoki undan koʻp marta takrorlangan iboralar (2-8 soʻzli)
    repetition_pattern = re.compile(r"(\b.+?\b)(?:[\s,;.!?-]+\1){3,}", re.IGNORECASE)
    match = repetition_pattern.search(text)
    if match:
        # Birinchi takrorlanish boshlangan joygacha qoldiramiz yoki xavfsiz qisqartiramiz
        cut_pos = match.start() + len(match.group(1))
        logger.warning("[FREE_AI] Token repetition loop detected and trimmed at pos %d", cut_pos)
        text = text[:cut_pos].strip()

    return text


def _text(value: Any) -> str:
    getter = getattr(value, "get_secret_value", None)
    if callable(getter):
        value = getter()
    return str(value or "").strip()


# OpenAI-compatible chat-completion providers.
_OPENAI_COMPATIBLE: dict[str, dict[str, str]] = {
    "gemini": {"url": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions", "key": "GEMINI_API_KEY", "model": "FREE_AI_GEMINI_MODEL"},
    "cerebras": {"url": "https://api.cerebras.ai/v1/chat/completions", "key": "CEREBRAS_API_KEY", "model": "CEREBRAS_MODEL"},
    "sambanova": {"url": "https://api.sambanova.ai/v1/chat/completions", "key": "SAMBANOVA_API_KEY", "model": "SAMBANOVA_MODEL"},
    "together": {"url": "https://api.together.xyz/v1/chat/completions", "key": "TOGETHERAI_API_KEY", "model": "TOGETHERAI_MODEL"},
    "openrouter": {"url": "https://openrouter.ai/api/v1/chat/completions", "key": "OPENROUTER_API_KEY", "model": "OPENROUTER_TEXT_MODEL"},
    "nvidia": {"url": "https://integrate.api.nvidia.com/v1/chat/completions", "key": "NVIDIA_NIM_API_KEY", "model": "NVIDIA_NIM_MODEL"},
    "mistral": {"url": "https://api.mistral.ai/v1/chat/completions", "key": "MISTRAL_API_KEY", "model": "MISTRAL_MODEL"},
    "huggingface": {"url": "https://router.huggingface.co/v1/chat/completions", "key": "HUGGINGFACE_API_KEY", "model": "HUGGINGFACE_MODEL"},
}

# Asosiy zanjir: birinchi oʻrinda Claude obuna tokeni (`claude_max`), keyin Claude API kaliti, Gemini va bepul routerlar.
DEFAULT_TEXT_PROVIDERS: tuple[str, ...] = (
    "claude_max", "anthropic", "gemini", "groq", "cerebras", "sambanova", "together",
    "openrouter", "nvidia", "mistral", "huggingface", "cloudflare", "ollama",
)
INTERNAL_TEXT_PROVIDERS: tuple[str, ...] = DEFAULT_TEXT_PROVIDERS

_GROQ_EXTENSIONS = {
    "audio/mpeg": "mp3", "audio/mp3": "mp3", "audio/mp4": "m4a", "audio/x-m4a": "m4a",
    "audio/ogg": "ogg", "audio/opus": "opus", "audio/wav": "wav", "audio/x-wav": "wav",
    "audio/flac": "flac", "audio/webm": "webm", "video/mp4": "mp4", "video/webm": "webm",
}


def _parse_openai_result(provider: str, model: str, payload: Any) -> ProviderResult:
    data = payload if isinstance(payload, dict) else {}
    choices = data.get("choices")
    if not choices:
        error = data.get("error")
        detail = error.get("message", "") if isinstance(error, dict) else str(error or "")
        raise ValueError(f"{provider}: no choices in response ({detail or 'unexpected format'})")
    choice = choices[0] if isinstance(choices[0], dict) else {}
    finish_reason = str(choice.get("finish_reason") or "")
    msg = choice.get("message") if isinstance(choice, dict) else None
    text = _clean_llm_text((msg or {}).get("content") if isinstance(msg, dict) else None)
    if not text:
        raise ValueError(f"{provider}: empty content (finish_reason={finish_reason or 'unknown'})")
    usage = data.get("usage") or {}
    return ProviderResult(
        text, provider, model,
        int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0), finish_reason,
    )


def _default_reasoning_effort(provider: str, model: str) -> Optional[str]:
    low = str(model or "").lower()
    if provider == "gemini":
        if "gemini-4" in low or "pro" in low:
            return "low"
        return None if "lite" in low else "none"
    if provider == "cerebras" and "gpt-oss" in low:
        return "low"
    return None
