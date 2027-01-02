"""Income workflow handlers — Airtable integration, state management, approvals."""
from __future__ import annotations

import json
import re
import asyncio
import structlog
from typing import Any, Dict, Optional

from src.settings import settings
from src import config

logger = structlog.get_logger()


def income_state_key(message_id: int) -> str:
    return f"income_workflow:{message_id}"


def income_gate_key(message_id: int) -> str:
    return f"income_workflow_gate:{message_id}"


def normalize_income_lookup(text: str) -> str:
    normalized = re.sub(r"[^\w]+", " ", (text or "").lower(), flags=re.UNICODE)
    return " ".join(normalized.split())


def detect_payment_type(text: str, is_first_payment: bool) -> str:
    lowered = (text or "").lower()
    if "to'liq" in lowered or "toliq" in lowered or "full" in lowered:
        return "Oldindan to'liq" if is_first_payment else "Yakuniy"
    if "yakuniy" in lowered or "final" in lowered or "qoldiq" in lowered:
        return "Yakuniy"
    return "Avans" if is_first_payment else "Orada to'lov"


def detect_payment_source(text: str) -> Optional[str]:
    lowered = (text or "").lower()
    if "naqd" in lowered or "cash" in lowered:
        return "Naqd"
    if "bank" in lowered or "hisob" in lowered:
        return "Bank hisobi"
    if "p2p" in lowered or "card" in lowered or "karta" in lowered:
        return "P2P card"
    return None


def format_person_mention(person: Optional[Dict[str, Any]], fallback: str) -> str:
    if not person:
        return fallback
    username = (person.get("username") or "").strip()
    if username:
        return username if username.startswith("@") else f"@{username}"
    user_id = person.get("user_id")
    name = person.get("name") or fallback
    if user_id:
        return f"<a href='tg://user?id={user_id}'>{name}</a>"
    return name


def is_group_open_confirmation(text: str) -> bool:
    lowered = (text or "").lower()
    keywords = (
        "guruh ochildi",
        "group opened",
        "group open",
        "gruppa ochildi",
        "mijoz bilan guruh",
        "client group",
    )
    return any(keyword in lowered for keyword in keywords) or "t.me/" in lowered


def is_finance_approval(text: str) -> bool:
    lowered = (text or "").lower()
    keywords = (
        "tasdiq",
        "tasdiqlandi",
        "confirmed",
        "confirm",
        "ok",
        "okey",
        "tushdi",
        "tushgan",
    )
    return any(keyword in lowered for keyword in keywords)


def is_finance_rejection(text: str) -> bool:
    lowered = (text or "").lower()
    keywords = (
        "rad",
        "reject",
        "rejected",
        "tasdiqlamadi",
        "tasdiqlanmadi",
        "xato",
        "xatolik",
        "tushmadi",
        "bekor",
    )
    return any(keyword in lowered for keyword in keywords)


async def resolve_finance_approver(db) -> Optional[Dict[str, Any]]:
    for role_name in ("finance", "moliya", "accountant", "buxgalter"):
        person = await db.get_user_by_role(role_name)
        if person:
            return person

    owner_id = getattr(settings, "OWNER_ID", None) or getattr(config, "OWNER_ID", None)
    if owner_id:
        return {"user_id": owner_id, "name": "Owner", "username": None}
    return None


async def find_project_for_income(message_text: str) -> Optional[Dict[str, Any]]:
    from src.services.core.airtable_sync import AirtableSync

    sync = AirtableSync()
    projects = await asyncio.to_thread(sync.get_projects)
    if not projects:
        return None

    normalized_text = normalize_income_lookup(message_text)
    best_match = None
    best_score = 0.0

    for project in projects:
        fields = project.get("fields", {})
        project_name = AirtableSync._get_field(fields, "project_name", "") or ""
        normalized_name = normalize_income_lookup(project_name)
        if len(normalized_name) < 4:
            continue

        if normalized_name in normalized_text:
            score = 2.0 + (len(normalized_name) / 1000)
        else:
            tokens = [token for token in normalized_name.split() if len(token) >= 4]
            if not tokens:
                continue
            hits = sum(1 for token in tokens if token in normalized_text)
            score = hits / len(tokens)

        if score > best_score:
            best_score = score
            best_match = {
                "record_id": project.get("id"),
                "project_name": project_name,
                "client_ids": fields.get("Mijoz nomi") or [],
                "seller_ids": fields.get("Sotuvchi") or fields.get("Seller") or [],
                "project_fields": fields,
            }

    return best_match if best_score >= 0.6 else None


INCOME_CAT_NAMING = "recZfiahYoNRbLxrM"
INCOME_CAT_BRANDING = "recGLyiTJBay9T7lt"

ACC_BANK_UZS = "recHVOcCQkisfitiD"
ACC_P2P_UZS = "recNtlN2Sj7LDtkMG"
ACC_NAQD_UZS = "recTZ8GgVFBdZGf8s"
ACC_NAQD_USD = "recseGjV7hF4L1vl7"

