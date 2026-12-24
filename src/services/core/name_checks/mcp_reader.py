"""Serverdagi Telegram MCP (egasining ulangan akkaunti) orqali faqat oʻqish.

Oisha userboti ulanmagan boʻlsa (`userbot_unauthorized`), nom tekshiruvi roʻyxati va
#tekshiruv eslatmasi Telegram tarixini shu yerdan oʻqiydi. Collector kutgan Telethon
usullarining kichik qismini beradi: `iter_messages` va `iter_dialogs`.
Faqat oʻqish asboblari chaqiriladi (READ_TOOLS); rasm uchun `tekshiruv_photo`.
"""
from __future__ import annotations

import base64
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, AsyncIterator, Dict, List, Optional
from src.private_identity import real_text

logger = logging.getLogger("NameCheckMcpReader")

READ_TOOLS = frozenset({"get_history", "search_messages", "list_chats", "list_messages", "get_common_chats"})
_COMMON_CHAT_RE = re.compile(r"^Chat ID:\s*(-?\d+),\s*Title:\s*(.*?),\s*Type:[^,]*(?:,.*)?$")
FROM_USER_SCAN_LIMIT = 8000  # 30 kunlik Sotuv guruhi (~3–4 ming xabar) toʻliq sigʻadi
_EMPTY_PREFIXES = ("No messages found",)
_PDF_SUFFIX = ".pdf"


@dataclass
class McpMessage:
    id: int
    date: datetime
    message: str
    sender_id: Optional[int]
    reply_to: Any
    document: Any
    file: Any
    username: Optional[str] = None
    first_name: Optional[str] = None
    grouped_id: Optional[int] = None
    photo: bool = False
    voice: bool = False


