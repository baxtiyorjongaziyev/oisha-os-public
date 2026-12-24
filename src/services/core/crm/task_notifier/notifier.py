"""
Main notifier class for AmoCRM task alerts.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict, List, Optional, Set, Tuple

from src.private_identity import real_id
from src.settings import settings

from src.services.core.crm.task_notifier import digest as _digest
from src.services.core.crm.task_notifier.formatter import (
    format_task_notification,
    DEFAULT_SUBDOMAIN,
)
from src.services.core.crm.task_notifier.personal import send_personal_tasks

logger = logging.getLogger('AmoCRMTaskNotifier')

DEFAULT_FORWARD_GROUP_ID = real_id(-1009000001001)
DEFAULT_FORWARD_TOPIC_ID = 443

def _is_working_hours() -> bool:
    """Check if current time is within official working hours (10:00 - 18:00, Mon-Sat)."""
    from src.time_utils import get_local_now
    now = get_local_now()
    if now.weekday() == 6:  # Sunday
        return False
    return 10 <= now.hour < 18


class AmoCrmTaskNotifier:
    """Direct amoCRM task notification engine using @jonairobot."""

    def __init__(self, amocrm=None, db=None, bot_runtime=None):
        self.amocrm = amocrm
        self.db = db
        self.bot_runtime = bot_runtime
        self._sent_alerts: Set[str] = set()

    def _get_target_destination(self) -> Tuple[Optional[int], Optional[int]]:
        """Get destination chat_id and message_thread_id."""
        group_id = (
            getattr(settings, "AMOCRM_ALERT_FORWARD_GROUP_ID", None)
            or DEFAULT_FORWARD_GROUP_ID
            or getattr(settings, "CRM_GROUP_ID", None)
            or getattr(settings, "TEAM_GROUP_ID", None)
        )
        topic_id = (
            getattr(settings, "AMOCRM_ALERT_FORWARD_TOPIC_ID", None)
            or DEFAULT_FORWARD_TOPIC_ID
            or getattr(settings, "TOPIC_FOLLOWUP_ID", None)
            or getattr(settings, "TOPIC_TASKS_ID", None)
        )
        return group_id, topic_id

    def _dedup_key(self, task_id: int, alert_type: str) -> str:
        return f"amocrm_task_alert:{task_id}:{alert_type}"

    async def is_alert_sent(self, task_id: int, alert_type: str) -> bool:
        """Check if alert was already sent."""
        key = self._dedup_key(task_id, alert_type)
        if key in self._sent_alerts:
            return True
        if self.db and hasattr(self.db, "get_state"):
            try:
                state = await self.db.get_state(key)
                if state:
                    self._sent_alerts.add(key)
                    return True
            except Exception as e:
                logger.debug(f"[TASK_NOTIFIER] DB dedup check warning: {e}")
        return False

    async def mark_alert_sent(self, task_id: int, alert_type: str) -> None:
        """Mark alert as sent in memory and persistent DB."""
        key = self._dedup_key(task_id, alert_type)
        self._sent_alerts.add(key)
        if self.db and hasattr(self.db, "set_state"):
            try:
                await self.db.set_state(key, {"sent_at": time.time(), "task_id": task_id, "type": alert_type})
            except Exception as e:
                logger.debug(f"[TASK_NOTIFIER] DB dedup save warning: {e}")

    async def send_task_alert(
        self,
        task: Dict[str, Any],
        alert_type: str = "due",
        force: bool = False,
    ) -> bool:
        """Send task alert to Sales Follow-up Topic via @jonairobot."""
        task_id = task.get("id")
        if not task_id:
            return False
        if not force and alert_type in ("due", "overdue") and _digest.get_task_alert_mode() == "digest":
            logger.debug(f"[TASK_NOTIFIER] Digest mode: per-task {alert_type} alert for {task_id} suppressed.")
            return False
        if not force and await self.is_alert_sent(task_id, alert_type):
            logger.debug(f"[TASK_NOTIFIER] Task {task_id} {alert_type} alert already sent. Skipping.")
            return False
        if not self.bot_runtime:
            logger.warning("[TASK_NOTIFIER] bot_runtime not available. Cannot send alert.")
            return False

        group_id, topic_id = self._get_target_destination()
        if not group_id:
            logger.warning("[TASK_NOTIFIER] Target group_id not configured.")
            return False

        # Fetch full task data if needed
        if self.amocrm and (not task.get("text") or (not task.get("entity_id") and not task.get("element_id"))):
            try:
                if hasattr(self.amocrm, "get_task"):
                    full_task = await self.amocrm.get_task(int(task_id))
                    if full_task and isinstance(full_task, dict):
                        task = {**full_task, **task}
            except Exception as e:
                logger.debug(f"[TASK_NOTIFIER] Could not auto-fetch full task {task_id}: {e}")

        # Guard future due alerts
        complete_till = task.get("complete_till")
        now_ts = time.time()
        if alert_type == "due" and complete_till and int(complete_till) > (now_ts + 900):
            logger.debug(f"[TASK_NOTIFIER] Task {task_id} deadline is in the future ({complete_till}). Skipping due alert.")
            return False

        # Skip empty alerts
        if not task.get("text") and not task.get("entity_id") and not task.get("element_id"):
            logger.debug(f"[TASK_NOTIFIER] Task {task_id} has no entity or text. Skipping empty alert.")
            return False

        # Resolve entity & user info
        entity_type = task.get("entity_type") or "leads"
        entity_id = task.get("entity_id") or task.get("element_id")
        lead_or_contact = None
        contact_details = None
        phone = None
        responsible_name = None

        if self.amocrm:
            try:
                resp_id = task.get("responsible_user_id")
                if resp_id and hasattr(self.amocrm, "get_user_name"):
                    responsible_name = await asyncio.to_thread(self.amocrm.get_user_name, resp_id)
                if entity_id:
                    if entity_type in ("leads", 2) and hasattr(self.amocrm, "get_lead"):
                        lead_or_contact = await self.amocrm.get_lead(int(entity_id))
                        if hasattr(self.amocrm, "get_lead_phone"):
                            phone = await asyncio.to_thread(self.amocrm.get_lead_phone, int(entity_id))
                        contacts = lead_or_contact.get("_embedded", {}).get("contacts", []) if lead_or_contact else []
                        if contacts and hasattr(self.amocrm, "get_contact_details_async"):
                            first_contact_id = contacts[0].get("id")
                            if first_contact_id:
                                contact_details = await self.amocrm.get_contact_details_async(int(first_contact_id))
                    elif entity_type in ("contacts", 1) and hasattr(self.amocrm, "get_contact_details_async"):
                        lead_or_contact = await self.amocrm.get_contact_details_async(int(entity_id))
                        if lead_or_contact and "phone" in lead_or_contact:
                            phone = lead_or_contact.get("phone")
            except Exception as e:
                logger.error(f"[TASK_NOTIFIER] Error resolving entity details for task {task_id}: {e}")

        # Check non-client filter
        if entity_id and entity_type in ("leads", 2):
            try:
                from src.services.core.crm.non_client_filter import is_non_client_lead
                is_nc, reason = await is_non_client_lead(int(entity_id), amocrm_client=self.amocrm, lead_data=lead_or_contact)
                if is_nc:
                    logger.info(f"[TASK_NOTIFIER] Task {task_id} blocked: lead {entity_id} is marked as non-client ({reason})")
                    await self.mark_alert_sent(task_id, alert_type)
                    return False
            except Exception as e:
                logger.debug(f"[TASK_NOTIFIER] Non-client check warning: {e}")

        subdomain = getattr(self.amocrm, "subdomain", None) or DEFAULT_SUBDOMAIN
        text, buttons = format_task_notification(
            task=task,
            lead_or_contact=lead_or_contact,
            contact_details=contact_details,
            phone=phone,
            responsible_name=responsible_name,
            alert_type=alert_type,
            subdomain=subdomain,
        )
        try:
            await self.bot_runtime.send_message(
                chat_id=group_id,
                text=text,
                message_thread_id=topic_id,
                buttons=buttons,
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
            await self.mark_alert_sent(task_id, alert_type)
            logger.info(
                f"[TASK_NOTIFIER] Sent {alert_type} alert for task {task_id} (entity={entity_id}) to group {group_id} topic {topic_id}"
            )
            return True
        except Exception as e:
            logger.error(f"[TASK_NOTIFIER] Failed to send message for task {task_id}: {e}")
            return False

    async def check_and_notify_due_tasks(self, limit: int = 250) -> Dict[str, int]:
        """Proactive check of open tasks from AmoCRM API."""
        stats = {"due_sent": 0, "overdue_sent": 0, "skipped": 0, "total_open": 0}
        if not _is_working_hours():
            logger.debug("[TASK_NOTIFIER] Outside working hours (10:00-18:00 Mon-Sat). Skipping task notification loop.")
            return stats
        if not self.amocrm:
            logger.debug("[TASK_NOTIFIER] AmoCRM client not available for polling.")
            return stats
        if _digest.get_task_alert_mode() == "digest":
            await self.send_daily_digest(stats)
            return stats
        try:
            tasks = await self.amocrm.get_tasks(is_completed=False)
            stats["total_open"] = len(tasks)
            now = time.time()
            for task in tasks:
                complete_till = task.get("complete_till")
                if not complete_till:
                    stats["skipped"] += 1
                    continue
                diff = now - complete_till
                if -60 <= diff <= 900:
                    sent = await self.send_task_alert(task, alert_type="due")
                    if sent:
                        stats["due_sent"] += 1
                    else:
                        stats["skipped"] += 1
                elif 900 < diff <= (4 * 3600):
                    sent = await self.send_task_alert(task, alert_type="overdue")
                    if sent:
                        stats["overdue_sent"] += 1
                    else:
                        stats["skipped"] += 1
                else:
                    stats["skipped"] += 1
            if stats["due_sent"] > 0 or stats["overdue_sent"] > 0:
                logger.info(
                    f"[TASK_NOTIFIER] Proactive cycle complete: {stats['due_sent']} due, {stats['overdue_sent']} overdue sent out of {stats['total_open']} tasks."
                )
        except Exception as e:
            logger.error(f"[TASK_NOTIFIER] Error in proactive task check: {e}", exc_info=True)
        return stats

    async def _digest_already_sent(self, key: str) -> bool:
        if key in _digest._SENT_DAYS:
            return True
        if self.db and hasattr(self.db, "get_state"):
            try:
                if await self.db.get_state(key):
                    _digest._SENT_DAYS.add(key)
                    return True
            except Exception as e:
                # Holat nomaʼlum: takror yubormaslik uchun shu tsiklni oʻtkazib yuboramiz.
                logger.warning(f"[TASK_DIGEST] DB check failed, skipping this cycle: {e}")
                return True
        return False

    async def _mark_digest(self, key: str, value: Dict[str, Any]) -> None:
        if self.db and hasattr(self.db, "set_state"):
            try:
                await self.db.set_state(key, value)
            except Exception as e:
                logger.warning(f"[TASK_DIGEST] DB mark warning: {e}")

    async def _unmark_digest(self, key: str) -> None:
        if not (self.db and hasattr(self.db, "set_state")):
            return
        try:
            if hasattr(self.db, "delete_state"):
                await self.db.delete_state(key)
            else:
                await self.db.set_state(key, None)
        except Exception as e:
            logger.warning(f"[TASK_DIGEST] DB unmark warning: {e}")

    async def send_daily_digest(self, stats: Optional[Dict[str, int]] = None) -> bool:
        """Kuniga bitta vazifalar roʻyxatini yuboradi. Yuborilgan boʻlsa True."""
        from src.time_utils import get_local_now

        stats = stats if stats is not None else {}
        stats.setdefault("digest_sent", 0)
        now_local = get_local_now()
        key = _digest.digest_key(now_local.strftime("%Y-%m-%d"))

        if await self._digest_already_sent(key):
            return False
        last_empty = _digest._EMPTY_CHECKED_AT.get(key)
        if last_empty and time.time() - last_empty < _digest.EMPTY_RECHECK_SECONDS:
            return False
        if not self.bot_runtime:
            logger.warning("[TASK_DIGEST] bot_runtime not available.")
            return False
        group_id, topic_id = self._get_target_destination()
        if not group_id:
            return False

        async with _digest.get_digest_lock():
            # Lock ichida qayta tekshiruv: parallel scheduler ikkinchi marta yubormasin.
            if await self._digest_already_sent(key):
                return False
            try:
                tasks = await self.amocrm.get_tasks(is_completed=False)
            except Exception as e:
                logger.error(f"[TASK_DIGEST] get_tasks failed: {e}")
                return False
            subdomain = getattr(self.amocrm, "subdomain", None) or DEFAULT_SUBDOMAIN
            if not isinstance(subdomain, str):
                subdomain = DEFAULT_SUBDOMAIN
            overdue, today, dstats = await _digest.collect_digest_tasks(self.amocrm, tasks or [], now_local)
            text = _digest.format_task_digest(overdue, today, now_local, subdomain) if (overdue or today) else None
            stats.update(dstats)
            if not text:
                # Boʻsh: hech narsa yuborilmaydi va kun belgilanmaydi; keyingi tekshiruv 1 soatdan keyin.
                _digest._EMPTY_CHECKED_AT[key] = time.time()
                return False
            attempts = _digest._SEND_ATTEMPTS.get(key, 0)
            if attempts >= _digest.MAX_SEND_ATTEMPTS:
                logger.warning(f"[TASK_DIGEST] {key}: {attempts} attempts used, not retrying today.")
                return False
            _digest._SEND_ATTEMPTS[key] = attempts + 1
            # Yuborishdan OLDIN belgilaymiz: restart/bekor qilish takror xabar bermasin.
            _digest._SENT_DAYS.add(key)
            await self._mark_digest(key, {"status": "sending", "at": time.time()})
            try:
                await self.bot_runtime.send_message(
                    chat_id=group_id,
                    text=text,
                    message_thread_id=topic_id,
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                )
            except Exception as e:
                logger.error(f"[TASK_DIGEST] Failed to send digest: {e}")
                _digest._SENT_DAYS.discard(key)
                await self._unmark_digest(key)
                return False
            await self._mark_digest(
                key, {"status": "sent", "sent_at": time.time(), "overdue": dstats["overdue"], "today": dstats["today"]}
            )
            stats["digest_sent"] = 1
            logger.info(f"[TASK_DIGEST] Sent daily digest {key}: {dstats}")
            await self._send_seller_digests(overdue, today, now_local, subdomain, stats)
            try:
                stats.update(await send_personal_tasks(self.bot_runtime, self.db, overdue, today, now_local, subdomain))
            except Exception as e:
                logger.error(f"[TASK_PERSONAL] failed: {e}")
            return True

    async def _send_seller_digests(self, overdue, today, now_local, subdomain, stats) -> None:
        """Har sotuvchiga oʻz tegidagi eng muhim vazifalarni oʻz topicʼiga yuboradi (xato boshqasini toʻxtatmaydi)."""
        from src.schedulers.remote_staff_checkin_scheduler import SALES_GROUP_ID

        stats.setdefault("seller_digests_sent", 0)
        try:
            per_seller = _digest.build_seller_digest_items(overdue, today, now_local, subdomain)
        except Exception as e:
            logger.error(f"[TASK_DIGEST] seller digests build failed: {e}")
            return
        from src.services.core.crm.task_notifier import reply_followup

        for slug, (text, pairs) in per_seller.items():
            try:
                sent = await self.bot_runtime.send_message(
                    chat_id=SALES_GROUP_ID,
                    text=text,
                    message_thread_id=_digest.SELLER_TOPICS[slug],
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                )
                stats["seller_digests_sent"] += 1
                # Menejer javobi shu xabarga reply boʻladi: roʻyxatni xabar ID bilan saqlaymiz.
                await reply_followup.remember_digest(
                    self.db, SALES_GROUP_ID, int(getattr(sent, "message_id", 0) or 0), slug,
                    reply_followup.digest_items(pairs),
                )
            except Exception as e:
                logger.error(f"[TASK_DIGEST] seller digest {slug} failed: {e}")


def parse_amocrm_task_webhook_data(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Parse AmoCRM form-data / JSON webhook payload to extract task objects."""
    tasks: List[Dict[str, Any]] = []
    if "tasks" in data and isinstance(data["tasks"], list):
        return data["tasks"]
    extracted: Dict[str, Dict[str, Any]] = {}
    for key, val in data.items():
        if "tasks[" in key:
            parts = key.replace("]", "").split("[")
            if len(parts) >= 4:
                event_type = parts[1]
                idx = parts[2]
                field = parts[3]
                item_key = f"{event_type}_{idx}"
                if item_key not in extracted:
                    extracted[item_key] = {"_event_type": event_type}
                extracted[item_key][field] = val
    for item in extracted.values():
        if "id" in item:
            try:
                item["id"] = int(item["id"])
            except (ValueError, TypeError):
                pass
            if "complete_till" in item:
                try:
                    item["complete_till"] = int(item["complete_till"])
                except (ValueError, TypeError):
                    pass
            tasks.append(item)
    return tasks
