"""Central Bank of Uzbekistan (CBU) currency exchange rate service."""
from __future__ import annotations

import json
import logging
import urllib.request
from datetime import date, datetime, timedelta
from typing import Optional

logger = logging.getLogger(__name__)

_CBU_USD_URL = "https://cbu.uz/uz/arkhiv-kursov-valyut/json/USD/"
_MAX_RATE_AGE_DAYS = 10  # uzun bayramlarda kurs shuncha kun yangilanmasligi mumkin
_cached_rate: Optional[float] = None


def get_live_usd_rate() -> float:
    """Fetch current official USD/UZS rate from Central Bank of Uzbekistan."""
    global _cached_rate
    try:
        req = urllib.request.Request(
            _CBU_USD_URL,
            headers={"User-Agent": "JonBranding-ERP/2.0"}
        )
        with urllib.request.urlopen(req, timeout=5.0) as resp:  # nosec B310
            data = json.loads(resp.read().decode())
            if data and isinstance(data, list):
                rate_str = data[0].get("Rate")
                if rate_str:
                    rate = float(rate_str)
                    _cached_rate = rate
                    logger.info("[CBU] Live USD rate fetched: %s UZS (%s)", rate, data[0].get("Date"))
                    return rate
    except Exception as exc:
        logger.warning("[CBU] Failed to fetch live rate from CBU: %s", exc)

    # Fallback to cached or standard default
    return _cached_rate or 11850.0


def usd_rate_on(day: str) -> Optional[float]:
    """Toʻlov kunidagi (ISO) rasmiy kurs. Dam olish kuni CBU oxirgi eʼlon qilinganini beradi.
    Olinmasa None: zaxira yoki boshqa davr kursi yozilmaydi."""
    try:
        wanted = date.fromisoformat(day)
        req = urllib.request.Request(f"{_CBU_USD_URL}{wanted.isoformat()}/", headers={"User-Agent": "JonBranding-ERP/2.0"})
        with urllib.request.urlopen(req, timeout=5.0) as resp:  # nosec B310
            row = json.loads(resp.read().decode())[0]
        published = datetime.strptime(row["Date"], "%d.%m.%Y").date()
        rate = float(row["Rate"])
    except Exception as exc:
        logger.warning("[CBU] No USD rate for %s: %s", day, type(exc).__name__)
        return None
    return rate if rate > 0 and timedelta(0) <= wanted - published <= timedelta(days=_MAX_RATE_AGE_DAYS) else None
