"""Tarqatish qoidalari: post turi, guruhlar rejasi va tasdiq kartasi. Tarmoqsiz."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any
from src.private_identity import real_id

logger = logging.getLogger("Tarqatish")

# Haqiqiy guruhlar roʻyxati repoda yoʻq; namuna: config/tarqatish_qoidalari.example.json
QOIDA_FAYL = Path(
    os.getenv("TARQATISH_QOIDALARI_FILE", "").strip()
    or Path(__file__).resolve().parents[4] / "data" / "tarqatish_qoidalari.json"
)
SHAXSIY_KANAL = real_id(-1009000001017)  # @baxtiyorgaziyev
AGENTLIK_KANALI = real_id(-1009000001018)  # @JonBranding
KANALLAR = {SHAXSIY_KANAL: "baxtiyorgaziyev", AGENTLIK_KANALI: "JonBranding"}
TURLAR = ("video", "keys", "matn", "shaxsiy")
KUTISH_DAQIQA = 5  # xato postni toʻxtatish uchun; tasdiq kutilmaydi


def qoidalar(fayl: Path = QOIDA_FAYL) -> dict[str, Any]:
    if not fayl.is_file():
        logger.error("[TARQATISH] %s topilmadi: hech qayerga yuborilmaydi", fayl)
        return {"guruhlar": {}, "turlar": {t: {"toplam": []} for t in TURLAR}, "cheklov": {"kuniga_tolqin": 1}}
    q = json.loads(fayl.read_text(encoding="utf-8"))
    ids = [g[0] for toplam in q["guruhlar"].values() for g in toplam]
    if len(ids) != len(set(ids)):
        raise ValueError("Qoidalarda guruh takrorlangan")
    return q


def reja(tur: str, q: dict[str, Any]) -> list[tuple[int, int | None, str]]:
    """Tur uchun (guruh ID, topic ID yoki None, nom) roʻyxati."""
    return [tuple(g) for t in q["turlar"][tur]["toplam"] for g in q["guruhlar"][t]]


def turi(kanal: int, messages: list[Any]) -> str:
    """Post turini taxmin qiladi; egasi kartadagi tugma bilan oʻzgartira oladi."""
    if any(getattr(m, "video_note", None) for m in messages):
        return "shaxsiy"
    if not any((m.message or "").strip() for m in messages):
        return "shaxsiy"
    if any(getattr(m, "video", None) and not getattr(m, "gif", None) for m in messages):
        return "video"
    has_media = any(getattr(m, "photo", None) or getattr(m, "document", None) for m in messages)
    return "keys" if kanal == AGENTLIK_KANALI and has_media else "matn"


def kalit(kanal: int, msg_id: int) -> str:
    return f"tarqatish:{kanal}:{msg_id}"


def karta(
    kanal: int, msg_id: int, tur: str, q: dict[str, Any], rad: str | None = None,
) -> tuple[str, list]:
    """Egasiga yuboriladigan matn va tugmalar: qatorlar roʻyxati (yozuv, callback_data)."""
    guruhlar = reja(tur, q)
    qatorlar = [
        f"Yangi post: https://t.me/{KANALLAR[kanal]}/{msg_id}",
        f"Turi: {tur}. Guruhlar: {len(guruhlar)}",
        "",
    ]
    qatorlar += [f"• {nom} (topic {topic or 'yoʻq'})" for _, topic, nom in guruhlar]
    if guruhlar and rad is not None:
        qatorlar.append(f"\nAvtomatik yuborilmaydi: {rad}\nKerak boʻlsa tugma bilan yuboring.")
    elif guruhlar:
        qatorlar.append(f"\n{KUTISH_DAQIQA} daqiqadan keyin oʻzi yuboriladi.")
    else:
        qatorlar.append("Hech qayerga yuborilmaydi.")

    def data(amal: str) -> str:
        return f"tarq:{amal}:{kanal}:{msg_id}"

    tugmalar = []
    if guruhlar:
        tugmalar.append([(f"▶️ Hozir ({len(guruhlar)})", data("ok")), ("✖️ Toʻxtatish", data("no"))])
    tugmalar.append([(t, data(t)) for t in TURLAR if t != tur])
    return "\n".join(qatorlar), tugmalar
