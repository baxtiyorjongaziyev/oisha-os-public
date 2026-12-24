"""Airtableʼdagi eski cheklarni Oisha qanday oʻqishini tekshiradi: faqat oʻqish.

Repo ochiq, shu sabab chiqishda faqat "mos" yoki "mos emas" boʻladi: summa, sana, ism va yozuv IDʼsi yozilmaydi.
Airtableʼga yozilmaydi, hech kimga xabar yuborilmaydi. Chekni egasi rozi boʻlgan modellar navbat bilan oʻqiydi
(2026-12-23: ChatGPT, Claude, Gemini); `--reader` bilan bittasini alohida tekshirsa ham boʻladi.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import shlex
import subprocess
import sys
from datetime import date
from typing import Any, Dict, List, Optional

LIMIT = 14
ROUTE_KEYS = ("OISHA_ASTRA_BACKGROUND", "OISHA_SUBSCRIPTION_ONLY", "OISHA_AI_LEDGER", "ANTHROPIC_API_KEY")
UNITS = ("oisha.service", "oisha-os.service")


def verdict(ok: bool) -> str:
    return "mos" if ok else "mos emas"


def service_env(text: str) -> Dict[str, str]:
    """`systemctl show -p Environment` javobidan faqat modellarga kerakli kalitlar. Qiymati hech qayerga chiqarilmaydi."""
    pairs = (item.split("=", 1) for item in shlex.split(text) if "=" in item)
    return {key: value for key, value in pairs if key in ROUTE_KEYS}


def load_service_env() -> None:
    for unit in UNITS:
        shown = subprocess.run(["systemctl", "show", unit, "-p", "Environment", "--value"],
                               capture_output=True, text=True, timeout=15, check=False)
        os.environ.update(service_env(shown.stdout))


def pick(rows: List[Dict[str, Any]], date_field: str, file_field: str) -> List[Dict[str, Any]]:
    """Bitta faylli eng yangi yozuvlar; tartib doim bir xil, natijani raqami boʻyicha topsa boʻladi."""
    single = [row for row in rows if len(row["fields"].get(file_field) or []) == 1 and row["fields"].get(date_field)]
    return sorted(single, key=lambda row: (row["fields"][date_field], row["id"]), reverse=True)[:LIMIT]


def compare(receipt: Optional[Dict[str, Any]], kind: str, amount: float, paid_on: str, account: str,
            today: date) -> Dict[str, bool]:
    from src.services.core.finance.payment_card import ACCOUNTS
    from src.services.core.finance.receipts import draft as drafts

    if not receipt or not receipt.get("is_receipt"):
        return {"chek deb tanildi": False}
    draft = drafts.build(kind, "", receipt, today)
    total, day = draft["amount"] or 0.0, draft["date"]
    gap = abs((date.fromisoformat(day) - date.fromisoformat(paid_on[:10])).days) if day else None
    known = [ACCOUNTS[key][1] for key in draft["accounts"]]
    result = {
        "chek deb tanildi": True,
        "chek soʻmda": str(receipt.get("currency") or "UZS").upper() == "UZS",
        "summa oʻqildi": bool(draft["amount"]),
        "sana oʻqildi": bool(day),
        "summa": abs(total - amount) < 1,
        "komissiyasiz summa": abs(total - draft["commission"] - amount) < 1,
        "sana": gap == 0,
        "sana bir kun farq bilan": gap is not None and gap <= 1,
    }
    if kind == drafts.OUT:  # kirimda hisob chekdan emas, izohdan olinadi
        seen = drafts.account_in(receipt.get("bank"))
        result.update({"hisob oʻqildi": bool(seen), "hisob": known[0] == account})
    return result


async def _check(row: Dict[str, Any], ids: Dict[str, str], today: date, names: List[str]) -> tuple[str, Dict[str, bool]]:
    import httpx

    from src.services.core.finance.receipts import reader

    fields = row["fields"]
    file = fields[ids["file"]][0]
    async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as client:
        resp = await client.get(file["url"])
    resp.raise_for_status()
    receipt = await reader.read_receipt(resp.content, str(file.get("type") or "image/jpeg"), expected=True, names=names)
    account = (fields.get(ids["account"]) or [""])[0]
    result = compare(receipt, fields.get(ids["kind"]) or "", float(fields.get(ids["amount"]) or 0),
                     fields[ids["date"]], account, today)
    return (receipt or {}).get("reader", "hech kim"), result


async def chatgpt_state() -> str:
    """ready, limit, billing yoki unverified. Hisob maʼlumoti chiqarilmaydi."""
    from src.services.utils import astra_background, subscription_policy

    try:
        return await subscription_policy.probe(astra_background.CLI)
    except Exception as exc:  # noqa: BLE001 - faqat xato turi kerak
        return type(exc).__name__


async def gemini_state() -> str:
    """Har model uchun HTTP holati. Faqat bitta soʻz yuboriladi, chek yuborilmaydi."""
    import httpx

    from src.services.utils.gemini_failover.models import DEFAULT_FALLBACK_MODELS
    from src.settings import settings

    key, states = settings.GEMINI_API_KEY.get_secret_value(), []
    if not key:
        return "kalit yoʻq"
    body = {"contents": [{"role": "user", "parts": [{"text": "Salom"}]}]}
    async with httpx.AsyncClient(timeout=20) as client:
        for model in dict.fromkeys((settings.GEMINI_VISION_MODEL, *DEFAULT_FALLBACK_MODELS)):
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            try:
                states.append(str((await client.post(url, json=body, headers={"x-goog-api-key": key})).status_code))
            except httpx.HTTPError as exc:
                states.append(type(exc).__name__)
    return ", ".join(states)


async def run(names: List[str]) -> None:
    from src.services.core.crm.airtable_payment_sync import TX_DATE, _airtable_list
    from src.services.core.finance import payment_record as pr
    from src.services.core.finance.receipts.ledger import TX_FILE
    from src.time_utils import get_local_now

    ids = {"date": TX_DATE, "file": TX_FILE, "kind": pr.TX_TYPE, "amount": pr.TX_AMOUNT, "account": pr.TX_ACCOUNT}
    if "chatgpt" in names:
        print(f"ChatGPT holati: {await chatgpt_state()}", flush=True)
    if "gemini" in names:
        print(f"Gemini holati: {await gemini_state()}", flush=True)
    rows = pick(await _airtable_list(pr.TX_TABLE, [("fields[]", field) for field in ids.values()]), TX_DATE, TX_FILE)
    for index, row in enumerate(rows, 1):
        try:
            who, result = await _check(row, ids, get_local_now().date(), names)
        except Exception:  # noqa: BLE001 - xato matnida havola yoki kalit boʻlishi mumkin, chiqarilmaydi
            print(f"{index}. fayl ochildi: {verdict(False)}", flush=True)
            continue
        print(f"{index}. {who}: " + ", ".join(f"{name}: {verdict(ok)}" for name, ok in result.items()), flush=True)


def main() -> int:
    from dotenv import load_dotenv

    parser = argparse.ArgumentParser()
    parser.add_argument("--env", required=True)
    parser.add_argument("--reader", choices=("all", "chatgpt", "claude", "gemini"), default="all")
    args = parser.parse_args()
    load_dotenv(args.env, override=True)
    load_service_env()
    logging.disable(logging.CRITICAL)
    try:
        asyncio.run(run(["chatgpt", "claude", "gemini"] if args.reader == "all" else [args.reader]))
    except Exception:  # noqa: BLE001 - sabab ochiq jurnalga chiqmaydi
        print("tekshiruv oxiriga yetdi: mos emas")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
