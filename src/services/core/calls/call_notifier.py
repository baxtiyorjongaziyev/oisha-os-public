"""Telegram call intelligence proactive notification module."""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Dict, Optional
from src.private_identity import real_id

logger = logging.getLogger("CallNotifier")


def _format_conversion_recommendations(analysis: Dict[str, Any]) -> str:
    """Format conversion recommendations into concise bullet points."""
    tavsiyalar = (
        analysis.get("konversiya_tavsiyalari")
        or analysis.get("tavsiyalar")
        or []
    )
    if isinstance(tavsiyalar, str):
        tavsiyalar = [tavsiyalar]
    clean = [str(t).strip() for t in tavsiyalar if str(t).strip()]
    if not clean:
        return ""
    lines = ["💡 <b>Konversiya Tavsiyalari:</b>"]
    for t in clean[:2]:
        lines.append(f"  • {t}")
    return "\n".join(lines)


def _format_agreed_time(analysis: Dict[str, Any]) -> str:
    """Format agreed date and time if present in analysis."""
    agreed_dt = analysis.get("kelishilgan_vaqt")
    if agreed_dt and hasattr(agreed_dt, "strftime"):
        return f"⏰ <b>Kelishilgan vaqt:</b> {agreed_dt.strftime('%d.%m.%Y %H:%M')}\n"
    return ""


def _rating(value: Any) -> float:
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        return -1
    return number if 0 <= number <= 100 else -1


def seller_praise(
    manager_name: str, category: str, client_mood: str, analysis: Dict[str, Any], *, reserve: bool = False
) -> str:
    from html import escape

    name = (manager_name or "").strip()
    score = _rating(analysis.get("sifat_bahosi", analysis.get("overall_score")))
    if category != "Mijoz" or score < 90 or not analysis.get("rubrik_amal_qiladi", True):
        return ""
    letters = "".join(ch for ch in name.casefold() if ch.isalpha() and ch not in "ʼʻ")
    if not letters or letters in {
        "aniqlanmadi", "sotuvchi", "sotuvmenejeri", "menejer", "manager",
        "unknown", "na", "nomalum", "userid", "id",
    }:
        return ""
    mood = f"{client_mood} {analysis.get('client_mood') or ''}"
    if is_problem_call({**analysis, "client_mood": mood}):
        return ""
    from src.services.call_analytics.recognition import choose_praise, remember_praise

    text = choose_praise(analysis.get("ragbat"))
    if not text:
        return ""
    if reserve:
        remember_praise(text)
    return f"👏 <b>{escape(name)}</b>, {escape(text[0].lower() + text[1:])}"


def build_call_alert_message(
    *,
    lead_id: int,
    call_id: str,
    category: str,
    summary: str,
    client_mood: str,
    next_steps: str,
    duration_seconds: int,
    manager_name: str,
    caller_phone: str,
    analysis: Dict[str, Any],
    task_id: Optional[str] = None,
    subdomain: str = "jonbranding",
    reserve_praise: bool = False,
) -> str:
    """Construct HTML formatted message for Telegram call intelligence alerts."""
    dur_m = int(duration_seconds or 0) // 60
    dur_s = int(duration_seconds or 0) % 60
    lead_url = f"https://{subdomain}.amocrm.ru/leads/detail/{lead_id}"

    outcome = analysis.get("natija") or analysis.get("outcome") or ""
    score = analysis.get("sifat_bahosi") or analysis.get("overall_score") or ""
    objections = analysis.get("etirozlar") or analysis.get("objections") or []
    if isinstance(objections, list):
        objections = ", ".join(str(o) for o in objections if str(o).strip())

    msg_lines = [
        "🎙 <b>AI Qo'ng'iroq Tahlili (Call Intelligence)</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"👤 <b>Lid:</b> <a href=\"{lead_url}\">AmoCRM Lead #{lead_id}</a>",
        f"📞 <b>Telefon:</b> {caller_phone or 'N/A'}",
        f"🧑‍💼 <b>Menejer:</b> {manager_name or 'Aniqlanmadi'}",
        f"⏱ <b>Davomiyligi:</b> {dur_m}m {dur_s}s",
        f"🎭 <b>Kayfiyat:</b> {client_mood} | <b>Toifa:</b> {category}",
    ]
    if score:
        msg_lines.append(f"⭐️ <b>Sifat Bahosi:</b> {score}/100")
        praise = seller_praise(manager_name, category, client_mood, analysis, reserve=reserve_praise)
        if praise:
            msg_lines.append(praise)
    if outcome:
        msg_lines.append(f"📊 <b>Natija:</b> {outcome}")
    if objections:
        msg_lines.append(f"⚠️ <b>E'tirozlar:</b> {objections}")

    msg_lines.append(f"📝 <b>Xulosa:</b> {summary}")

    agreed_time_str = _format_agreed_time(analysis)
    if agreed_time_str:
        msg_lines.append(agreed_time_str.strip())

    msg_lines.append(f"🎯 <b>Keyingi qadam:</b> {next_steps}")

    rec_str = _format_conversion_recommendations(analysis)
    if rec_str:
        msg_lines.append(rec_str)

    if task_id:
        msg_lines.append(f"✅ <b>AmoCRM Vazifasi:</b> Biriktirildi (Task #{task_id})")

    stt_model = analysis.get("stt_model")
    if stt_model:
        msg_lines.append(f"🔊 <i>Transkripsiya: {stt_model}</i>")

    return "\n".join(msg_lines)


