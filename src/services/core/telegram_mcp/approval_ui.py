from __future__ import annotations

import html
import json
from typing import Any

from .batch import BATCH_TOOL
from .models import PendingOperation
from .policy import TEAM_AUTO_TOOLS


SENSITIVE_KEYS = frozenset(
    {
        "api_hash",
        "authorization",
        "bot_token",
        "password",
        "secret",
        "session",
        "session_string",
        "token",
    }
)


def _redacted(value: Any, key: str = "") -> Any:
    if key.lower() in SENSITIVE_KEYS:
        return "[REDACTED]"
    if isinstance(value, dict):
        return {str(k): _redacted(v, str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [_redacted(item) for item in value[:20]]
    if isinstance(value, str):
        return value[:200]
    return value


BATCH_LINE = 260


def safe_arguments_preview(arguments: dict[str, Any]) -> str:
    return json.dumps(
        _redacted(arguments), ensure_ascii=False, sort_keys=True, indent=2
    )[:900]


def fits_batch_line(arguments: dict[str, Any]) -> bool:
    """Karta amalni toʻliq koʻrsata oladimi (kesilmasdan)?"""
    return _redacted(arguments) == arguments and len(json.dumps(arguments, ensure_ascii=False)) <= BATCH_LINE


def batch_actions_preview(arguments: dict[str, Any], budget: int = 3000) -> str:
    """Every queued action on its own line, so the owner sees the whole batch."""
    lines: list[str] = []
    used = 0
    actions = arguments.get("actions") or []
    for index, action in enumerate(actions, 1):
        # Kimga ketishi doim birinchi koʻrinadi, uzun matn uni kesib qoʻymaydi.
        fields = _redacted(action.get("arguments") or {})
        order = sorted(fields, key=lambda k: (k not in ("chat_id", "to_chat_id"), k not in ("file_path", "file_paths"), k))
        args = json.dumps({k: fields[k] for k in order}, ensure_ascii=False)
        line = f"{index}. {action.get('tool', '?')} {args[:BATCH_LINE]}"
        used += len(line) + 1
        if used > budget:
            lines.append(f"... yana {len(actions) - index + 1} ta amal koʻrsatilmadi")
            break
        lines.append(line)
    return "\n".join(lines)


_RISK_TITLES = {
    "destructive": "⚠️ <b>O‘CHIRISH/BLOKLASH AMALI</b>\n",
    "contact": "📇 <b>KONTAKT QOʻSHISH</b>\n",
}
_GENERIC_TITLE = "✍️ <b>Telegram o‘zgarishi tasdiq kutmoqda</b>\n"
# Sarlavha amalning haqiqiy turini aytsin: upstream "destructive" deb belgilagan
# har bir amal ham oʻchirish/bloklash emas (masalan fayl yuklab olish).
_REMOVAL_PREFIXES = (
    "ban", "block", "delete", "discard", "kick", "leave", "remove", "revoke", "unpin",
)
_NAME_TITLES = (
    ("download_", "📥 <b>FAYLNI YUKLAB OLISH</b>\n"),
    ("upload_", "📤 <b>FAYLNI YUKLASH</b>\n"),
    ("send_", "✉️ <b>XABAR YUBORISH UCHUN TASDIQ</b>\n"),
    ("reply_", "✉️ <b>XABAR YUBORISH UCHUN TASDIQ</b>\n"),
    ("forward_", "↪️ <b>XABARNI UZATISH UCHUN TASDIQ</b>\n"),
    ("edit_admin", "🔐 <b>HUQUQ YOKI HISOB SOZLAMASI</b>\n"),
    ("promote", "🔐 <b>HUQUQ YOKI HISOB SOZLAMASI</b>\n"),
    ("demote", "🔐 <b>HUQUQ YOKI HISOB SOZLAMASI</b>\n"),
    ("set_privacy", "🔐 <b>HUQUQ YOKI HISOB SOZLAMASI</b>\n"),
    ("set_profile", "🔐 <b>HUQUQ YOKI HISOB SOZLAMASI</b>\n"),
    ("update_profile", "🔐 <b>HUQUQ YOKI HISOB SOZLAMASI</b>\n"),
    ("edit_", "✏️ <b>TAHRIRLASH UCHUN TASDIQ</b>\n"),
)


def _card_title(tool_name: str, risk: str) -> str:
    name = (tool_name or "").strip().lower()
    if name.startswith(_REMOVAL_PREFIXES):
        return _RISK_TITLES["destructive"]
    for prefix, title in _NAME_TITLES:
        if name.startswith(prefix):
            return title
    if risk == "contact":
        return _RISK_TITLES["contact"]
    if risk == "destructive":
        return "⚠️ <b>Telegram o‘zgarishi tasdiq kutmoqda</b>\n"
    return _GENERIC_TITLE


def _record_count(tool_name: str, arguments: dict[str, Any]) -> int:
    for key in ("contacts", "message_ids", "ids", "chats"):
        value = arguments.get(key)
        if isinstance(value, list):
            return len(value)
    return 1


def _to_team(tool_name: str, arguments: dict[str, Any]) -> bool:
    from .policy import team_chats, team_target

    target = team_target(tool_name, arguments)
    try:
        return target is not None and target in team_chats()
    except Exception:
        return False


MEDIA_TITLES = {
    "send_file": "📎 <b>FAYL YUBORILDI</b>", "send_album": "🖼 <b>ALBOM YUBORILDI</b>",
    "send_voice": "🎙 <b>OVOZLI XABAR YUBORILDI</b>", "send_video_note": "⏺ <b>AYLANA VIDEO YUBORILDI</b>",
    "send_sticker": "😀 <b>STIKER YUBORILDI</b>", "send_gif": "🎞 <b>GIF YUBORILDI</b>",
}


def build_auto_notice(tool_name: str, arguments: dict[str, Any], requester: str, ok: bool) -> str:
    """Tasdiqsiz bajarilgan amal haqida egaga xabarnoma (tugmasiz): qaysi amal, qachon, nechta yozuv."""
    from datetime import datetime, timedelta, timezone

    when = datetime.now(timezone(timedelta(hours=5))).strftime("%d.%m.%Y %H:%M")
    if tool_name in ("add_contact", "import_contacts"):
        title = "📇 <b>KONTAKT QOʻSHISH</b>"
    elif tool_name in TEAM_AUTO_TOOLS and _to_team(tool_name, arguments):
        title = "👥 <b>JAMOAGA XABAR</b>"
    elif tool_name in TEAM_AUTO_TOOLS:
        title = "✉️ <b>XABAR YUBORILDI</b>"
    elif tool_name in MEDIA_TITLES:
        title = MEDIA_TITLES[tool_name]
    else:
        title = "⚙️ <b>AVTOMATIK AMAL</b>"
    status = "✅ Bajarildi (tasdiq soʻralmadi)" if ok else "❌ Bajarilmadi"
    return (
        f"{title}\n"
        f"{status}\n\n"
        f"<b>Amal:</b> <code>{html.escape(tool_name)}</code>\n"
        f"<b>Vaqt:</b> {when} (Toshkent)\n"
        f"<b>Yozuvlar soni:</b> {_record_count(tool_name, arguments)}\n"
        f"<b>Soʻrovchi:</b> {html.escape(requester)}\n\n"
        f"<pre>{html.escape(safe_arguments_preview(arguments))}</pre>"
    )


def build_approval_card(operation: PendingOperation) -> tuple[str, dict[str, Any]]:
    if operation.tool_name == BATCH_TOOL:
        count = len(operation.arguments.get("actions") or [])
        body = (
            f"📦 <b>Paket tasdiq: {count} ta amal</b>\n\n"
            f"<b>Soʻrovchi:</b> {html.escape(operation.requester)}\n"
            f"<b>Muddati:</b> {operation.expires_at.isoformat()}\n\n"
            f"<pre>{html.escape(batch_actions_preview(operation.arguments))}</pre>"
        )
        return body, _approval_keyboard(operation)
    warning = _card_title(operation.tool_name, operation.risk)
    text = (
        f"{warning}\n"
        f"<b>Amal:</b> <code>{html.escape(operation.tool_name)}</code>\n"
        f"<b>So‘rovchi:</b> {html.escape(operation.requester)}\n"
        f"<b>Muddati:</b> {operation.expires_at.isoformat()}\n\n"
        f"<pre>{html.escape(safe_arguments_preview(operation.arguments))}</pre>"
    )
    return text, _approval_keyboard(operation)


def _approval_keyboard(operation: PendingOperation) -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [
                {
                    "text": "✅ Tasdiqlash",
                    "callback_data": f"mcp:approve:{operation.id}",
                },
                {
                    "text": "❌ Bekor qilish",
                    "callback_data": f"mcp:cancel:{operation.id}",
                },
            ]
        ]
    }


class TelegramApprovalNotifier:
    def __init__(self, bot_token: str, owner_id: int):
        if not bot_token or not owner_id:
            raise ValueError("BOT_TOKEN and OWNER_ID are required for MCP approvals")
        self.bot_token = bot_token
        self.owner_id = int(owner_id)

    async def notify(self, operation: PendingOperation) -> None:
        text, keyboard = build_approval_card(operation)
        await self._send(text, keyboard)

    async def notify_done(
        self, tool_name: str, arguments: dict[str, Any], requester: str, ok: bool
    ) -> None:
        """Tasdiqsiz amal bajarilgach — faqat xabarnoma, tasdiqlash tugmasi yoʻq."""
        text = build_auto_notice(tool_name, arguments, requester, ok)
        if not ok:
            from src.services.core.oisha_mood import SAD, send_with_mood

            if await send_with_mood(SAD, self.owner_id, text):
                return
        await self._send(text, None)

    async def _send(self, text: str, keyboard: dict[str, Any] | None) -> None:
        import httpx

        payload: dict[str, Any] = {
            "chat_id": self.owner_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if keyboard is not None:
            payload["reply_markup"] = keyboard
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(url, json=payload)
            response.raise_for_status()
