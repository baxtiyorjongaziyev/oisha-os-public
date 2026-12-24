"""Groq chat-completions soʻrov tanasi (free_ai_router dan ajratilgan)."""

from __future__ import annotations

# Groq oʻchirgan modellar → tavsiya etilgan almashtirish (console.groq.com/docs/deprecations).
RETIRED_MODELS = {
    "llama-3.3-70b-versatile": "openai/gpt-oss-120b",
    "llama-3.1-8b-instant": "openai/gpt-oss-20b",
}


def resolve_model(model: str) -> str:
    """Prod .env da eski model nomi qolgan boʻlsa ham ishlaydigan modelga oʻtkazadi."""
    return RETIRED_MODELS.get((model or "").strip(), model)


def groq_body(model: str, messages: list, max_tokens: int, temperature: float) -> dict:
    body = {"model": model, "messages": messages, "max_tokens": max_tokens, "temperature": temperature}
    if "gpt-oss" in model:
        # Reasoning modeli: fikrlash tokenlari max_tokens ni yeb qoʻymasin, javob boʻsh qolmasin.
        body["reasoning_effort"] = "low"
    return body