def is_problem_call(analysis: Dict[str, Any]) -> bool:
    """Qo'ng'iroqda muammo yoki hal qilinmagan e'tiroz bor-yo'qligini aniqlash."""
    score = analysis.get("sifat_bahosi") or analysis.get("overall_score")
    score_val = None
    try:
        if score is not None:
            score_val = int(score)
            if score_val < 60:
                return True
    except (ValueError, TypeError):
        pass

    outcome = str(analysis.get("natija") or analysis.get("outcome") or "").lower()
    if any(o in outcome for o in ("yo'qotildi", "rad", "lost", "rad etildi")):
        return True

    mood = str(analysis.get("client_mood") or "").lower()
    if any(m in mood for m in ("salbiy", "negative", "jahl", "xafa", "norizo")):
        return True

    # Agar ball yuqori bo'lsa (>=70) va natija kelishuv bo'lsa, bu muammoli qo'ng'iroq emas
    if score_val is not None and score_val >= 70:
        return False

    objections = analysis.get("etirozlar") or analysis.get("objections")
    if objections and isinstance(objections, list) and len(objections) > 0:
        return True

    return False


def build_urgent_problem_alert(
    *,
    lead_id: int,
    call_id: str,
    summary: str,
    client_mood: str,
    duration_seconds: int,
    manager_name: str,
    caller_phone: str,
    analysis: Dict[str, Any],
    subdomain: str = "jonbranding",
) -> str:
    """Muammoli yoki e'tirozli qo'ng'iroqlar uchun shoshilinch SOS kartasi."""
    dur_m = int(duration_seconds or 0) // 60
    dur_s = int(duration_seconds or 0) % 60
    lead_url = f"https://{subdomain}.amocrm.ru/leads/detail/{lead_id}"

    score = analysis.get("sifat_bahosi") or analysis.get("overall_score") or "Noma'lum"
    objections = analysis.get("etirozlar") or analysis.get("objections") or []
    if isinstance(objections, list):
        objections = ", ".join(str(o) for o in objections if str(o).strip())

    lines = [
        "🚨 <b>DIQQAT: Qo'ng'iroqda muammo / E'tiroz aniqlandi!</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"👤 <b>Lid:</b> <a href=\"{lead_url}\">AmoCRM Lead #{lead_id}</a>",
        f"📞 <b>Telefon:</b> {caller_phone or 'N/A'}",
        f"🧑‍💼 <b>Menejer:</b> {manager_name or 'Aniqlanmadi'} · ⏱ {dur_m}m {dur_s}s",
        f"⭐️ <b>Sifat Bahosi:</b> {score}/100 🔴",
        f"🎭 <b>Kayfiyat:</b> {client_mood or 'Salbiy'}",
    ]
    if objections:
        lines.append(f"⚠️ <b>E'tiroz:</b> <i>{objections}</i>")
    lines.append(f"📝 <b>Muammo xulosasi:</b> {summary}")

    rec_str = _format_conversion_recommendations(analysis)
    if rec_str:
        lines.append(rec_str)
    else:
        lines.append("💡 <b>Tavsiya:</b> 15 daqiqa ichida qayta bog'lanish yoki ROP aralashuvi tavsiya etiladi.")
    if analysis.get("stt_model"):
        lines.append(f"🔊 <i>Transkripsiya: {analysis['stt_model']}</i>")
    return "\n".join(lines)