def _parse_date(raw: Any) -> datetime:
    try:
        value = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return datetime.fromtimestamp(0, tz=timezone.utc)
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _sender_id(record: Dict[str, Any]) -> Optional[int]:
    raw = record.get("sender_id")
    if raw is None and isinstance(record.get("sender"), str) and "[id=" in record["sender"]:
        raw = record["sender"].rsplit("[id=", 1)[1].rstrip("]")
    try:
        return int(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None


def _first_name(record: Dict[str, Any]) -> Optional[str]:
    from src.services.core.crm.staff_tg_names import name_from_mcp_sender

    raw = record.get("first_name") or name_from_mcp_sender(record.get("sender"))
    return str(raw or "").strip() or None


def to_message(record: Dict[str, Any]) -> McpMessage:
    text = record.get("text") or ""
    if text == "[empty]":
        text = ""
    media = str(record.get("media") or "")
    document = file = None
    if media.startswith("document"):
        name = media.split(":", 1)[1].strip() if ":" in media else ""
        mime = "application/pdf" if name.lower().endswith(_PDF_SUFFIX) else ""
        document = True
        file = SimpleNamespace(name=name or None, mime_type=mime)
    reply = record.get("reply_to")
    return McpMessage(
        id=int(record["id"]),
        date=_parse_date(record.get("date")),
        message=text,
        sender_id=_sender_id(record),
        reply_to=SimpleNamespace(reply_to_msg_id=int(reply)) if reply else None,
        document=document,
        file=file,
        username=str(record.get("username") or "") or None,
        first_name=_first_name(record),
        grouped_id=record.get("grouped_id"),
        photo=media == "photo",
        voice=media in {"voice", "video_note"},
    )


class McpReadError(RuntimeError):
    """Telegram MCP oʻqishi muvaffaqiyatsiz: boʻsh natija deb hisoblanmaydi."""


def parse_records(result: Any) -> List[Dict[str, Any]]:
    """CallToolResult yoki matndan `results` roʻyxatini oladi.

    Xato yoki tushunarsiz javob `McpReadError` koʻtaradi, chunki u "xabar yoʻq" degani emas.
    Faqat tasdiqlangan boʻsh javob ("No messages found...") boʻsh roʻyxat beradi.
    """
    if getattr(result, "isError", False):
        raise McpReadError("Telegram MCP returned an error")
    chunks = getattr(result, "content", None)
    raw = "".join(getattr(c, "text", "") for c in chunks) if chunks is not None else str(result or "")
    if raw.strip().startswith(_EMPTY_PREFIXES):
        return []
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise McpReadError("Telegram MCP returned a non-JSON answer") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise McpReadError("Telegram MCP answer has no results list")
    return [r for r in payload["results"] if isinstance(r, dict)]


class McpTelegramReader:
    """Collector uchun Telethon oʻrnini bosuvchi, faqat oʻqiydigan oʻqigich."""

    def __init__(self, upstream: Any):
        self.upstream = upstream

    async def _call(self, tool: str, arguments: Dict[str, Any]) -> List[Dict[str, Any]]:
        if tool not in READ_TOOLS:
            raise ValueError(f"read-only reader refuses {tool}")
        return parse_records(await self.upstream.call_tool(tool, arguments))

    async def history(self, chat: Any, limit: int) -> List[McpMessage]:
        return [to_message(r) for r in await self._call("get_history", {"chat_id": chat, "limit": int(limit)})]

    async def photo(self, message_id: int) -> tuple[bytes, str]:
        """“Umumiy tekshiruv” guruhidagi bitta rasm: (baytlar, mime)."""
        result = await self.upstream.call_tool("tekshiruv_photo", {"message_id": int(message_id)})
        if not getattr(result, "isError", False):
            for block in getattr(result, "content", None) or []:
                mime = getattr(block, "mimeType", None) or ""
                if mime.startswith("image/") and getattr(block, "data", None):
                    return base64.b64decode(block.data), mime
        raise McpReadError("Telegram MCP returned no photo")

    async def iter_messages(
        self, chat: Any, *, search: Optional[str] = None, limit: int = 100, from_user: Optional[int] = None,
    ) -> AsyncIterator[McpMessage]:
        if search:
            records = await self._call("search_messages", {"chat_id": chat, "query": search, "limit": int(limit)})
            messages = [to_message(r) for r in records]
        elif from_user is not None:
            # Serverda yuboruvchi boʻyicha filtr yoʻq: butun oraliqni (LOOKBACK_DAYS) oʻqib,
            # shu yerda ajratamiz, shunda eski replyʼlar ham tushib qolmaydi.
            from src.services.core.name_checks.collector import LOOKBACK_DAYS

            start = (datetime.now(timezone.utc) - timedelta(days=LOOKBACK_DAYS)).strftime("%Y-%m-%d")
            records = await self._call("list_messages", {
                "chat_id": chat, "from_date": start, "limit": FROM_USER_SCAN_LIMIT,
            })
            messages = [to_message(r) for r in records]
        else:
            messages = await self.history(chat, limit)
        messages.sort(key=lambda m: m.date, reverse=True)
        for msg in messages:
            if from_user is not None and msg.sender_id != int(from_user):
                continue
            yield msg

    async def _common_chats(self, user_id: int) -> List[Any]:
        """Kappanboy bilan umumiy guruhlar: eski, jim mijoz guruhlari ham kiradi (list_chats faqat yangilarini beradi)."""
        result = await self.upstream.call_tool("get_common_chats", {"user_id": int(user_id), "limit": 100})
        if getattr(result, "isError", False):
            raise McpReadError("Telegram MCP get_common_chats failed")
        chunks = getattr(result, "content", None)
        raw = "".join(getattr(c, "text", "") for c in chunks) if chunks is not None else str(result or "")
        dialogs = []
        for line in raw.splitlines():
            match = _COMMON_CHAT_RE.match(line.strip())
            if match:
                dialogs.append(SimpleNamespace(id=int(match.group(1)), name=match.group(2), entity=int(match.group(1))))
        if not dialogs and raw.strip() and not raw.strip().startswith("No ") and not _empty_json(raw):
            raise McpReadError("Telegram MCP get_common_chats answer not recognized")
        return dialogs

    async def iter_dialogs(self, limit: int = 500) -> AsyncIterator[Any]:
        seen = set()
        kappan_id = _kappan_id()
        if kappan_id:
            for dialog in await self._common_chats(kappan_id):
                seen.add(dialog.id)
                yield dialog
        for row in await self._call("list_chats", {"limit": int(limit)}):
            chat_id = row.get("chat_id")
            if chat_id is None or int(chat_id) in seen:
                continue
            title = row.get("title") or row.get("name") or ""
            yield SimpleNamespace(id=int(chat_id), name=title, entity=int(chat_id))


def _empty_json(raw: str) -> bool:
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return False
    return isinstance(payload, dict) and payload.get("results") == []


def _kappan_id() -> Optional[int]:
    try:
        from src.services.core.crm.team_roster import find_staff

        member = find_staff(real_text("kappanboy"))
        return int(member.tg_user_id) if member and member.tg_user_id else None
    except Exception:
        logger.debug(real_text("[NAME_CHECK] Kappanboy lookup failed"), exc_info=True)
        return None


async def _userbot_ready(client: Any) -> bool:
    if client is None:
        return False
    try:
        return bool(await client.is_user_authorized())
    except Exception:
        return False


async def pick_reader(userbot: Any) -> Any:
    """Userbot ulangan boʻlsa uni, aks holda Telegram MCP oʻqigichini qaytaradi (yoki None)."""
    if await _userbot_ready(userbot):
        return userbot
    try:
        from src.services.core.telegram_mcp.upstream import UpstreamClient
        from src.settings import settings

        return McpTelegramReader(UpstreamClient(settings.TELEGRAM_MCP_UPSTREAM_URL))
    except Exception:
        logger.warning("[NAME_CHECK] Telegram MCP reader unavailable", exc_info=True)
        return None
