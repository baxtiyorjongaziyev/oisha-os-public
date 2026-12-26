"""Upstream javobi haqiqatan muvaffaqiyatmi?

``telegram-mcp`` vositalari xatoni oddiy matn qilib qaytaradi (``isError`` yoʻq), shu
sabab bajarilmagan amal egaga "Bajarildi" deb koʻrsatilgan edi. Mediani yuboruvchi
yangi vositalar xatoda istisno beradi, qolganlari matnidan aniqlanadi.
"""
from __future__ import annotations

import json
import re
from typing import Any

_FAILURE = re.compile(
    r"^(?:An error occurred|Error\b|Invalid |Cannot |Could not |Failed |Download failed|File not found|"
    r"File is |File extension |Path is |Directory not |Contact not added|Button not found|Bot with username |"
    r"Page out of range|Message with ID \d+ not found|Provide |The invite hash |The specified |"
    r"ID \S+ is not a |Folder ID \S+ not found|All folder IDs must |Selected button |"
    r"[\w ]+ (?:is disabled|must be|must contain|must have|out of range)\b)")
_PREFIX = re.compile(r"^Error executing tool \w+: ")
_SAFE_KEYS = ("ok", "kind", "message_id", "message_ids", "story_id", "photo_id", "file_path", "size", "scheduled",
              "value")


def _texts(result: Any) -> list[str]:
    if isinstance(result, str):
        return [result]
    if isinstance(result, dict):
        return [t for item in result.get("results") or [] for t in _texts(item)]
    return [str(b.text) for b in getattr(result, "content", None) or [] if getattr(b, "text", None)]


def failure(result: Any) -> str | None:
    """Xato matni yoki None. Paketda birinchi xato qaytadi."""
    if isinstance(result, dict) and isinstance(result.get("results"), list):
        for number, item in enumerate(result["results"], 1):
            if reason := failure(item):
                return f"{number}-amal: {reason}"
        return None
    texts = _texts(result)
    if bool(getattr(result, "isError", False)):
        return (_PREFIX.sub("", texts[0]) if texts else "nomaʼlum xato")[:300]
    if len(texts) == 1 and _FAILURE.match(texts[0].strip()):
        return texts[0].strip()[:300]
    return None


def receipt(result: Any) -> list[dict[str, Any]]:
    """Yuborilganning raqami va turi. Xabar matni hech qachon kirmaydi."""
    found = []
    for text in _texts(result):
        try:
            data = json.loads(text)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("ok") is True:
            found.append({k: data[k] for k in _SAFE_KEYS if k in data and k != "ok"})
    return found
