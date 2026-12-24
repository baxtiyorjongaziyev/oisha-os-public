"""Har sotuvchining oʻz vazifalari: shaxsiy Telegram (bot orqali) va emailiga, kuniga bir marta.

Email faqat ``TASK_MAIL_USER`` va ``TASK_MAIL_PASSWORD`` sozlangan boʻlsa ketadi.
Xabar faqat bot nomidan yuboriladi, egasining shaxsiy akkaunti ishlatilmaydi.
"""
from __future__ import annotations

import asyncio
import logging
import os
import smtplib
import ssl
from datetime import datetime
from email.message import EmailMessage
from typing import Any, Dict

from src.services.core.crm.task_notifier import digest, reply_followup
from src.services.core.crm.team_roster import get_active_staff

logger = logging.getLogger("AmoCRMTaskNotifier")

SMTP_TIMEOUT = 20


def mail_configured() -> bool:
    return bool(os.getenv("TASK_MAIL_USER") and os.getenv("TASK_MAIL_PASSWORD"))


def send_email(to: str, subject: str, telegram_html: str) -> None:
    """Telegram HTML matnini email qilib yuboradi (bloklovchi, thread ichida chaqiriladi)."""
    user = os.environ["TASK_MAIL_USER"]
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = user, to, subject
    msg.set_content("Vazifalar roʻyxati HTML koʻrinishda.")
    msg.add_alternative(f"<html><body>{telegram_html.replace(chr(10), '<br>')}</body></html>", subtype="html")
    host = os.getenv("TASK_MAIL_HOST") or "smtp.zoho.com"
    context = ssl.create_default_context()  # sertifikat va host nomi tekshiriladi
    with smtplib.SMTP_SSL(host, 465, timeout=SMTP_TIMEOUT, context=context) as smtp:
        smtp.login(user, os.environ["TASK_MAIL_PASSWORD"])
        smtp.send_message(msg)


async def send_personal_tasks(
    bot_runtime: Any, db: Any, overdue: list, today: list, now_local: datetime, subdomain: str
) -> Dict[str, int]:
    """Bitta sotuvchi yoki kanaldagi xato qolganlarini toʻxtatmaydi."""
    stats = {"personal_dm_sent": 0, "personal_email_sent": 0}
    per_seller = digest.build_seller_digest_items(overdue, today, now_local, subdomain, top_n=None)
    staff = {m.slug: m for m in get_active_staff(include_owner=False, roles=("seller",))}
    for slug, (text, pairs) in per_seller.items():
        member = staff.get(slug)
        if member is None:
            continue
        if member.tg_user_id:
            try:
                sent = await bot_runtime.send_message(
                    chat_id=member.tg_user_id, text=text, parse_mode="HTML", disable_web_page_preview=True,
                )
                stats["personal_dm_sent"] += 1
                await reply_followup.remember_digest(
                    db, member.tg_user_id, int(getattr(sent, "message_id", 0) or 0), slug,
                    reply_followup.digest_items(pairs),
                )
            except Exception as e:
                logger.error(f"[TASK_PERSONAL] DM {slug} failed: {type(e).__name__}: {e}")
        if mail_configured() and member.moizvonki_emails:
            try:
                subject = f"Vazifalaringiz: {now_local.strftime('%d.%m.%Y')}"
                await asyncio.to_thread(send_email, member.moizvonki_emails[0], subject, text)
                stats["personal_email_sent"] += 1
            except Exception as e:
                logger.error(f"[TASK_PERSONAL] email {slug} failed: {type(e).__name__}")
    logger.info(f"[TASK_PERSONAL] {stats} (email={'on' if mail_configured() else 'off'})")
    return stats
