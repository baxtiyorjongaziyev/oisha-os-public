"""
Airtable field maps, writable aliases, allowed fields, and terminal stages.
"""
import os

READ_RETRIES = 3
REQUEST_TIMEOUT_SECONDS = 20
BILLING_COOLDOWN_SECONDS = int(
    os.getenv("AIRTABLE_BILLING_COOLDOWN_SECONDS", "21600")
)

_base_tables_cache = {}
_record_url_cache = {}
_records_cache = {}
_billing_blocked_until = 0.0
_billing_block_reason = None

# Field name mapping: code key -> actual Airtable field names (priority order)
FIELD_MAP = {
    "stage": [
        "Jarayon bosqichi (V2)",
        "Loyiha bosqichi",
        "Stage",
        "Status",
        "Holati",
        "Loyiha statusi",
    ],
    "project_name": [
        "Loyiha nomi",
        "Loyihani nomi?",
        "Project Name",
        "Name",
        "Loyiha",
        "Mijoz",
        "Mijoz nomi",
        "Client",
        "Client Name",
        "Title",
        "title",
        "name",
        "Xizmat turi",
        "Xizmat",
        "Task Name",
        "Task",
    ],
    "project_id": ["Loyiha ID", "AmoCRM_ID", "Project ID", "ID"],
    "deadline": ["END sana", "Deadline", "Muddati"],
    "start_date": ["Start sana", "Created", "Start Date"],
    "budget": ["Kelishilgan narx", "Kelishgan narx", "Jami loyiha narxi (UZS)", "Budget"],
    "budget_usd": ["Jami loyiha narxi (USD)"],
    "client": ["Mijoz nomi", "Mijoz", "Client", "Client Name"],
    "next_step": ["Keyingi qadam", "Next Step"],
    "manager": ["PM", "Mas\u0027ul", "Masul", "Manager", "Responsible", "Dizayner", "Designer", "Loyiha boshqaruvchisi"],
    "payment_status": ["To\u2018lov statusi", "To\u0027lov statusi", "To\u0027lovlar holati"],
    "paid_usd": ["Jami to\u0027langan USD"],
    "remaining_usd": ["Qoldiq to\u0027lov $"],
    "summary": ["Xulosa", "Summary", "Chat Summary"],
    "seller": ["Sotuvchi", "Seller", "Closer", "Mas\u0027ul sotuvchi"],
}

PROJECT_WRITE_ALIASES = {
    "Project Name": "Loyiha nomi",
    "Name": "Loyiha nomi",
    "Stage": "Loyiha bosqichi",
    "Status": "Loyiha bosqichi",
    "Stage V2": "Jarayon bosqichi (V2)",
    "Budget": "Kelishilgan narx",
    "Kelishgan narx": "Kelishilgan narx",
    "Jami loyiha narxi (UZS)": "Kelishilgan narx",
    "Created At": "Start sana",
    "Summary": "Xulosa",
    "Chat Summary": "Xulosa",
    "Seller": "Sotuvchi",
    "Client": "Mijoz nomi",
    "Next Step": "Keyingi qadam",
}

# Linked-record fields in "Loyihalar" that require non-empty Airtable rec... IDs.
LINKED_RECORD_FIELDS = frozenset({"PM", "Mijoz nomi", "Sotuvchi"})

# Writable fields in the current "Loyihalar" schema.
PROJECT_ALLOWED_FIELDS = {
    "Loyiha nomi",
    "Loyihani nomi?",
    "Mijoz nomi",
    "Loyiha bosqichi",
    "Jarayon bosqichi (V2)",
    "Start sana",
    "END sana",
    "Kelishilgan narx",
    "Kelishgan narx",
    "To\u0027lovlar holati",
    "Turi",
    "Kurs",
    "Muhim darajasi",
    "Xizmat turi",
    "PM",
    "Sotuvchi",
    "Keyingi qadam",
    "Xulosa",
}

# Successfully completed stages only (used by Advocacy / client_journey).
DONE_STAGES = [
    "Yakunlangan",
    "Done",
    "Completed",
    "Topshirildi",
    "Arxiv",
    "Fayllarni yetkazib berish va topshirish",
]

# Stopped, paused, or cancelled stages — inactive for deadlines/stagnation,
# but NEVER treated as successful completion for Advocacy testimonials.
INACTIVE_STAGES = [
    "To\u0027xtatilgan",
    "To\u2018xtatilgan",
    "To\u02bbxtatilgan",
    "Vaqtinchalik to\u0027xtatilgan",
    "Pauza",
    "Pauzada",
    "Bekor qilingan",
]

_STAGE_V1_TO_V2 = {
    "Brief (Kelishuv)": "Brief / kelishuv",
    "Ishlab chiqarish": "Ish jarayonida",
    "Mijozga yuborish Fikr olish": "Mijozda / feedback",
    "Mijozdan feedback olish": "Mijozda / feedback",
    "Final holatga yetkazish": "Finalizatsiya",
    "Yakunlash / topshirish": "Yakunlash / topshirish",
    "Yakunlangan": "Yakunlangan",
    "To\u0027xtatilgan": "To\u2018xtatilgan",
    "Vaqtinchalik to\u0027xtatilgan": "Pauza",
}

_STAGE_V2_TO_V1 = {
    "Brief / kelishuv": "Brief (Kelishuv)",
    "Ish jarayonida": "Ishlab chiqarish",
    "Mijozda / feedback": "Mijozga yuborish Fikr olish",
    "Finalizatsiya": "Final holatga yetkazish",
    "Yakunlash / topshirish": "Yakunlash / topshirish",
    "Yakunlangan": "Yakunlangan",
    "To\u2018xtatilgan": "To\u0027xtatilgan",
    "Pauza": "Vaqtinchalik to\u0027xtatilgan",
}

_APOSTROPHE_TRANS = str.maketrans({
    "\u0027": "",
    "\u2018": "",
    "\u2019": "",
    "\u02bb": "",
    "\u02bc": "",
})

_DONE_STAGES_NORMALIZED = frozenset(
    stage.strip().lower().translate(_APOSTROPHE_TRANS) for stage in DONE_STAGES
)
_INACTIVE_STAGES_NORMALIZED = _DONE_STAGES_NORMALIZED | frozenset(
    stage.strip().lower().translate(_APOSTROPHE_TRANS) for stage in INACTIVE_STAGES
)


def is_done_stage(stage: str | None) -> bool:
    """Return True only when a stage represents successful completion."""
    if not stage or not isinstance(stage, str):
        return False
    return stage.strip().lower().translate(_APOSTROPHE_TRANS) in _DONE_STAGES_NORMALIZED


def is_inactive_stage(stage: str | None) -> bool:
    """Return True when a V1 or V2 stage is completed, stopped, paused, or cancelled."""
    if not stage or not isinstance(stage, str):
        return False
    return stage.strip().lower().translate(_APOSTROPHE_TRANS) in _INACTIVE_STAGES_NORMALIZED


def sync_stage_fields(next_stage: str) -> dict[str, str]:
    """Build synchronized V1 + V2 Airtable stage fields when a canonical mapping exists."""
    stage = str(next_stage or "").strip()
    if stage in _STAGE_V2_TO_V1:
        return {
            "Jarayon bosqichi (V2)": stage,
            "Loyiha bosqichi": _STAGE_V2_TO_V1[stage],
        }
    if stage in _STAGE_V1_TO_V2:
        return {
            "Loyiha bosqichi": stage,
            "Jarayon bosqichi (V2)": _STAGE_V1_TO_V2[stage],
        }
    return {"Loyiha bosqichi": stage}
