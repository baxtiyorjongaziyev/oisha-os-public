"""
Core generate_content_with_fallback orchestrator.
"""
from __future__ import annotations

import logging
from typing import Any, Optional, Tuple

from src.services.utils.gemini_failover.models import (
    GeminiModelCooldownError,
    _maybe_await,
    _model_quota_cooling_down,
    _pause_model_for_quota,
    is_model_not_found_error,
    is_quota_error,
    is_transient_error,
    model_candidates,
)
import src.services.utils.gemini_fallback as _facade
from src.services.utils.subscription_policy import SubscriptionUnavailable, strict_mode

logger = logging.getLogger(__name__)


async def generate_content_with_fallback(
    client: Any,
    *,
    primary_model: str,
    contents: Any,
    config: Any = None,
    env_name: Optional[str] = None,
    log_prefix: str = "[GEMINI]",
    allow_text_fallback: bool = True,
) -> Tuple[Any, str]:
    from src.services.utils import astra_background as astra

    answer = await astra.generate(contents, config)
    if answer and (answer.text or "").strip():
        return answer, getattr(answer, "_model", astra.MODEL)
    # Astra returns None for unsupported media, which still needs extraction.
    if strict_mode() and (answer is not None or isinstance(contents, str)):
        raise SubscriptionUnavailable("empty_response")
    aio_models = getattr(getattr(client, "aio", None), "models", None)
    models = aio_models or getattr(client, "models", None)
    if not models:
        raise RuntimeError("Gemini models API is not available")

    last_error: Optional[Exception] = None
    candidates = model_candidates(primary_model, env_name=env_name)
    import os
    from src.services.utils.ai_control import ready, record

    ledger = os.getenv("OISHA_AI_LEDGER")
    attempted_models = 0
    audio = isinstance(contents, (list, tuple)) and any(
        getattr(part, "inline_data", None) is not None for part in contents
    )
    for model in candidates:
        if audio and model == "gemini-flash-latest":
            continue
        if ledger and not ready(ledger, "gemini", model):
            continue
        if _model_quota_cooling_down(model):
            logger.info("%s model=%s quota cooldown active; skipping", log_prefix, model)
            continue

        attempted_models += 1
        kwargs = {"model": model, "contents": contents}
        if config is not None:
            kwargs["config"] = config
        try:
            response = await _maybe_await(models.generate_content(**kwargs))
            if ledger:
                record(ledger, "oisha", "audio" if audio else "text", "gemini", model, response, 200)
            if model != primary_model:
                logger.warning("%s recovered with fallback model=%s", log_prefix, model)
            return response, model
        except Exception as exc:
            last_error = exc
            if is_quota_error(exc):
                if ledger:
                    record(ledger, "oisha", "audio" if audio else "text", "gemini", model, None, 429)
                _pause_model_for_quota(model, exc)
            if not (is_transient_error(exc) or is_model_not_found_error(exc)):
                raise
            logger.warning(
                "%s model=%s unavailable (%s); trying fallback",
                log_prefix,
                model,
                type(exc).__name__,
            )

    logger.warning(
        "%s Barcha Gemini modellar cooldown — non-Gemini fallback boshlanmoqda...",
        log_prefix,
    )
    fallback_fn = getattr(_facade, "_non_gemini_fallback", None)
    fallback_result = None
    if not audio and allow_text_fallback and callable(fallback_fn):
        fallback_result = await fallback_fn(contents, config, log_prefix)
    if fallback_result is not None:
        return fallback_result

    if not attempted_models:
        raise GeminiModelCooldownError(
            "All configured Gemini models are cooling down and no fallback provider available"
        )
    raise last_error or RuntimeError("Gemini generation failed and no fallback available")
