"""Canonical AI worker blueprints and Hermes cron slug mappings."""
from __future__ import annotations

from dataclasses import dataclass

from src.private_identity import private_int, real_text


@dataclass(frozen=True)
class AgentBlueprint:
    """Declarative blueprint for hiring/evaluating specialized AI worker agents."""

    slug: str
    name: str
    role: str
    department: str
    engine: str  # "oisha_scheduler" | "hermes_cron"
    schedule_expr: str
    target_destination: str
    kpi_metric: str
    description: str
    default_prompt: str = ""


_EVENING_STANDUP_PROMPT = (
    real_text("Soat 18:00 boʼldi. Ish kunining kechki sarhisob vaqti! "
    "Quyidagi matnni aynan qaytar: kirish va roʼyxatdagi ism hamda @usernameʼlarni saqla. "
    "Qoʼshimcha izoh, qoida yoki boshqa ism yozma. Xabarni vosita bilan yuborma; "
    "faqat yakuniy matnni qaytar, tizim avtomatik yetkazadi.\n\n"
    "Jamoa, bugun yakunlagan ishlaringizni qisqa va aniq yozib qoldiring:\n\n"
    "1. Tetamurabonu Tetaborova @teta_yordamchi\n"
    "2. Sigmona Sigmayeva @SigmonJonbranding\n"
    "3. Omeganzerin Omegayodova @OmeganzerinJonbranding\n"
    "4. Kappanboy Gaziyev @kappan_kappayo\n"
    "5. Lambdina @MenejerLambdina\n"
    "6. Epsigul @jb_moliya\n"
    "7. Baxtiyorjon Gaziyev @baxtiyorjongaziyev")
)

CANONICAL_AGENT_BLUEPRINTS: tuple[AgentBlueprint, ...] = (
    AgentBlueprint(
        "ai_rop", "AI ROP (Sotuv Boʼlimi Rahbari)", "Sales Director & Funnel Controller",
        "Sales", "oisha_scheduler", "09:00, 14:00, 18:30 (Mon-Sat)",
        real_text("telegram:-1009000001001:115"), "50/20/10/3/1 kunlik voronka va 0 overdue task",
        real_text("Sotuvchilar (Tetamurabonu, Sigmona, Omeganzerin) 50/20/10/3/1 normasini va Moizvonki qoʼngʼiroqlarini nazorat qiladi."),
    ),
    AgentBlueprint(
        "ai_call_qa", "AI Call QA (Sifat va Skript Murabbiyi)", "Call Quality Auditor & EVQN Script Coach",
        "Sales", "oisha_scheduler", "Every 10m + Hourly Coaching (10:00-19:00)",
        real_text("telegram:-1009000001001:115"), ">=3 daqiqalik suhbatlar EVQN tahlili va xatolar ustida ishlash",
        "Moizvonki va AmoCRM audio yozuvlarini eshitib, sotuvchilarning xatolarini va EVQN savollarini tahlil qiladi.",
    ),
    AgentBlueprint(
        "ai_hr_attendance_10", "AI HR — Ertalabki Davomat (10:00)", "HR & Morning Standup Controller",
        "HR & Operations", "hermes_cron", "0 10 * * 1-6", real_text("telegram:-1009000001012"),
        "8 nafar xodimning soat 10:00 da ishga kelishi va 1-vazifasi",
        "Har kuni 10:00 da barcha xodimlarni birma-bir teg qilib ishga kelganini va bugungi 1-vazifasini soʼraydi.",
        "Soat 10:00 boʼldi. `crm_get_team_roster` dagi barcha 8 nafar xodimni birma-bir teg qilib ishga kelganini soʼra.",
    ),
    AgentBlueprint(
        "ai_hr_lunch_13", "AI HR — Tushlik va Dam Olish (13:00)", "HR Wellness & Break Coordinator",
        "HR & Operations", "hermes_cron", "0 13 * * 1-6", real_text("telegram:-1009000001012"),
        "Jamoaning 13:00-14:00 oraligʼida tartibli tushlik qilishi",
        "Soat 13:00 da jamoani tushlikka chiqaradi va 14:00 da ishga qaytishni eslatadi.",
        "Jamoaga samimiy tushlik tilagini yoz va soat 14:00 da hamma ishga qaytishini eslat.",
    ),
    AgentBlueprint(
        "ai_hr_return_14", "AI HR — Tushlikdan Qaytish Nazorati (14:00)", "HR Post-Lunch Return Controller",
        "HR & Operations", "hermes_cron", "0 14 * * 1-6", real_text("telegram:-1009000001012"),
        "Soat 14:00 da 100% jamoaning ishga qaytishi",
        "Soat 14:00 da barcha xodimlarni birma-bir teg qilib tushlikdan qaytganini tekshiradi.",
        "Soat 14:00 boʼldi. Barcha 8 nafar xodimni birma-bir teg qilib, ishga qaytganliklarini tekshir.",
    ),
    AgentBlueprint(
        "ai_hr_evening_18", "AI HR — Kechki Sarhisob / Standup (18:00)", "HR Evening Standup Collector",
        "HR & Operations", "hermes_cron", "0 18 * * 1-6", real_text("telegram:-1009000001012"),
        "Har bir xodimning kunlik bajargan ishlari hisoboti",
        "Soat 18:00 da tasdiqlangan 9 kishilik roʼyxatdan bugun yakunlagan ishlarini soʼraydi.",
        _EVENING_STANDUP_PROMPT,
    ),
    AgentBlueprint(
        "ai_lead_hunter", "AI Targetolog & Speed-to-Lead", "Lead Intake & Unowned Deal Watchdog",
        "Marketing & Sales", "oisha_scheduler", "Every 2m (Meta Lead Ads + Unowned Lead Alert)",
        real_text("telegram:-1009000001001:1020"), "Yangi lidga <15 daqiqada javob va 0 egasiz bitim",
        "Meta/Instagramʼdan tushgan yangi lidlarni AmoCRM va 1020-topikka uzatadi hamda egasiz bitimlarni nazorat qiladi.",
    ),
    AgentBlueprint(
        "ai_debitor_finance", "AI Hisobchi & Debitor Nazoratchisi", "Finance & Accounts Receivable Agent",
        "Finance", "hermes_cron", "0 11 * * 1-6", f"telegram:{private_int('staff.baxtiyorjon.telegram_id')}",
        "Kutilayotgan toʼlovlar va shartnomalar nazorati",
        "AmoCRMʼda shartnoma yuborilgan va toʼlov kutilayotgan bitimlarni tekshirib, eslatma beradi.",
        "AmoCRMʼdagi toʼlov kutilayotgan va shartnoma bosqichidagi issiq bitimlarni `crm_get_rop_digest` va `crm_search_leads` orqali tekshirib, qisqa debitorlik/toʼlov nazorati xulosasini tayyorla.",
    ),
)

_HERMES_NAME_TO_SLUG = {
    "ertalab-davomat-10-00": "ai_hr_attendance_10",
    "tushlik-ishtaha": "ai_hr_lunch_13",
    "tushlikdan-qaytish-tekshiruvi": "ai_hr_return_14",
    "kechki-sarhisob-18-00": "ai_hr_evening_18",
    "ai-debitor-nazorati": "ai_debitor_finance",
}
