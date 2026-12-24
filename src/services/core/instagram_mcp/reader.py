"""Instagram maʼlumotlarini Oishaning mavjud Meta kaliti bilan oʻqiydi. Hech narsa yozmaydi."""
from __future__ import annotations

import re
import time
from typing import Any

from src.services.core.instagram.graph_client import InstagramGraphClient

ACCOUNT_METRICS = "reach,views,accounts_engaged,total_interactions,likes,comments,shares,saves"
MEDIA_METRICS = "reach,views,likes,comments,shares,saved,total_interactions"
COMMENT_FIELDS = "id,text,username,timestamp,like_count,replies.limit(10){id,text,username,timestamp}"
_ID = re.compile(r"\d{5,30}")
_CURSOR = re.compile(r"[\w=+/.\-]{0,600}")


def _refuse(reason: str) -> dict[str, Any]:
    return {"ok": False, "error": reason}


def _page(payload: dict[str, Any]) -> dict[str, Any]:
    """Sahifa havolalarida Meta kaliti boʻladi: faqat kursor qaytadi."""
    if not payload.get("ok"):
        return payload
    paging = payload.get("paging") or {}
    after = (paging.get("cursors") or {}).get("after") if paging.get("next") else ""
    return {"ok": True, "data": payload.get("data") or [], "next": after or ""}


def _metrics(payload: dict[str, Any]) -> dict[str, Any]:
    if not payload.get("ok"):
        return payload
    out = {}
    for row in payload.get("data") or []:
        values = row.get("values") or [{}]
        out[row.get("name")] = (row.get("total_value") or values[-1]).get("value")
    return {"ok": True, "metrics": out}


class InstagramReader:
    def __init__(self, client: Any | None = None) -> None:
        self.client = client or InstagramGraphClient()

    def profile(self) -> dict[str, Any]:
        return self.client.get_profile()

    def posts(self, limit: int = 10, after: str = "") -> dict[str, Any]:
        if not _CURSOR.fullmatch(after):
            return _refuse("invalid cursor")
        return _page(self.client.list_media(limit, after))

    def post_insights(self, media_id: str) -> dict[str, Any]:
        if not _ID.fullmatch(media_id):
            return _refuse("invalid media_id")
        return _metrics(self.client._get_json(f"{media_id}/insights", params={"metric": MEDIA_METRICS}))

    def comments(self, media_id: str, limit: int = 25, after: str = "") -> dict[str, Any]:
        if not _ID.fullmatch(media_id) or not _CURSOR.fullmatch(after):
            return _refuse("invalid media_id or cursor")
        params = {"fields": COMMENT_FIELDS, "limit": max(1, min(int(limit), 50)), **({"after": after} if after else {})}
        payload = _page(self.client._get_json(f"{media_id}/comments", params=params))
        for row in payload.get("data") or []:  # ichki sahifa havolasida ham kalit bor
            row["replies"] = (row.get("replies") or {}).get("data") or []
        return payload

    def account_insights(self, days: int = 7) -> dict[str, Any]:
        days = max(1, min(int(days), 30))
        until = int(time.time())
        result = _metrics(self.client._get_json(
            f"{self.client.instagram_account_id}/insights",
            params={"metric": ACCOUNT_METRICS, "period": "day", "metric_type": "total_value",
                    "since": until - days * 86400, "until": until}))
        return {**result, "days": days} if result.get("ok") else result
