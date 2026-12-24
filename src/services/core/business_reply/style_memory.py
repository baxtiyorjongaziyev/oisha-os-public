"""Mr.Jon uslub xotirasi: egasining haqiqiy javoblaridan oʻrganish.

- `harvest`: userbot (egasi akkaunti) orqali oxirgi 3 yillik shaxsiy yozishmalardan
  "mijoz yozdi -> Baxtiyorjon javob berdi" juftliklarini yigʻadi (jamoa, bot, qisqa
  tasdiqlar tashlanadi). Bir marta, fonda, sekin ishlaydi.
- `learn`: egasi Business chatda oʻzi javob yozganda juftlik qoʻshiladi (oʻzini rivojlantirish).
- `examples`: yangi mijoz xabariga eng oʻxshash 4 ta eski javob (soʻz kesishmasi boʻyicha).
Namunalarda raqam, havola va @username yashiriladi: model faqat uslubni oladi.
"""
from __future__ import annotations

import asyncio
import logging
import math
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, List, Optional, Tuple

from src.services.core.business_reply import filters

logger = logging.getLogger(__name__)

YEARS = 3
MAX_DIALOGS = 400
PER_CHAT = 400
MAX_INDEX = 20000
PAIR_GAP = timedelta(hours=12)
_WORD = re.compile(r"\w{3,}", re.UNICODE)
_MASKS = (
    (re.compile(r"https?://\S+|t\.me/\S+"), "[havola]"),
    (re.compile(r"@\w{3,}"), "@[username]"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"), "[email]"),
    (re.compile(r"\+?\d(?:[\d\s.,-]*\d)?"), "[raqam]"),
)
# Sir boʻlishi mumkin boʻlgan matn umuman saqlanmaydi (token, parol, kalit).
_SECRET = re.compile(r"(?i)(parol|password|token|api[ _-]?key|secret|\b[A-Za-z0-9_\-]{32,}\b)")

Pair = Tuple[str, str]  # (mijoz matni, egasining javobi)
_index: Optional[List[Tuple[Counter, str, str]]] = None
_df: Counter = Counter()
_harvest_started = False
_background: set = set()  # fon vazifalariga havola (GC ularni toʻxtatib qoʻymasin)


def spawn(coro: Any) -> None:
    task = asyncio.get_running_loop().create_task(coro)
    _background.add(task)
    task.add_done_callback(_background.discard)


def _mask(text: str) -> str:
    for pattern, repl in _MASKS:
        text = pattern.sub(repl, text)
    return text.strip()


def _tokens(text: str) -> Counter:
    return Counter(_WORD.findall((text or "").lower()))


async def _conn() -> Any:
    from src.services.api_server.helpers import _get_db_instance, _maybe_await

    db = await _maybe_await(_get_db_instance())
    if db is None:
        return None
    conn = await _maybe_await(db.get_connection())
    await _maybe_await(conn.execute(
        "CREATE TABLE IF NOT EXISTS mrjon_style_examples ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER NOT NULL, client_text TEXT NOT NULL, "
        "owner_reply TEXT NOT NULL, ts REAL NOT NULL, source TEXT DEFAULT 'harvest', UNIQUE(chat_id, ts, owner_reply))"
    ))
    await _maybe_await(conn.execute(
        "CREATE TABLE IF NOT EXISTS mrjon_style_meta (key TEXT PRIMARY KEY, value TEXT)"
    ))
    return conn


async def _save(rows: Iterable[Tuple[int, str, str, float, str]]) -> int:
    from src.services.api_server.helpers import _maybe_await

    rows = [r for r in rows if not (_SECRET.search(r[1]) or _SECRET.search(r[2]))]
    conn = await _conn()
    if conn is None or not rows:
        return 0
    for row in rows:
        await _maybe_await(conn.execute(
            "INSERT OR IGNORE INTO mrjon_style_examples (chat_id, client_text, owner_reply, ts, source) "
            "VALUES (?, ?, ?, ?, ?)", row,
        ))
    await _maybe_await(conn.commit())
    for _, client_text, reply, _, _ in rows:
        _add_to_index(client_text, reply)
    return len(rows)


def _add_to_index(client_text: str, reply: str) -> None:
    if _index is None:
        return
    if any(c == client_text and r == reply for _, c, r in _index):
        return  # qayta yigʻishda bazada UNIQUE tushirgan qator xotirada ham ikki marta boʻlmasin
    tokens = _tokens(client_text)
    _index.append((tokens, client_text, reply))
    _df.update(set(tokens))
    for old, _, _ in _index[:-MAX_INDEX]:
        _df.subtract(set(old))
    del _index[:-MAX_INDEX]


async def _load_index() -> List[Tuple[Counter, str, str]]:
    global _index
    if _index is not None:
        return _index
    from src.services.api_server.helpers import _maybe_await

    conn = await _conn()
    if conn is None:
        return []  # bazasiz keshlanmaydi, keyingi safar yana urinadi
    cursor = await _maybe_await(conn.execute(
        "SELECT client_text, owner_reply FROM mrjon_style_examples ORDER BY ts DESC LIMIT ?", (MAX_INDEX,)
    ))
    rows = list(await _maybe_await(cursor.fetchall()) or [])
    # Faqat toʻliq oʻqilgach eʼlon qilinadi: xato boʻlsa keyingi chaqiruv qayta urinadi.
    _index = []
    _df.clear()
    for row in rows:
        client_text, reply = (row["client_text"], row["owner_reply"]) if isinstance(row, dict) else (row[0], row[1])
        _add_to_index(str(client_text), str(reply))
    return _index


def pair_messages(messages: Iterable[Any], since: datetime) -> List[Tuple[str, str, float]]:
    """Eskidan yangiga tartiblangan Telethon xabarlaridan (mijoz, javob, vaqt) juftliklari."""
    pairs: List[Tuple[str, str, float]] = []
    pending: List[str] = []
    last = None
    for msg in messages:
        date = getattr(msg, "date", None)
        text = (getattr(msg, "message", "") or "").strip()
        if not text or (date is not None and date < since):
            continue
        if date is not None and last is not None and date - last > PAIR_GAP:
            pending = []  # uzoq tanaffusdan keyingi javob eski savolga tegishli emas
        last = date or last
        if not getattr(msg, "out", False):
            if not filters.is_ack(text):
                pending.append(text)
            continue
        if pending and 2 <= len(text) <= 500 and not filters.is_ack(text):
            ts = date.timestamp() if date is not None else 0.0
            pairs.append((" ".join(pending)[-600:], text, ts))
        pending = []
    return pairs


async def harvest(client: Any) -> int:
    """Oxirgi 3 yillik shaxsiy chatlardan juftliklarni yigʻish. Saqlangan soni."""
    since = datetime.now(timezone.utc) - timedelta(days=365 * YEARS)
    total = 0
    failed = 0
    async for dialog in client.iter_dialogs(limit=MAX_DIALOGS):
        if not _connected(client):
            raise ConnectionError("userbot ulanishi uzildi")
        entity = getattr(dialog, "entity", None)
        if not getattr(dialog, "is_user", False) or getattr(entity, "bot", False) or getattr(entity, "is_self", False):
            continue
        if filters.is_team({"id": getattr(entity, "id", 0), "username": getattr(entity, "username", "")}):
            continue
        try:
            msgs = [m async for m in client.iter_messages(dialog.id, limit=PER_CHAT)]
        except Exception:
            logger.debug("[BIZ-STYLE] %s oʻqilmadi", dialog.id, exc_info=True)
            failed += 1
            continue
        pairs = pair_messages(reversed(msgs), since)
        total += await _save((int(dialog.id), c, r, ts, "harvest") for c, r, ts in pairs)
        await asyncio.sleep(1)  # Telegram limitlariga hurmat
    if failed or not _connected(client):
        raise ConnectionError(f"{failed} ta chat oʻqilmadi, keyingi safar qayta urinadi")
    await _mark_done()
    logger.info("[BIZ-STYLE] 3 yillik yozishmadan %s ta juftlik saqlandi", total)
    return total


def _connected(client: Any) -> bool:
    check = getattr(client, "is_connected", None)
    try:
        return bool(check()) if callable(check) else True
    except Exception:
        return False


async def _mark_done() -> None:
    from src.services.api_server.helpers import _maybe_await

    conn = await _conn()
    if conn is None:
        return
    await _maybe_await(conn.execute(
        "INSERT OR REPLACE INTO mrjon_style_meta (key, value) VALUES ('harvest_done', ?)",
        (str(datetime.now(timezone.utc).timestamp()),),
    ))
    await _maybe_await(conn.commit())


async def _harvest_done() -> bool:
    from src.services.api_server.helpers import _maybe_await

    conn = await _conn()
    if conn is None:
        return False
    cursor = await _maybe_await(conn.execute("SELECT value FROM mrjon_style_meta WHERE key = 'harvest_done'"))
    return bool(await _maybe_await(cursor.fetchone()))


async def _run_harvest(client: Any) -> None:
    global _harvest_started
    try:
        await harvest(client)
    except asyncio.CancelledError:
        _harvest_started = False  # xizmat toʻxtamoqda: keyingi ishga tushishda qaytadan
        raise
    except (ConnectionError, OSError) as exc:
        _harvest_started = False
        logger.warning("[BIZ-STYLE] oʻrganish toʻxtatildi (%s), keyingi xabarda davom etadi", exc)
    except Exception:
        _harvest_started = False  # keyingi gather qayta urinadi
        logger.exception("[BIZ-STYLE] yozishmalarni oʻrganish toʻxtadi")


async def ensure_harvest(client: Any) -> None:
    """Xotira deyarli boʻsh boʻlsa, bir marta fonda yigʻishni boshlaydi."""
    global _harvest_started
    if _harvest_started or client is None:
        return
    await _load_index()
    if _index is None:
        return  # baza hozir yoʻq, keyingi safar yana tekshiriladi
    _harvest_started = True
    try:
        done = await _harvest_done()
    except Exception:
        _harvest_started = False  # baza vaqtincha ishlamasa, keyingi xabarda qayta tekshiriladi
        logger.debug("[BIZ-STYLE] harvest holati oʻqilmadi", exc_info=True)
        return
    # Toʻliq oʻtilmagan boʻlsa (masalan restart oʻrtada uzgan), qaytadan: dublikatlar UNIQUE bilan tushadi.
    if not done:
        spawn(_run_harvest(client))


async def learn(chat_id: int, client_text: str, owner_reply: str, ts: Optional[float] = None) -> None:
    """Egasi Business chatda oʻzi javob yozdi: yangi namuna."""
    if not client_text or not owner_reply or filters.is_ack(owner_reply) or len(owner_reply) > 500:
        return
    try:
        await _load_index()
        # Telegram sanasi: qayta yuborilgan update UNIQUE tufayli ikki marta saqlanmaydi.
        stamp = float(ts or datetime.now(timezone.utc).timestamp())
        await _save([(int(chat_id), client_text[-600:], owner_reply, stamp, "live")])
    except Exception:
        logger.debug("[BIZ-STYLE] namuna saqlanmadi", exc_info=True)


async def examples(client_text: str, k: int = 4) -> List[str]:
    """Yangi xabarga eng oʻxshash eski javoblar. Faqat egasining oʻz gaplari promptga boradi:
    mijozlarning eski matni (boshqa odam maʼlumoti, prompt-injection) modelga berilmaydi."""
    index = await _load_index()
    query = _tokens(client_text)
    if not index or not query:
        return []
    n = len(index)
    scored = []
    for tokens, client, reply in index:
        common = query.keys() & tokens.keys()
        if common:
            score = sum(math.log(1 + n / (1 + _df[w])) for w in common)
            scored.append((score, client, reply))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [f"Men: {_mask(r)[:300]}" for _, _c, r in scored[:k]]