# Roʻyxatda yoʻq oy uchun yozuv bogʻlanmasdan yaratiladi, uni Airtable avtomatikasi oyga bogʻlaydi.
PNL_MONTHS = {
    "2026-08": "rec39HclAkO7cg6lt",
    "2026-09": "rececZCdTUNko7Ftc",
    "2026-10": "reciGDbC427qobT65",
    "2026-11": "recPwyeGcWFQSZDZj",
    "2026-12": "recENsluVaOmq8Gbj",
    "2027-01": "recjyEe5ecq7Wxb87",
    "2027-02": "rech48oRxauXObKMQ",
    "2027-03": "rec6QDm0IPWPIrdTr",
    "2027-04": "recdWsNH1J7szYXVO",
    "2027-05": "recHhgTRC0EXhFSJc",
    "2027-06": "recty6vfU8o1AbysJ",
    "2027-07": "recHTO6YkOYwjVvIs",
    "2027-08": "rechqCmwj5x7FwFU8",
    "2027-09": "rec6uGK9BFN11dgta",
    "2027-10": "rec4bBJGhVshPwTfL",
    "2027-11": "recNvhXhmGHDMjhhb",
    "2027-12": "rec2q2ajUcJBIi1Aj",
}


def resolve_income_category(source_text: str, project_name: str = "") -> str:
    combined = f"{source_text} {project_name}".lower()
    if "naming" in combined:
        return INCOME_CAT_NAMING
    return INCOME_CAT_BRANDING


def resolve_income_account(payment_source: Optional[str], currency: str) -> str:
    if payment_source == "Naqd":
        return ACC_NAQD_USD if currency == "USD" else ACC_NAQD_UZS
    if payment_source == "Bank hisobi":
        return ACC_BANK_UZS
    return ACC_P2P_UZS


async def count_income_records_for_project(project_record_id: str) -> int:
    from src.services.core.airtable_sync import AirtableSync

    sync = AirtableSync()
    records = await asyncio.to_thread(sync.get_finance_records)
    count = 0
    for record in records:
        if record.get("_record_type") != "income":
            continue
        fields = record.get("fields", {}) or {}
        project_links = fields.get("Loyiha") or fields.get("Loyiha nomi") or []
        if project_record_id in project_links:
            count += 1
    return count


async def create_income_airtable_record(
    workflow: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    from src.services.core.airtable_sync import AirtableSync
    from src.time_utils import get_local_now

    project_id = workflow.get("project_id")
    if not project_id:
        return None

    project_fields = workflow.get("project_fields") or {}
    amount_value = workflow.get("amount_value")
    if amount_value is None:
        return None

    currency = workflow.get("currency") or "UZS"
    kurs = project_fields.get("Kurs") or 12000
    now = get_local_now()
    now_date = now.strftime("%Y-%m-%d")
    month_code = now.strftime("%Y-%m")

    payment_source = detect_payment_source(workflow.get("source_text", ""))
    account_id = resolve_income_account(payment_source, currency)
    category_id = resolve_income_category(
        workflow.get("source_text", ""), workflow.get("project_name", "")
    )
    pnl_id = PNL_MONTHS.get(month_code)

    trx_title = f"KIRIM-TG-{now.strftime('%Y%m%d%H%M')}-{int(amount_value)}{currency}"
    source_snippet = (workflow.get("source_text") or "").strip()[:100]
    izoh = f"Telegram kirim e'loni ({payment_source or 'noma lum'}). Manba: {source_snippet}"

    fields: Dict[str, Any] = {
        "Tranzaksiya": trx_title,
        "Sana": now_date,
        "Turi": "Kirim",
        "Summa": amount_value,
        "Valyuta": currency,
        "Kurs": kurs,
        "Loyiha": [project_id],
        "Holat": "Tasdiqlangan",
        "Kategoriya": [category_id],
        "Hisob": [account_id],
        "Izoh": izoh,
    }
    if pnl_id:
        from src.services.core.finance.pnl_sync import PNL_LINK_FIELD

        fields[PNL_LINK_FIELD] = [pnl_id]
    if workflow.get("seller_ids"):
        fields["Sotuvchi"] = workflow["seller_ids"]

    sync = AirtableSync(table_name="Tranzaksiyalar")
    return await asyncio.to_thread(sync.create_record, fields)


async def save_income_workflow_state(db, payload: Dict[str, Any]) -> None:
    await db.set_state(
        income_state_key(int(payload["original_message_id"])),
        json.dumps(payload, ensure_ascii=False),
    )
    gate_message_id = payload.get("gate_message_id")
    if gate_message_id:
        await db.set_state(
            income_gate_key(int(gate_message_id)), int(payload["original_message_id"])
        )


async def load_income_workflow_state(
    db, reply_message_id: Optional[int]
) -> Optional[Dict[str, Any]]:
    if not reply_message_id:
        return None

    raw = await db.get_state(income_state_key(int(reply_message_id)))
    if raw:
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return None

    original_id = await db.get_state(income_gate_key(int(reply_message_id)))
    if not original_id:
        return None

    raw = await db.get_state(income_state_key(int(original_id)))
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None
