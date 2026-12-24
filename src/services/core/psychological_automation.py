"""
Psychological Automation Service — Avtomatlashtirilgan Kouching va Proaktiv To'siqlarni Sindirish.

Bu modul Oisha-OS ga quyidagi to'liq avtomatlashtirilgan imkoniyatlarni beradi:
1. Kunlik ertalabki motivatsion booster (09:15) — Jamoa uchun kunni kuchli psixologik ruhda boshlash.
2. Sotuvchilarning qo'ng'iroq kechiktirishini avtomatik aniqlash (11:30 & 15:30) — AmoCRM da qotib qolgan
   (24-48 soatdan ortiq aloqaga chiqilmagan) lidlar uchun mas'ul menejerga to'g'ridan-to'g'ri
   "Hozir telefon qilsang nima bo'ladi?..." dekonstruktsiyasi va 60 soniyalik mikroskript yuborish.
3. PM loyiha kechikishi va konflikt himoyasi (11:45 & 16:30) — Airtable/loyihalarda deadline yaqinlashayotgan
   yoki statusi kechikayotgan loyihalar uchun PMga mijoz bilan diplomatik va dadil muloqot qilish
   xabarini tayyorlab berish.
4. Avtomatik hisobdorlik (Accountability Check) — Kouching yuborilgandan so'ng amaliyot natijasini kuzatish.
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
import time
from datetime import date
from typing import Any, Dict, List, Optional

from src.services.core.psychological_coach import (
    PsychologicalCoach,
)

logger = logging.getLogger("PsychologicalAutomation")


class PsychologicalAutomationService:
    """To'liq avtonom psixologik qo'llab-quvvatlash va kouching servisi."""

    def __init__(
        self,
        *,
        db: Any = None,
        amocrm: Any = None,
        airtable: Any = None,
        bot_client: Any = None,
    ):
        self.db = db
        self.amocrm = amocrm
        self.airtable = airtable
        self.bot_client = bot_client

    _FALLBACK_BOOSTS = (
        "Xayrli tong, jamoa!\n\nRad javobi shaxsiy magʻlubiyat emas, u keyingi qadamni aniqlashtiradi. "
        "Bugun bitta qiyin qoʻngʻiroqni tushlikdan oldin qilib qoʻying, qolgani yengil ketadi.",
        "Assalomu alaykum, jamoa!\n\nKechiktirilgan ish har soatda ogʻirlashadi. "
        "Roʻyxatingizdagi eng noqulay vazifani birinchi boʻlib bajaring va oʻzingizni erkin his qiling.",
        "Xayrli tong!\n\nMijoz narxdan emas, noaniqlikdan qoʻrqadi. "
        "Bugun har bir suhbatda keyingi aniq qadamni kelishib oling: sana, vaqt, natija.",
        "Assalomu alaykum!\n\nBugun javob kutayotgan mijozlardan boshlaylik. "
        "Ularning savoliga javob berib, keyingi suhbat vaqtini kelishib olaylik.",
        "Xayrli tong, jamoa!\n\nBugun bitta eski mijozga shunchaki holini soʻrab yozing. "
        "Eng yaxshi bitimlar koʻpincha shunday oddiy xabardan boshlanadi.",
        "Assalomu alaykum!\n\nNarxni aytishdan uyalmang: siz xarajat emas, natija sotyapsiz. "
        "Ovozingiz ishonchli boʻlsa, mijoz ham ishonadi.",
        "Xayrli tong!\n\nKechagi natija kechada qoldi. Bugun bitta narsani yaxshiroq qiling: "
        "bitta qoʻshimcha qoʻngʻiroq, bitta tezroq javob yoki bitta toza hisobot.",
    )

    _SYSTEM_PROMPT = (
        "Sen Oisha — Jon Branding agentligining jamoa yetakchisi. Har kuni ertalab jamoaga "
        "(faqat sotuv menejerlariga) Telegramda sotuv haqida qisqa motivatsion xabar yozasan. "
        "Odamdek, samimiy, tabiiy oʻzbek tilida (lotin) yoz. 3-6 qator, 400 belgidan oshmasin. "
        "Har safar mavzu va tuzilishni oʻzgartir: baʼzan bitta fikr, baʼzan kichik hikoya, "
        "baʼzan savol, baʼzan bugungi bitta amaliy vazifa. Shablon sarlavhalar, roʻyxatlar, "
        "'MINDSET BOOST' kabi yozuvlar ishlatma. Markdown belgilari (*, _, #, `) MUTLAQO ishlatma. "
        "Koʻpi bilan 1-2 emoji. Faqat xabar matnini qaytar."
    )

    _TOPICS = (
        "rad javobidan qoʻrqmaslik", "qoʻngʻiroqni kechiktirmaslik", "narxni ishonch bilan aytish",
        "mijozga proaktiv yozish", "mijozning eʼtirozini tinglash", "jamoaviy yordam",
        "kichik gʻalabalarni nishonlash", "eski mijozlarni qayta faollashtirish", "tez javob berish",
        "intizom va kun rejasi", "mijozni tinglash", "dushanba energiyasi", "hafta yakunini kuchli tugatish",
        "xatodan oʻrganish", "fokus va chalgʻimaslik",
    )

    @staticmethod
    def _clean_plain(text: str) -> str:
        """Telegramda yulduzcha/markdown koʻrinib qolmasligi uchun tozalash."""
        text = re.sub(r"[*_`#]+", "", text or "")
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip().strip('"').strip()

    def generate_morning_boost(self, today: Optional[date] = None) -> str:
        """AI ishlamasa: sana boʻyicha aylanadigan oddiy (markdownsiz) matn."""
        today = today or date.today()
        return self._FALLBACK_BOOSTS[today.toordinal() % len(self._FALLBACK_BOOSTS)]

    async def _collect_facts(self) -> List[str]:
        """Sotuv guruhi uchun faqat amoCRM maʼlumotlari."""
        facts: List[str] = []
        if self.amocrm and hasattr(self.amocrm, "get_all_leads"):
            try:
                leads = await asyncio.to_thread(self.amocrm.get_all_leads, limit=250) or []
                open_leads = [l for l in leads if str(l.get("status_id")) not in {"142", "143"}]
                won = [l for l in leads if str(l.get("status_id")) == "142"]
                cutoff = time.time() - 3 * 86400
                stale = [l for l in open_leads if (l.get("updated_at") or 0) and l["updated_at"] < cutoff]
                total = sum(float(l.get("price") or 0) for l in open_leads)
                facts.append(f"Ochiq lidlar: {len(open_leads)} ta, umumiy qiymati {total:,.0f}.")
                if stale:
                    names = ", ".join(str(l.get("name") or l.get("id")) for l in stale[:3])
                    facts.append(f"3 kundan beri harakatsiz lidlar: {len(stale)} ta (masalan: {names}).")
                top = sorted(open_leads, key=lambda l: float(l.get("price") or 0), reverse=True)[:3]
                if top and float(top[0].get("price") or 0) > 0:
                    facts.append("Eng katta ochiq bitimlar: " + ", ".join(
                        f"{l.get('name') or l.get('id')} ({float(l.get('price') or 0):,.0f})" for l in top
                    ) + ".")
                recent_won = [l for l in won if (l.get("closed_at") or 0) >= time.time() - 7 * 86400]
                if recent_won:
                    facts.append(f"Oxirgi 7 kunda yopilgan bitimlar: {len(recent_won)} ta.")
            except Exception as exc:
                logger.warning("[PSYCH_AUTO] AmoCRM faktlari olinmadi: %s", exc)
        return facts

    async def generate_daily_boost(self, today: Optional[date] = None) -> str:
        """Ertalabki 09:15 jamoaviy impuls — har kuni AI bilan yangi matn."""
        today = today or date.today()
        weekdays = ["dushanba", "seshanba", "chorshanba", "payshanba", "juma", "shanba", "yakshanba"]
        topic = random.choice(self._TOPICS)  # nosec B311 - not security related
        prompt = (
            f"Bugun {today.isoformat()}, {weekdays[today.weekday()]}. "
            f"Bugungi mavzu: {topic}. Jamoaga bugungi ertalabki xabarni yoz."
        )
        facts = await self._collect_facts()
        if facts:
            prompt += (
                "\n\nBugungi haqiqiy holat (faqat shu raqam va nomlarga tayan, oʻylab topma):\n- "
                + "\n- ".join(facts)
                + "\nXabarni shu holatdan kelib chiqib yoz: aniq raqam yoki mijoz nomini tilga ol "
                "va bugun nima qilish kerakligini ayt. Mavzu ikkinchi darajali."
            )
        try:
            from src.services.utils.free_ai_router import get_free_ai_router

            result = await get_free_ai_router().generate_text(
                prompt, system=self._SYSTEM_PROMPT, max_tokens=400, temperature=0.95
            )
            text = self._clean_plain(getattr(result, "text", "") or "")
            if re.search(r"loyiha|loyixa|лойи[ҳх]а|проект|project", text, re.IGNORECASE):
                return self.generate_morning_boost(today)
            if 40 <= len(text) <= 1500:
                return text
            logger.warning("[PSYCH_AUTO] AI boost uzunligi yaroqsiz (%d)", len(text))
        except Exception as exc:
            logger.warning("[PSYCH_AUTO] AI boost xatosi, fallback: %s", exc)
        return self.generate_morning_boost(today)

    async def scan_and_generate_sales_reluctance_interventions(
        self, limit: int = 5
    ) -> List[Dict[str, Any]]:
        """AmoCRM dagi harakatsiz/qotib qolgan lidlar uchun avtomatik kouching tayyorlash."""
        interventions: List[Dict[str, Any]] = []
        if not self.amocrm:
            logger.warning("[PSYCH_AUTO] AmoCRM client mavjud emas, soxta ma'lumot berilmaydi.")
            return interventions

        try:
            leads = []
            if hasattr(self.amocrm, "get_stagnated_leads"):
                leads = await asyncio.to_thread(self.amocrm.get_stagnated_leads, hours=24, limit=limit)
            elif hasattr(self.amocrm, "get_all_leads"):
                all_leads = await asyncio.to_thread(self.amocrm.get_all_leads, limit=limit * 3)
                leads = [l for l in (all_leads or []) if str(l.get("status_id")) not in {"142", "143"}][:limit]

            for lead in (leads or []):
                lead_id = lead.get("id")
                name = lead.get("name") or f"Lead #{lead_id}"
                price = lead.get("price") or 0
                price_str = f"${price:,.0f}" if price else "$2,500"
                manager_id = lead.get("responsible_user_id")

                breakthrough = PsychologicalCoach.deconstruct_fear(
                    text=f"mijozga telefon qilmoqchi lekin qilolmayapti {name}",
                    role="sales",
                    client_name=name,
                    context={"deal_value": price_str, "lead_id": lead_id},
                )
                formatted = (
                    f"🚨 **AVTOMATIK SOTUV PUSH & KOUCHING**\n"
                    f"👤 **Lid:** `{name}` (ID: #{lead_id}) | 💰 Qiymat: `{price_str}`\n"
                    "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"❓ **Nega telefon qilmayapsan? Hozir qilsang nima bo'ladi?**\n"
                    f"{breakthrough.worst_case_analysis}\n\n"
                    f"⏳ **Qilmaslikning narxi:**\n"
                    f"{breakthrough.inaction_cost}\n\n"
                    f"{breakthrough.micro_script}\n\n"
                    f"{breakthrough.action_challenge}"
                )
                interventions.append({
                    "lead_id": lead_id,
                    "manager_id": manager_id,
                    "client_name": name,
                    "deal_value": price_str,
                    "message": formatted,
                })
        except Exception as exc:
            logger.error("[PSYCH_AUTO] Sales scan xatoligi: %s", exc, exc_info=True)

        return interventions

    async def scan_and_generate_pm_interventions(
        self, limit: int = 5
    ) -> List[Dict[str, Any]]:
        """Airtable/loyiha tizimidagi xavfli loyihalar uchun avtomatik PM kouching."""
        interventions: List[Dict[str, Any]] = []
        if not self.airtable and not hasattr(self.db, "get_all_projects"):
            return interventions

        try:
            projects = []
            if self.airtable and hasattr(self.airtable, "get_overdue_projects"):
                projects = await asyncio.to_thread(self.airtable.get_overdue_projects, limit=limit)
            elif self.db and hasattr(self.db, "get_all_projects"):
                projects = await self.db.get_all_projects()

            for proj in (projects or [])[:limit]:
                proj_name = proj.get("name") or proj.get("project_name") or "Loyiha"
                manager = proj.get("manager") or proj.get("pm") or "PM"
                deadline = proj.get("deadline") or "Yaqin kunlarda"

                breakthrough = PsychologicalCoach.deconstruct_fear(
                    text=f"kechikishni aytishga qo'rqyapman {proj_name}",
                    role="pm",
                    client_name=proj_name,
                    context={"project_name": proj_name, "deadline": deadline},
                )
                formatted = (
                    f"🛡 **AVTOMATIK PM LOYIHA HIMOYASI & KOUCHING**\n"
                    f"📁 **Loyiha:** `{proj_name}` | 👤 **PM:** `{manager}`\n"
                    f"📅 **Deadline:** `{deadline}`\n"
                    "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"{breakthrough.worst_case_analysis}\n\n"
                    f"{breakthrough.micro_script}\n\n"
                    f"{breakthrough.action_challenge}"
                )
                interventions.append({
                    "project_name": proj_name,
                    "manager": manager,
                    "deadline": deadline,
                    "message": formatted,
                })
        except Exception as exc:
            logger.error("[PSYCH_AUTO] PM scan xatoligi: %s", exc, exc_info=True)

        return interventions

    async def deliver_interventions(
        self,
        interventions: List[Dict[str, Any]],
        target_chat_id: Any,
        topic_id: Optional[int] = None,
    ) -> int:
        """Tayyorlangan kouching xabarlarini avtomatik Telegramga yetkazish."""
        if not self.bot_client or not target_chat_id:
            logger.warning("[PSYCH_AUTO] bot_client yoki target_chat_id yo'q.")
            return 0

        sent_count = 0
        for item in interventions:
            msg = item.get("message")
            if not msg:
                continue
            try:
                kwargs: Dict[str, Any] = {"parse_mode": "markdown"}
                if topic_id:
                    kwargs["message_thread_id"] = topic_id
                await self.bot_client.send_message(target_chat_id, msg, **kwargs)
                sent_count += 1
                await asyncio.sleep(0.5)
            except Exception as exc:
                logger.error("[PSYCH_AUTO] Xabar yuborishda xato: %s", exc)

        return sent_count
