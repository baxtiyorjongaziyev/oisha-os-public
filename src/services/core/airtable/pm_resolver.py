"""
Project Manager (PM) and team member name/handle resolver mixin.
"""
from __future__ import annotations

import ast
import logging
import re
from typing import Any, Dict, List
from src.private_identity import real_text
from src.services.core.airtable.constants import FIELD_MAP

logger = logging.getLogger("AirtableSync")

_PM_NAME_DATA: Dict[str, Dict[str, str]] = {
    "recoKLD3kbbVnDW2s": {"name": real_text("Lambdajon Lambdayorov"), "role": "PM", "handle": real_text("@Lambdajon_JonBranding")},
    "recPi9SROzJNK8SX7": {"name": real_text("Kappanboy Gaziyev"), "role": "PM", "handle": real_text("@jb_loyiha")},
    "recl47X6x0IQpPyuf": {"name": real_text("Epsinora"), "role": "PM", "handle": real_text("@jb_loyiha")},
    "reccXjZIGIcRezKgB": {"name": "Baxtiyorjon Gaziyev", "role": "Owner", "handle": "@Baxtiyorjon_Gaziyev"},
    "recQr0v0WoemFL2j4": {"name": real_text("Iotabek Iotayev"), "role": "Dizayner", "handle": real_text("@iotabek_dizayn")},
}

_NAME_TO_HANDLE: Dict[str, str] = {
    real_text("lambdajon"): real_text("@Lambdajon_JonBranding"),
    real_text("lambdajon lambdayorov"): real_text("@Lambdajon_JonBranding"),
    real_text("lambdajon aka"): real_text("@Lambdajon_JonBranding"),
    real_text("kappanboy"): real_text("@jb_loyiha"),
    real_text("kappanboy gaziyev"): real_text("@jb_loyiha"),
    real_text("epsinora"): real_text("@jb_loyiha"),
    real_text("epsinora opa"): real_text("@jb_loyiha"),
    "baxtiyorjon": "@Baxtiyorjon_Gaziyev",
    "baxtiyorjon gaziyev": "@Baxtiyorjon_Gaziyev",
    real_text("iotabek"): real_text("@iotabek_dizayn"),
    real_text("iotabek iotayev"): real_text("@iotabek_dizayn"),
}


def _extract_items(val: Any) -> List[str]:
    if not val:
        return []
    if isinstance(val, list):
        items = []
        for item in val:
            items.extend(_extract_items(item))
        return [str(i).strip() for i in items if i]
    text = str(val).strip()
    if text.startswith("[") and text.endswith("]"):
        try:
            parsed = ast.literal_eval(text)
            return _extract_items(parsed)
        except Exception:
            pass
    parts = re.split(r"[,;]\s*", text)
    return [p.strip() for p in parts if p.strip()]


class PMResolverMixin:
    """Handles parsing and normalizing PM names and handles from Airtable fields."""

    @staticmethod
    def _get_field(fields: dict, key: str, default=None):
        """Get field value by trying multiple possible field names."""
        if not isinstance(fields, dict):
            return default
        for name in FIELD_MAP.get(key, [key]):
            val = fields.get(name)
            if val is not None and str(val).strip() not in ("", "[]", "None", "null", "Noma'lum"):
                return val
        if key == "project_name":
            for k, v in fields.items():
                if any(sub in k.lower() for sub in ["nom", "name", "loyiha", "client", "mijoz", "title"]):
                    if v is not None and str(v).strip() not in ("", "[]", "None", "null", "Noma'lum"):
                        return v
            return fields.get("Loyiha ID") or fields.get("AmoCRM_ID") or default
        if key == "manager":
            for k, v in fields.items():
                if any(sub in k.lower() for sub in ["pm", "mas'ul", "masul", "manager", "responsib", "dizayn", "design"]):
                    if v is not None and str(v).strip() not in ("", "[]", "None", "null"):
                        return v
        return default

    @classmethod
    def resolve_pm_name(cls, pm_value: Any, include_role: bool = False) -> str:
        """
        Maps Airtable PM field values (names or Record IDs) to display names.
        """
        if not pm_value:
            return "Mas'ul belgilanmagan"

        items = _extract_items(pm_value)
        if not items:
            return "Mas'ul belgilanmagan"

        results = []
        for item in items:
            clean = str(item).strip().strip("'\"")
            if clean in _PM_NAME_DATA:
                info = _PM_NAME_DATA[clean]
                if include_role and info.get("role"):
                    results.append(f"{info['name']} ({info['role']})")
                else:
                    results.append(info["name"])
            elif clean.lower() in _NAME_TO_HANDLE:
                results.append(clean)
            elif clean.startswith("rec") and len(clean) == 17:
                results.append("PM")
            else:
                results.append(clean)

        return ", ".join(results) if results else "Mas'ul belgilanmagan"

    @classmethod
    def resolve_pm_handle(cls, pm_value: Any) -> str:
        """
        Maps Airtable PM field values (names or Record IDs) to Telegram handles.
        """
        if not pm_value:
            return real_text("@Lambdajon_JonBranding")

        items = _extract_items(pm_value)
        if not items:
            return real_text("@Lambdajon_JonBranding")

        results = []
        for item in items:
            clean = str(item).strip().strip("'\"")
            if clean in _PM_NAME_DATA:
                results.append(_PM_NAME_DATA[clean]["handle"])
            elif clean.lower() in _NAME_TO_HANDLE:
                results.append(_NAME_TO_HANDLE[clean.lower()])
            elif clean.startswith("rec") and len(clean) == 17:
                results.append(real_text("@Lambdajon_JonBranding"))
            elif clean.startswith("@"):
                results.append(clean)
            else:
                results.append(f"@{clean}")

        return ", ".join(results) if results else real_text("@Lambdajon_JonBranding")
