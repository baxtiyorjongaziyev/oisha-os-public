"""Moizvonkiga kechikib kelgan qoʻngʻiroqlar (soatlik "Sotuv nazorati" uchun).

Telefon ilovasi fonda toʻxtab qolsa, qoʻngʻiroqlar serverga bir necha soat keyin toʻplam boʻlib
keladi (2026-12-26: 10:34 dagi qoʻngʻiroq 12:09 da keldi). Shu sabab hisobot vaqtida roʻyxat
boʻsh boʻlishi "0 ta qoʻngʻiroq" isboti emas.

Holat fayli shu kuni hisobotga kirgan qoʻngʻiroqlar kalitini saqlaydi. Oldingi hisobot vaqtidan
avval qilingan, lekin oʻsha hisobotda boʻlmagan qoʻngʻiroq kechikkan hisoblanadi. Fayl
oʻqilmasa yoki yozilmasa, hisobot ishlayveradi, faqat kechikish koʻrsatilmaydi.
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, FrozenSet, Iterable, List, Optional

logger = logging.getLogger(__name__)

STATE_FILE = "data/shared/hourly_calls_seen.json"


@dataclass(frozen=True)
class Seen:
    """Bugungi oldingi hisobot: qaysi vaqtgacha hisoblangan va qaysi qoʻngʻiroqlar kirgan."""

    until: int
    keys: FrozenSet[str]


def call_key(call: Dict[str, Any]) -> str:
    return str(call.get("id") or call.get("call_id") or (
        call.get("user_account"), call.get("start_time"), call.get("client_number"), call.get("direction")))


def late_calls(calls: Iterable[Dict[str, Any]], seen: Optional[Seen]) -> List[Dict[str, Any]]:
    """Oldingi hisobotda boʻlishi kerak edi, lekin faqat hozir kelgan qoʻngʻiroqlar."""
    if seen is None:
        return []
    late = [c for c in calls if int(c.get("start_time") or 0) < seen.until and call_key(c) not in seen.keys]
    return sorted(late, key=lambda c: int(c.get("start_time") or 0))


def load_seen(day: str, path: str = STATE_FILE) -> Optional[Seen]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if data["day"] != day:
            return None
        return Seen(int(data["until"]), frozenset(str(k) for k in data["keys"]))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.warning("[CALL-ARRIVAL] holat oʻqilmadi: %s", type(exc).__name__)
        return None


def save_seen(day: str, until: int, calls: Iterable[Dict[str, Any]], path: str = STATE_FILE) -> bool:
    target = Path(path)
    temp = target.with_suffix(".tmp")
    try:
        temp.write_text(json.dumps({"day": day, "until": until, "keys": sorted({call_key(c) for c in calls})}),
                        encoding="utf-8")
        os.replace(temp, target)
        return True
    except OSError as exc:
        logger.warning("[CALL-ARRIVAL] holat yozilmadi: %s", type(exc).__name__)
        return False
