"""Free-first text and speech provider routing for Oisha."""

from __future__ import annotations
from src.context import app_ctx
from src.services.utils.ai_control import controlled

import base64
import logging
import re
import time
from dataclasses import dataclass
from typing import Any, Iterable, Optional

import httpx

from src.services.utils import anthropic_api, claude_max
from src.services.utils.subscription_policy import SubscriptionUnavailable, strict_mode
from src.settings import settings
from src.services.utils.groq_body import groq_body, resolve_model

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


class FreeAIProviderRouter:
    _OPENAI_COMPATIBLE = _OPENAI_COMPATIBLE

    def __init__(self, settings_obj: Any = settings, http_client: Any = None):
        self.settings = settings_obj
        self.http_client = http_client
        self.blocked_until: dict[str, float] = {}
        self.timeout = float(
            getattr(settings_obj, "FREE_AI_PROVIDER_TIMEOUT_SECONDS", 45) or 45
        )

    def available(self, provider: str) -> bool:
        if self.blocked_until.get(provider, 0) > time.time():
            return False
        if provider == "claude_max":
            return claude_max.is_available(self.settings)
        if provider == "anthropic":
            return anthropic_api.is_available()
        if provider == "groq":
            return bool(_text(getattr(self.settings, "GROQ_API_KEY", None)))
        if provider == "cloudflare":
            return bool(
                _text(getattr(self.settings, "CLOUDFLARE_AI_API_TOKEN", None))
                and _text(getattr(self.settings, "CLOUDFLARE_ACCOUNT_ID", None))
            )
        if provider == "ollama":
            return bool(_text(getattr(self.settings, "OLLAMA_BASE_URL", None)))
        spec = self._OPENAI_COMPATIBLE.get(provider)
        if spec:
            return bool(_text(getattr(self.settings, spec["key"], None)))
        return False

    def _pause(self, provider: str, exc: Exception) -> None:
        if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429:
            from src.services.utils.ai_control import HOSTS
            import os
            if os.getenv("OISHA_AI_LEDGER") and exc.request.url.host in HOSTS:
                return
        value = str(exc).lower()
        self.blocked_until[provider] = time.time() + (
            900 if any(x in value for x in ("429", "quota", "rate")) else 60
        )

    async def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        async def send(endpoint, **options):
            if self.http_client is not None:
                return await self.http_client.request(method, endpoint, **options)
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                return await client.request(method, endpoint, **options)

        response = await controlled(send, url, task="audio" if "audio" in url or "whisper" in url else "text", **kwargs)
        response.raise_for_status()
        return response

    async def generate_text(
        self,
        prompt: str,
        *,
        system: Optional[str] = None,
        max_tokens: int = 2048,
        temperature: float = 0.3,
        providers: Iterable[str] = DEFAULT_TEXT_PROVIDERS,
        reasoning_effort: Optional[str] = None,
        timeout_seconds: Optional[float] = None,
        allow_astra: bool = True,
    ) -> ProviderResult:
        from src.services.utils import astra_background as astra

        if allow_astra:
            answer = await astra.generate(prompt, {"system_instruction": system}, timeout_seconds)
            if answer and (answer.text or "").strip():
                return ProviderResult(answer.text, getattr(answer, "_provider", "openai-codex"),
                                      getattr(answer, "_model", astra.MODEL))
            if strict_mode():
                raise SubscriptionUnavailable("empty_response")
        errors: list[str] = []
        for provider in providers:
            if not self.available(provider):
                continue
            try:
                if provider == "claude_max":
                    data = await claude_max.generate(
                        self.settings, prompt, system, max_tokens, timeout_seconds=timeout_seconds
                    )
                    return ProviderResult(provider=provider, **data)
                if provider == "anthropic":
                    data = await anthropic_api.generate(self._request, prompt, system, max_tokens, self.settings)
                    return ProviderResult(provider=provider, **data)
                if provider == "groq":
                    return await self._groq_text(prompt, system, max_tokens, temperature)
                if provider == "cloudflare":
                    return await self._cloudflare_text(prompt, system)
                if provider == "ollama":
                    return await self._ollama_text(prompt, system, temperature)
                if provider in self._OPENAI_COMPATIBLE:
                    return await self._openai_compatible_text(
                        provider, prompt, system, max_tokens, temperature, reasoning_effort
                    )
            except Exception as exc:
                self._pause(provider, exc)
                detail = type(exc).__name__
                if isinstance(exc, httpx.HTTPStatusError):
                    detail = f"{exc.response.status_code} {detail}"
                errors.append(f"{provider}:{detail}")
                logger.warning("[FREE_AI] provider=%s failed: %s", provider, detail)
        raise AllProvidersUnavailableError(", ".join(errors) or "no provider configured")

    async def transcribe_audio(
        self, audio_bytes: bytes, mime_type: str, *, cloudflare_model: Optional[str] = None,
        providers: Iterable[str] = ("groq", "cloudflare"),
    ) -> Optional[ProviderResult]:
        for provider in providers:
            if not self.available(provider):
                continue
            try:
                if provider == "groq":
                    return await self._groq_whisper(audio_bytes, mime_type)
                return await self._cloudflare_whisper(audio_bytes, model=cloudflare_model)
            except Exception as exc:
                self._pause(provider, exc)
                detail = str(exc)
                if isinstance(exc, httpx.HTTPStatusError):
                    detail = f"{exc.response.status_code} {exc.response.text[:200]}"
                logger.warning(
                    "[FREE_AI_STT] provider=%s failed: %s: %s",
                    provider,
                    type(exc).__name__,
                    detail,
                )
        return None

    async def _groq_text(
        self, prompt: str, system: Optional[str], max_tokens: int, temperature: float
    ) -> ProviderResult:
        model = resolve_model(self.settings.GROQ_TEXT_MODEL)
        messages = ([{"role": "system", "content": system}] if system else [])
        messages.append({"role": "user", "content": prompt})
        response = await self._request(
            "POST",
            "https://api.groq.com/openai/v1/chat/completions",
            headers={"Authorization": f"Bearer {_text(self.settings.GROQ_API_KEY)}"},
            json=groq_body(model, messages, max_tokens, temperature),
        )
        return _parse_openai_result("groq", model, response.json())

    async def _openai_compatible_text(
        self,
        provider: str,
        prompt: str,
        system: Optional[str],
        max_tokens: int,
        temperature: float,
        reasoning_effort: Optional[str] = None,
    ) -> ProviderResult:
        """Shared OpenAI-format chat call for hosted free providers."""
        spec = self._OPENAI_COMPATIBLE[provider]
        model = getattr(self.settings, spec["model"])
        messages = [{"role": "system", "content": system}] if system else []
        messages.append({"role": "user", "content": prompt})
        body: dict[str, Any] = {
            "model": model, "messages": messages, "max_tokens": max_tokens, "temperature": temperature,
        }
        auto_reasoning = False
        if reasoning_effort is not None:
            body["reasoning_effort"] = reasoning_effort
        else:
            effort = _default_reasoning_effort(provider, model)
            if effort is not None:
                body["reasoning_effort"] = effort
                auto_reasoning = True
        headers = {"Authorization": f"Bearer {_text(getattr(self.settings, spec['key']))}"}
        try:
            response = await self._request("POST", spec["url"], headers=headers, json=body)
        except httpx.HTTPStatusError as exc:
            if auto_reasoning and exc.response.status_code == 400:
                body.pop("reasoning_effort", None)
                response = await self._request("POST", spec["url"], headers=headers, json=body)
            else:
                raise
        return _parse_openai_result(provider, model, response.json())

    _GROQ_EXTENSIONS = {
        "audio/mpeg": "mp3", "audio/mp3": "mp3", "audio/mp4": "m4a", "audio/x-m4a": "m4a",
        "audio/ogg": "ogg", "audio/opus": "opus", "audio/wav": "wav", "audio/x-wav": "wav",
        "audio/flac": "flac", "audio/webm": "webm", "video/mp4": "mp4", "video/webm": "webm",
    }

    async def _groq_whisper(self, audio_bytes: bytes, mime_type: str) -> ProviderResult:
        model = self.settings.GROQ_WHISPER_MODEL
        extension = self._GROQ_EXTENSIONS.get(mime_type, "ogg")
        response = await self._request(
            "POST",
            "https://api.groq.com/openai/v1/audio/transcriptions",
            headers={"Authorization": f"Bearer {_text(self.settings.GROQ_API_KEY)}"},
            files={"file": (f"amocrm-call.{extension}", audio_bytes, mime_type)},
            # language pinned: without it Whisper free-guesses the language on
            # short/noisy AmoCRM call clips and drifts into Kazakh/Russian or
            # emits classic training-data hallucinations ("Thank you for
            # watching", "Subtitles by ...") instead of failing loudly.
            data={"model": model, "response_format": "json", "language": "uz"},
        )
        return ProviderResult(str(response.json().get("text") or "").strip(), "groq", model)

    def _cf_url(self, model: str) -> str:
        return (
            "https://api.cloudflare.com/client/v4/accounts/"
            f"{_text(self.settings.CLOUDFLARE_ACCOUNT_ID)}/ai/run/{model}"
        )

    def _cf_headers(self, content_type: str = "application/json") -> dict[str, str]:
        return {
            "Authorization": f"Bearer {_text(self.settings.CLOUDFLARE_AI_API_TOKEN)}",
            "Content-Type": content_type,
        }

    async def _cloudflare_text(self, prompt: str, system: Optional[str]) -> ProviderResult:
        model = self.settings.CLOUDFLARE_TEXT_MODEL
        response = await self._request(
            "POST",
            self._cf_url(model),
            headers=self._cf_headers(),
            json={"prompt": f"{system}\n\n{prompt}" if system else prompt},
        )
        result = response.json().get("result") or {}
        text = _clean_llm_text(result.get("response"))
        if not text:
            raise ValueError("cloudflare: empty content")
        return ProviderResult(text, "cloudflare", model)

    async def _cloudflare_whisper(self, audio_bytes: bytes, *, model: Optional[str] = None) -> ProviderResult:
        model = model or self.settings.CLOUDFLARE_WHISPER_MODEL
        if "large-v3" in model:
            # whisper-large-v3-turbo accepts a language hint — pin Uzbek so it
            # does not free-guess (and "translate" into English) like the
            # legacy @cf/openai/whisper model, which has no language param.
            response = await self._request(
                "POST",
                self._cf_url(model),
                headers=self._cf_headers("application/json"),
                json={"audio": base64.b64encode(audio_bytes).decode("ascii"), "language": "uz"},
            )
        else:
            response = await self._request(
                "POST",
                self._cf_url(model),
                headers=self._cf_headers("application/octet-stream"),
                content=audio_bytes,
            )
        result = response.json().get("result") or {}
        return ProviderResult(str(result.get("text") or "").strip(), "cloudflare", model)

    async def _ollama_text(self, prompt: str, system: Optional[str], temperature: float) -> ProviderResult:
        model = self.settings.OLLAMA_TEXT_MODEL
        response = await self._request(
            "POST",
            f"{_text(self.settings.OLLAMA_BASE_URL).rstrip('/')}/generate",
            json={
                "model": model,
                "prompt": f"{system}\n\n{prompt}" if system else prompt,
                "stream": False,
                "options": {"temperature": temperature},
            },
        )
        text = _clean_llm_text(response.json().get("response"))
        if not text:
            raise ValueError("ollama: empty content")
        return ProviderResult(text, "ollama", model)


app_ctx.router: Optional[FreeAIProviderRouter] = None

def get_free_ai_router() -> FreeAIProviderRouter:
    if app_ctx.router is None:
        app_ctx.router = FreeAIProviderRouter()
    return app_ctx.router


def reset_free_ai_router() -> None:
    app_ctx.router = None
