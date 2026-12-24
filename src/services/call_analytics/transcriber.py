from urllib.parse import urlsplit
import os
import re
import io
import time
import asyncio
from typing import Any, Optional, Tuple
import structlog
import requests as _requests
from src.services.call_analytics.helpers import *

logger = structlog.get_logger()

class CallTranscriberMixin:
    @classmethod
    def _gemini_cooldown_remaining(cls) -> int:
        return max(0, int(cls._gemini_blocked_until - time.time()))

    @classmethod
    def _gemini_cooling_down(cls) -> bool:
        return cls._gemini_cooldown_remaining() > 0

    def _pause_gemini_for_quota(self) -> None:
        type(self)._gemini_blocked_until = time.time() + self.gemini_cooldown_seconds

    @staticmethod
    def _is_gemini_quota_error(error: Exception) -> bool:
        from src.services.utils.gemini_fallback import is_quota_error
        return is_quota_error(error)

    def _defer_calls_without_fallback(self) -> bool:
        if not self._gemini_cooling_down() or self.openai_client:
            return False
        return not (self.free_ai_router.available("groq") or self.free_ai_router.available("cloudflare"))

    async def _load_persisted_cooldown(self) -> None:
        if self._cooldown_loaded:
            return
        self._cooldown_loaded = True
        get_state = getattr(self.db, "get_state", None)
        if not callable(get_state):
            return
        try:
            blocked_until = float(
                await _maybe_await(get_state(self._GEMINI_COOLDOWN_KEY, "0")) or 0
            )
            type(self)._gemini_blocked_until = max(
                type(self)._gemini_blocked_until,
                blocked_until,
            )
        except Exception as exc:
            logger.debug("[CALL] Gemini cooldown state load skipped: %s", exc)

    async def _persist_gemini_cooldown(self) -> None:
        set_state = getattr(self.db, "set_state", None)
        if callable(set_state):
            try:
                await _maybe_await(set_state(self._GEMINI_COOLDOWN_KEY, str(type(self)._gemini_blocked_until)))
            except Exception as exc:
                logger.debug("[CALL] Gemini cooldown state write skipped: %s", exc)

    def _get_openai_api_key(self) -> str:
        value = os.getenv("OPENAI_API_KEY", "").strip()
        if not value and (setting := getattr(self._settings, "OPENAI_API_KEY", None)):
            try:
                value = (setting.get_secret_value() or "").strip()
            except Exception:
                value = str(setting or "").strip()
        return "" if value.lower().startswith("sk-place") or "placeholder" in value.lower() else value

    def _login_moizvonki(self):
        email = getattr(self._settings, "MOIZVONKI_EMAIL", None) or os.getenv("MOIZVONKI_EMAIL")
        password = getattr(self._settings, "MOIZVONKI_PASSWORD", None) or os.getenv("MOIZVONKI_PASSWORD")
        if not email or not password:
            logger.warning("[CALL] Moizvonki credentials not configured")
            return None

        domain = (
            getattr(self._settings, "MOIZVONKI_DOMAIN", None)
            or os.getenv("MOIZVONKI_DOMAIN")
            or "jonbrandingagency.moizvonki.ru"
        ).strip().replace("https://", "").replace("http://", "").rstrip("/")

        session = _requests.Session()
        try:
            from requests.adapters import HTTPAdapter
            from urllib3.util import Retry

            adapter = HTTPAdapter(
                max_retries=Retry(
                    total=3, backoff_factor=1, status_forcelist=[500, 502, 503, 504], raise_on_status=False
                )
            )
            session.mount("https://", adapter)
            session.mount("http://", adapter)
        except Exception:
            pass

        login_url = f"https://{domain}/accounts/login/"
        try:
            r = session.get(login_url, timeout=30)
            csrf_token = session.cookies.get("csrftoken")
            csrf_mid = re.search(r'name=["\']csrfmiddlewaretoken["\']\s+value=["\']([^"\']+)["\']', r.text)
            csrf_val = csrf_mid.group(1) if csrf_mid else csrf_token

            pwd_val = password.get_secret_value() if hasattr(password, "get_secret_value") else str(password)
            login_data = {
                "csrfmiddlewaretoken": csrf_val,
                "username": email,
                "password": pwd_val,
                "foreign_pc": "on",
            }
            headers = {"Referer": login_url, "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
            r_post = session.post(login_url, data=login_data, headers=headers, timeout=30)
            if r_post.status_code == 200 and "sessionid" in session.cookies:
                logger.info("[CALL] Moizvonki login successful (domain=%s)", domain)
                return session
            logger.error("[CALL] Moizvonki login failed: status=%s", r_post.status_code)
            return None
        except Exception as exc:
            logger.error("[CALL] Moizvonki login exception: %s", type(exc).__name__)
            return None

    @staticmethod
    def _needs_recording_login(response) -> bool:
        if response.status_code in (401, 403):
            return True
        if response.status_code != 200:
            return False
        if len(response.content) == 60027:
            return True
        final_url = getattr(response, "url", None)
        if not isinstance(final_url, str):
            return False
        target = urlsplit(final_url)
        return (target.hostname or "").endswith(".moizvonki.ru") and target.path.rstrip("/") == "/accounts/login"

    @staticmethod
    def _recording_get(url, headers, session=None):
        for attempt in range(2):
            try:
                if session is not None:
                    return session.get(url, timeout=90, stream=False)
                return _requests.get(url, headers=headers, timeout=90, stream=False)
            except (_requests.exceptions.SSLError, _requests.exceptions.ConnectionError) as exc:
                if attempt:
                    raise
                logger.warning("[CALL] Audio fetch transient error, retrying: %s", type(exc).__name__)
                time.sleep(1)

    def _moizvonki_recording(self, url):
        """A missing recording can become available later. Only renew on authentication signals."""
        if self._moizvonki_session is None:
            self._moizvonki_session = self._login_moizvonki()
        session = self._moizvonki_session
        if session is not None:
            response = self._recording_get(url, {}, session)
            if not self._needs_recording_login(response):
                return response
            logger.info("[CALL] Moizvonki recording requires authentication, refreshing once")
            self._moizvonki_session = self._login_moizvonki()
            if self._moizvonki_session is not None:
                response = self._recording_get(url, {}, self._moizvonki_session)
                if response.status_code not in (401, 403):
                    return response
        # Some links are public even when no authenticated session is available.
        return self._recording_get(url, {})

    async def _fetch_audio_bytes(self, url: str, *, note: dict | None = None) -> Optional[Tuple[bytes, str]]:
        """Download an AmoCRM recording into memory."""
        host = urlsplit(url).hostname or ""
        headers_auth = {}
        get_headers = getattr(self.amocrm, "_get_headers", None)
        if callable(get_headers) and host.endswith((".amocrm.ru", ".amocrm.com")):
            try:
                headers_auth = get_headers() or {}
            except Exception as exc:
                logger.error("[CALL] Exception fetching AmoCRM headers: %s", type(exc).__name__)

        try:
            if host.endswith(".moizvonki.ru"):
                resp = await asyncio.to_thread(self._moizvonki_recording, url)
                if resp.status_code == 404 and note is not None and not resp.history and resp.url == url:
                    from .recording_recovery import recover_recording
                    recovered = await asyncio.to_thread(
                        recover_recording, note, url, self._settings, self.max_audio_mb, self._moizvonki_session,
                    )
                    if recovered:
                        logger.info("[CALL] Recovered missing recording by verified call history")
                        return recovered
                if resp.status_code == 200 and self._needs_recording_login(resp):
                    logger.warning("[CALL] Recording unavailable after login refresh")
                    return None
            else:
                resp = await asyncio.to_thread(self._recording_get, url, headers_auth)
                if headers_auth and resp.status_code != 200:
                    resp = await asyncio.to_thread(self._recording_get, url, {})

            if resp.status_code == 200 and resp.content:
                if len(resp.content) == 60027:
                    logger.warning("[CALL] Audio fetch returned Moizvonki dummy audio (60027 bytes). Rejecting. host=%s", host)
                    return None
                
                content_type = (resp.headers.get("Content-Type") or "").lower()
                prefix = resp.content[:64].lstrip()
                if (
                    not content_type.startswith(("audio/", "video/"))
                    and (prefix.startswith(b"{") or prefix.startswith(b"<"))
                ):
                    logger.warning(
                        "[CALL] Recording URL returned non-audio payload: content_type=%s host=%s",
                        content_type,
                        host,
                    )
                    return None
                mime = _detect_mime(url, resp.headers.get("Content-Type"))
                return resp.content, mime

            logger.warning("[CALL] Audio fetch failed: http=%s host=%s", getattr(resp, 'status_code', 'None'), host)
            return None
        except Exception as exc:
            logger.error("[CALL] Audio fetch exception for %s: %s", host, type(exc).__name__)
            return None

    async def _gemini_generate_content(self, *, contents: Any, config: Any = None) -> Any:
        if not self.genai_client:
            raise RuntimeError("Gemini client is not configured")
        await self._load_persisted_cooldown()
        if self._gemini_cooling_down():
            raise GeminiQuotaCooldownError("Gemini quota cooldown is active")

        try:
            from src.services.utils.gemini_fallback import generate_content_with_fallback

            response, used_model = await generate_content_with_fallback(
                self.genai_client,
                primary_model=self.model_name,
                contents=contents,
                config=config,
                env_name="GEMINI_CALL_FALLBACK_MODELS",
                log_prefix="[CALL]",
                allow_text_fallback=False,
            )
            self._last_gemini_model = used_model
            return response
        except Exception as exc:
            if self._is_gemini_quota_error(exc):
                self._pause_gemini_for_quota()
                await self._persist_gemini_cooldown()
                logger.warning(
                    "[CALL] Gemini quota exhausted; pausing calls for %ss.",
                    self.gemini_cooldown_seconds,
                )
                raise GeminiQuotaCooldownError(
                    "Gemini quota cooldown started"
                ) from exc
            raise

    async def _transcribe_inline(
        self,
        audio_bytes: bytes,
        mime_type: str,
        caller_phone: str = "",
        manager_name: str = "",
    ) -> Optional[str]:
        """Prefer Gemini. Retry provider failures through speech-capable clients."""
        from google.genai import types
        from src.services.call_analytics.stt_vocabulary import (
            STT_PROPER_NOUNS_PROMPT,
            build_caller_stt_context,
        )

        self._last_stt_source = None
        caller_ctx = build_caller_stt_context(caller_phone, manager_name)
        # 1. Try Gemini first — Groq/Whisper is unreliable on Uzbek speech.
        prompt = (
            "Siz professional qo'ng'iroq transkripsiya mutaxassisisiz. "
            "Audio yozuvni diqqat bilan eshiting va har bir gapni AYNAN eshitilganidek, "
            "to'liq O'zbek tilida (lotin alifbosida) yozing.\n\n"
            "QOIDALAR:\n"
            "- Faqat audio faylda HAQIQATDA eshitilgan gaplarni yozing — hech narsa o'ylab topmang.\n"
            f"- Agar tushunarli nutq bo'lmasa, qaytaring: {NO_SPEECH_SENTINEL}\n"
            "- Har bir gapni [mm:ss] vaqt belgisi bilan boshlang.\n"
            "- Gapiruvchini rolига qarab aniqlang va shu tarzda belgilang: \"Menejer:\" "
            "(qo'ng'iroq qilayotgan/xizmat ko'rsatayotgan tomon) va \"Mijoz:\" "
            "(qo'ng'iroqqa javob berayotgan/xizmat so'rayotgan tomon).\n"
            "- HECH QACHON \"A:\" yoki \"B:\" kabi harf bilan belgilamang — faqat "
            "\"Menejer:\" yoki \"Mijoz:\" dan foydalaning.\n"
            "- Rolni aniqlab bo'lmasa ham, taxmin qiling — nutq mazmuni, savol-javob "
            "yo'nalishi va ohangdan kelib chiqib eng ehtimoliy rolni tanlang.\n"
            "- Har bir gapni to'liq dialog shaklida, gapiruvchi nomi bilan alohida qatorda yozing:\n"
            "  [00:05] Menejer: Assalomu alaykum, Jon Branding Agentligidan...\n"
            "  [00:12] Mijoz: Vaalaykum assalom, brending xizmati kerak edi...\n"
            "- Ingliz yoki rus so'zlari eshitilsa ham, ularni asl holicha (o'zgartirmasdan) yozing, "
            "lekin qolgan matnni Oʻzbek tilida saqlang.\n"
            f"{STT_PROPER_NOUNS_PROMPT}"
            f"{caller_ctx}"
        )
        try:
            audio_part = types.Part.from_bytes(data=audio_bytes, mime_type=mime_type)
            response = await self._gemini_generate_content(
                contents=[prompt, audio_part],
                config=types.GenerateContentConfig(temperature=0.1, max_output_tokens=8192),
            )
            text = (getattr(response, "text", None) or "").strip()
            if text and NO_SPEECH_SENTINEL not in text:
                if not _looks_like_stt_hallucination(text):
                    self._last_stt_source = f"gemini/{getattr(self, '_last_gemini_model', None) or self.model_name}"
                    return normalize_name_spellings(text)
                logger.info(
                    "[CALL] Gemini transcript rejected as likely hallucination: %r",
                    text[:80],
                )
        except Exception as exc:
            logger.warning("[CALL] Gemini STT unavailable: %s", type(exc).__name__)
            from .recordings import backup_stt
            return await backup_stt(self, audio_bytes, mime_type)
        return None

    async def _transcribe_openai(
        self, audio_bytes: bytes, mime_type: str
    ) -> Optional[str]:
        """Fallback STT via OpenAI when Gemini audio quota is unavailable."""
        if not bool(getattr(self._settings, "ENABLE_PAID_AI_FALLBACK", False)):
            return None
        if not self.openai_client:
            return None

        extension = {
            "audio/mpeg": "mp3",
            "audio/mp4": "m4a",
            "audio/ogg": "ogg",
            "audio/wav": "wav",
            "audio/flac": "flac",
            "audio/aac": "aac",
            "audio/webm": "webm",
            "audio/amr": "amr",
        }.get(mime_type, "mp3")
        file_obj = io.BytesIO(audio_bytes)
        file_obj.name = f"amocrm-call.{extension}"
        model = getattr(self._settings, "OPENAI_TRANSCRIBE_MODEL", "whisper-1")

        def _create():
            return self.openai_client.audio.transcriptions.create(
                model=model,
                file=file_obj,
                language="uz",
                prompt=(
                    "Telefon qo'ng'irog'i. Suhbatni imkon qadar O'zbek lotinida "
                    "transkripsiya qiling. Ismlar, narxlar va vazifalarni saqlang."
                ),
                response_format="text",
            )

        try:
            response = await asyncio.to_thread(_create)
            text = response if isinstance(response, str) else getattr(response, "text", "")
            text = (text or "").strip()
            if text and _looks_like_stt_hallucination(text):
                logger.info("[CALL] OpenAI Whisper: shubhali/hallucination-o'xshash natija rad etildi: %r", text[:60])
                return None
            if text:
                logger.info("[CALL] OpenAI STT fallback done: %s chars", len(text))
                self._last_stt_source = f"openai/{model}"
                return text
            return None
        except Exception as exc:
            logger.error("[CALL] OpenAI STT fallback failed: %s", exc)
            return None

    def _find_audio_url(self, payload: Any, strict: bool = False) -> Optional[str]:
        from .recordings import recording_url
        return recording_url(payload, strict)