async def _dispatch_telegram_message(
    text: str,
    target_chat_id: Any,
    topic_id: Any = None,
) -> bool:
    """Telegram xabarini bot_client yoki Bot API orqali yuborish."""
    import os
    import requests
    from src.context import app_ctx

    bot_client = getattr(app_ctx, "bot_runtime", None) or getattr(app_ctx, "bot_client", None)
    kwargs: Dict[str, Any] = {"parse_mode": "HTML", "disable_web_page_preview": True}
    if topic_id:
        try:
            kwargs["message_thread_id"] = int(topic_id)
        except (ValueError, TypeError):
            pass

    if bot_client and hasattr(bot_client, "send_message"):
        try:
            await bot_client.send_message(chat_id=target_chat_id, text=text, **kwargs)
            return True
        except Exception as exc:
            logger.warning("[CALL] bot_client orqali yuborishda xatolik: %s", exc)

    # Fallback to direct Bot API HTTP request
    bot_token = os.getenv("BOT_TOKEN", "").strip()
    if bot_token and target_chat_id:
        payload = {"chat_id": target_chat_id, "text": text, **kwargs}
        try:
            res = await asyncio.to_thread(requests.post, f"https://api.telegram.org/bot{bot_token}/sendMessage", json=payload, timeout=10)
            return res.status_code == 200
        except Exception as exc:
            logger.warning("[CALL] Bot API HTTP fallback xatolik: %s", exc)

    from src.services.core.instagram.leadgen_watchdog import send_admin_alert
    return send_admin_alert(text)


async def send_call_analysis_telegram_alert(
    *,
    lead_id: int,
    call_id: str,
    category: str,
    summary: str,
    client_mood: str,
    next_steps: str,
    duration_seconds: int,
    manager_name: str,
    caller_phone: str,
    analysis: Dict[str, Any],
    task_id: Optional[str] = None,
    subdomain: str = "jonbranding",
    send_urgent_alert: bool = True,
) -> None:
    """Send formatted Call Intelligence alert card to the Sales/CRM topic via @jonairobot."""
    try:
        from src.settings import settings

        from src.services.core.sales_learning import capture
        capture(call_id, category, analysis)

        # Qoʻngʻiroq tahlili faqat "AI qoʻngʻiroq tahlili" topiciga (548) boradi,
        # hech qachon yangi lidlar topiciga tushmaydi.
        target_chat_id = (
            getattr(settings, "CALL_ANALYSIS_GROUP_ID", None) or real_id(-1009000001001)
        )
        topic_id = getattr(settings, "CALL_ANALYSIS_TOPIC_ID", None) or 548

        # Agar qo'ng'iroqda muammo yoki e'tiroz bo'lsa va shoshilinch alert yoqilgan bo'lsa
        if send_urgent_alert and is_problem_call(analysis):
            urgent_text = build_urgent_problem_alert(
                lead_id=lead_id,
                call_id=call_id,
                summary=summary,
                client_mood=client_mood,
                duration_seconds=duration_seconds,
                manager_name=manager_name,
                caller_phone=caller_phone,
                analysis=analysis,
                subdomain=subdomain,
            )
            await _dispatch_telegram_message(urgent_text, target_chat_id, topic_id)
            logger.info("[CALL] Urgent problem alert sent for call %s", call_id)
            return

        msg_text = build_call_alert_message(
            lead_id=lead_id,
            call_id=call_id,
            category=category,
            summary=summary,
            client_mood=client_mood,
            next_steps=next_steps,
            duration_seconds=duration_seconds,
            manager_name=manager_name,
            caller_phone=caller_phone,
            analysis=analysis,
            task_id=task_id,
            subdomain=subdomain,
            reserve_praise=True,
        )

        await _dispatch_telegram_message(msg_text, target_chat_id, topic_id)
        logger.info(
            "[CALL] Telegram alert sent for call %s -> chat %s topic %s",
            call_id,
            target_chat_id,
            topic_id,
        )

    except Exception as exc:
        logger.warning("[CALL] Failed to notify Telegram for call %s: %s", call_id, exc)
