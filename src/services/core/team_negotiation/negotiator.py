"""DeadlineNegotiator: Oisha jamoa aʼzosi bilan vazifa muddatini kelishadi.

Oqim:
1. ``propose`` — aʼzoga muloyim soʻrov: "X ni juma kuni topshira olasizmi?"
2. ``handle_reply`` — "ha" → kelishildi; "dushanba" → yangi sana (``max_shift_days``
   ichida boʻlsa oʻzi qabul qiladi, aks holda egaga); "yoʻq / band" → egaga.
3. ``tick`` — javob boʻlmasa ``remind_after_hours`` dan keyin bitta eslatma,
   yana jim boʻlsa egaga koʻtaradi. Tun soatlarida (23:00–07:00) hech narsa yuborilmaydi.

Pul, ishdan boʻshatish, mijozga vaʼda — bu modul hal qilmaydi, faqat muddat.
"""
from __future__ import annotations

import asyncio
import datetime as dt

from . import autonomous as auto
import re
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

import structlog

from src.time_utils import get_local_now, is_quiet_hours

logger = structlog.get_logger()

SendFn = Callable[[str], Awaitable[Any]]

QUEUED, PROPOSED, REMINDED = "queued", "proposed", "reminded"
ACCEPTED, ESCALATED, CANCELLED = "accepted", "escalated", "cancelled"
OPEN = (QUEUED, PROPOSED, REMINDED)
ASKED = (PROPOSED, REMINDED)  # aʼzo hozir javob berishi kutilayotganlar

WEEKDAYS = ("dushanba", "seshanba", "chorshanba", "payshanba", "juma", "shanba", "yakshanba")
# Apostroflar olib tashlangan holda solishtiriladi: "xoʻp" -> "xop", "yoʻq" -> "yoq"
ACCEPT_WORDS = {"ha", "xa", "xop", "mayli", "ok", "okay", "boladi", "albatta", "+", "da", "ага"}
DECLINE_WORDS = {"yoq", "band", "ulgurmayman", "olmayman", "qila olmayman", "net", "-"}

_OUTBOX = """
CREATE TABLE IF NOT EXISTS negotiation_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    target TEXT NOT NULL,
    text TEXT NOT NULL,
    created_at TEXT NOT NULL
)
"""

_SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_handoffs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER UNIQUE,
    title TEXT NOT NULL,
    from_agent TEXT NOT NULL,
    assignee_id INTEGER NOT NULL,
    assignee_name TEXT,
    deadline TEXT NOT NULL,
    deadline_time TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    note TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""


def _norm(text: str) -> str:
    text = re.sub(r"['`’‘ʻʼ]", "", (text or "").lower())
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s+\-./]", " ", text)).strip()


def row_values(row: Any, n: int) -> tuple:
    """Tuple ham, ``SmartRow`` (dict, lekin indeks bilan oʻqiladi) ham uchun qiymatlar."""
    return tuple(row[i] for i in range(n))


def split_deadline(value: Any) -> Tuple[dt.date, str]:
    """"2026-12-04 18:00" -> (sana, " 18:00"). Vaqt qismi saqlanadi."""
    raw = str(value)
    return dt.date.fromisoformat(raw[:10]), raw[10:]


def fmt_date(d: dt.date) -> str:
    return f"{WEEKDAYS[d.weekday()]} ({d:%d.%m})"


def parse_date(text: str, today: dt.date) -> Optional[dt.date]:
    """"dushanba", "ertaga", "indinga", "3 kun", "15.12" -> sana."""
    t = _norm(text)
    tokens = t.split()
    if any(tok.startswith("ertaga") for tok in tokens):
        return today + dt.timedelta(days=1)
    if any(tok.startswith("indin") for tok in tokens):
        return today + dt.timedelta(days=2)
    m = re.search(r"\b(\d{1,2})\s*kun", t)
    if m:
        return today + dt.timedelta(days=int(m.group(1)))
    m = re.search(r"\b(\d{1,2})[./](\d{1,2})\b", t)
    if m:
        try:
            d = dt.date(today.year, int(m.group(2)), int(m.group(1)))
        except ValueError:
            return None
        try:
            return d if d >= today else d.replace(year=today.year + 1)
        except ValueError:
            return None
    for tok in tokens:
        for idx, name in enumerate(WEEKDAYS):
            if tok.startswith(name):
                ahead = (idx - today.weekday()) % 7 or 7
                return today + dt.timedelta(days=ahead)
    return None


def classify_reply(text: str, today: dt.date) -> Tuple[str, Optional[dt.date]]:
    """-> ("accept"|"decline"|"counter"|"unknown", sana)."""
    t = _norm(text)
    date = parse_date(text, today)
    if date is not None:
        return "counter", date
    words = set(t.split())
    if any(w in t for w in DECLINE_WORDS if " " in w) or words & DECLINE_WORDS:
        return "decline", None
    if words & ACCEPT_WORDS or t in ACCEPT_WORDS:
        return "accept", None
    return "unknown", None


class DeadlineNegotiator:
    """Har aʼzoga bir vaqtda faqat BITTA ochiq savol beriladi — javob qaysi vazifaga
    tegishli ekani shunda aniq boʻladi. Qolganlari navbatda (``queued``) turadi."""

    def __init__(
        self,
        db: Any,
        send_fn: SendFn,
        owner_fn: SendFn,
        *,
        max_shift_days: int = 3,
        remind_after_hours: float = 4,
        now_fn: Callable[[], dt.datetime] = get_local_now,
        wait_fn: Optional[SendFn] = None,
    ) -> None:
        self.serial = asyncio.Lock()
        self.db = db
        self.targets = {"group": send_fn, "owner": owner_fn, "group_wait": wait_fn or send_fn}
        self.max_shift_days = max_shift_days
        self.remind_after = dt.timedelta(hours=remind_after_hours)
        self.now_fn = now_fn
        self._ready = False

    # --- DB -------------------------------------------------------------
    async def _exec(self, sql: str, params: Optional[list] = None, write: bool = False) -> list:
        rows = await self.db.execute(sql, params or [])
        if write and getattr(self.db, "commit", None) is not None:
            await self.db.commit()
        return list(rows or [])

    async def _init(self) -> None:
        if not self._ready:
            await self._exec(_SCHEMA, write=True)
            await self._exec(_OUTBOX, write=True)
            self._ready = True

    async def _set(self, hid: int, status: str, *, deadline: Optional[str] = None,
                   note: Optional[str] = None) -> None:
        await self._exec(
            "UPDATE agent_handoffs SET status = ?, deadline = COALESCE(?, deadline), "
            "note = COALESCE(?, note), updated_at = ? WHERE id = ?",
            [status, deadline, note, self.now_fn().isoformat(), hid], write=True,
        )

    _KEYS = ("id", "task_id", "title", "assignee_id", "assignee_name", "deadline",
             "deadline_time", "status", "updated_at", "note")
    _SELECT = ("SELECT id, task_id, title, assignee_id, assignee_name, deadline, deadline_time, "
               "status, updated_at, note FROM agent_handoffs WHERE ")
    _WHERE = {
        "by_id": _SELECT + "id = ? ORDER BY id",
        "asked": _SELECT + "assignee_id = ? AND status IN (?, ?) ORDER BY id",
        "open": _SELECT + "status IN (?, ?, ?) ORDER BY id",
    }

    def _to_dict(self, raw: Any) -> Dict[str, Any]:
        return dict(zip(self._KEYS, row_values(raw, len(self._KEYS))))

    async def _rows(self, query: str, params: list) -> list:
        return [self._to_dict(r) for r in await self._exec(self._WHERE[query], params)]

    async def _asked_for(self, assignee_id: int) -> Optional[Dict[str, Any]]:
        rows = await self._rows("asked", [int(assignee_id), *ASKED])
        return rows[-1] if rows else None

    # --- Yuborish (tunda yoki xatoda — outbox, keyin qayta) -------------
    async def _say(self, target: str, text: str) -> bool:
        """True — hozir yetkazildi; False — outboxga qoʻyildi, ``tick`` qayta yuboradi."""
        if not is_quiet_hours(self.now_fn()):
            try:
                await self.targets[target](text)
                return True
            except Exception as exc:
                logger.warning("team_negotiation.send_failed", target=target, error=str(exc))
        await self._exec("INSERT INTO negotiation_outbox (target, text, created_at) VALUES (?, ?, ?)",
                         [target, text, self.now_fn().isoformat()], write=True)
        return False

    async def _flush_outbox(self) -> int:
        sent = 0
        for raw in await self._exec("SELECT id, target, text FROM negotiation_outbox ORDER BY id"):
            oid, target, text = row_values(raw, 3)
            if auto.enabled() and target == "owner":
                continue
            try:
                await self.targets[target](text)
            except Exception as exc:
                logger.warning("team_negotiation.outbox_failed", error=str(exc))
                break
            await self._exec("DELETE FROM negotiation_outbox WHERE id = ?", [oid], write=True)
            sent += 1
        return sent

    # --- Matnlar ----------------------------------------------------------
    @staticmethod
    def _ask_text(name: str, title: str, deadline: dt.date) -> str:
        return (
            f"{name}, «{title}» ni {fmt_date(deadline)} gacha topshira olasizmi?\n"
            "Javob: ha / yoʻq / boshqa kun (masalan: dushanba)"
        )

    async def _send_ask(self, row: Dict[str, Any]) -> bool:
        """Faqat kunduzi va aʼzoga boshqa ochiq savol boʻlmasa yuboradi."""
        if is_quiet_hours(self.now_fn()) or await self._asked_for(row["assignee_id"]):
            return False
        if auto.enabled() and not await auto.matches(self, row, row["deadline"] + row["deadline_time"]):
            await self._set(row["id"], CANCELLED, note="stale")
            return False
        prefix = auto.marker(row) + " " if auto.enabled() else ""
        try:
            question = self._ask_text(row["assignee_name"], row["title"], dt.date.fromisoformat(row["deadline"]))
            if prefix:
                question = question.split("\n")[0].replace(" gacha", row["deadline_time"] + " gacha")
                question += "\nShu xabarga «ha», «yoʻq» yoki aniq kun bilan javob bering."
            await self.targets["group"](prefix + question)
        except Exception as exc:
            logger.warning("team_negotiation.send_failed", error=str(exc))
            return False
        await self._set(row["id"], PROPOSED)
        return True

    async def _escalate(self, row: Dict[str, Any], reason: str) -> None:
        # Holat avval yoziladi, xabar esa _say orqali: yetmasa outboxdan qayta yuboriladi.
        await self._set(row["id"], ESCALATED, note=reason)
        await self._say("owner", f"⚠️ Muddat kelishilmadi: «{row['title']}» — {row['assignee_name']}\n"
                                 f"Sabab: {reason}\nQaror sizda.")

    # --- Ommaviy API ------------------------------------------------------
    @auto.serialized
    async def propose(self, *, title: str, assignee_id: int, assignee_name: str,
                      deadline: dt.date, task_id: Optional[int] = None,
                      from_agent: str = "oisha", deadline_time: str = "") -> int:
        await self._init()
        now = self.now_fn().isoformat()
        await self._exec(
            "INSERT OR IGNORE INTO agent_handoffs (task_id, title, from_agent, assignee_id, assignee_name, "
            "deadline, deadline_time, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [task_id, title, from_agent, int(assignee_id), assignee_name,
             deadline.isoformat(), deadline_time, QUEUED, now, now], write=True,
        )
        if task_id is not None:  # bitta vazifa — bitta kelishuv (qayta skan/ikki worker)
            found = await self._exec("SELECT id FROM agent_handoffs WHERE task_id = ?", [int(task_id)])
        else:
            found = await self._exec("SELECT MAX(id) FROM agent_handoffs")
        hid = int(row_values(found[0], 1)[0])
        row = (await self._rows("by_id", [hid]))[0]
        if row["status"] == QUEUED:  # allaqachon soʻralgan boʻlsa qayta yubormaymiz
            await self._send_ask(row)
        return hid

    @auto.serialized
    async def handle_reply(self, assignee_id: int, text: str, *, reference=None) -> Optional[str]:
        """Aʼzoning javobini qayta ishlaydi. Ochiq savol yoki tushunarsiz javob → None."""
        await self._init()
        row = await self._asked_for(assignee_id)
        if row is None:
            return None
        if auto.enabled():
            return await auto.reply(self, row, text, reference)
        kind, date = classify_reply(text, self.now_fn().date())
        if kind == "unknown":
            return None
        proposed = dt.date.fromisoformat(row["deadline"])
        if kind == "accept":
            date = proposed
        if kind == "decline":
            await self._say("group", "Tushunarli, Baxtiyorjonga yetkazaman.")
            await self._escalate(row, "aʼzo bu muddatga ulgurmasligini aytdi")
            return ESCALATED
        shift = (date - proposed).days
        if shift <= self.max_shift_days:
            await self._accept(row, date)
            await self._say("group", f"✅ Kelishildi: «{row['title']}» — {fmt_date(date)}")
            return ACCEPTED
        await self._say("group", f"{fmt_date(date)} — Baxtiyorjon bilan kelishib, javob beraman.")
        await self._escalate(row, f"aʼzo {fmt_date(date)} ni taklif qildi (+{shift} kun)")
        return ESCALATED

    async def _accept(self, row: Dict[str, Any], date: dt.date) -> None:
        if row.get("task_id"):
            # Avval vazifa: xato boʻlsa handoff ochiq qoladi va qayta urinish mumkin.
            # Vaqt qismi (masalan " 18:00") saqlanadi; faqat shu aʼzoniki va Pending boʻlsa.
            full = date.isoformat() + (row.get("deadline_time") or "")
            await self._exec("UPDATE tasks SET deadline = ? WHERE id = ? AND assigned_to = ? "
                             "AND COALESCE(status, 'Pending') = 'Pending'",
                             [full, int(row["task_id"]), int(row["assignee_id"])], write=True)
        await self._set(row["id"], ACCEPTED, deadline=date.isoformat())

    async def _still_relevant(self, row: Dict[str, Any]) -> bool:
        """Vazifa yopilgan yoki boshqaga berilgan boʻlsa — kelishuv bekor."""
        if not row.get("task_id"):
            return True
        try:
            found = await self._exec(
                "SELECT 1 FROM tasks WHERE id = ? AND assigned_to = ? "
                "AND COALESCE(status, 'Pending') = 'Pending'",
                [int(row["task_id"]), int(row["assignee_id"])])
        except Exception:
            return True  # tasks jadvali yoʻq/oʻqilmasa — kelishuvni toʻxtatmaymiz
        return bool(found)

    @auto.serialized
    async def tick(self) -> Dict[str, int]:
        """Outbox, navbatdagi savollar, eslatma va egaga koʻtarish."""
        stats = {"sent": 0, "reminded": 0, "escalated": 0, "outbox": 0}
        now = self.now_fn()
        if is_quiet_hours(now):
            return stats
        await self._init()
        stats["outbox"] = await self._flush_outbox()
        for row in await self._rows("open", list(OPEN)):
            if not await self._still_relevant(row):
                await self._set(row["id"], CANCELLED, note="vazifa yopildi yoki boshqaga berildi")
                continue
            if row["status"] == QUEUED:
                stats["sent"] += int(await self._send_ask(row))
                continue
            if now - dt.datetime.fromisoformat(row["updated_at"]) < self.remind_after:
                continue
            if row["status"] == PROPOSED:
                prefix = auto.marker(row) + " " if auto.enabled() else ""
                if auto.enabled():
                    date = dt.date.fromisoformat(row["deadline"])
                    if row.get("note") == "counter":
                        date += dt.timedelta(days=self.max_shift_days)
                    prefix += fmt_date(date) + row["deadline_time"] + " · "
                await self._say("group_wait", f"{prefix}{row['assignee_name']}, «{row['title']}» boʻyicha javobingizni kutyapman 🙂")
                await self._set(row["id"], REMINDED)
                stats["reminded"] += 1
            else:
                if auto.enabled():
                    await auto.close(self, row, "no response")
                    continue
                await self._escalate(row, "eslatmadan keyin ham javob boʻlmadi")
                stats["escalated"] += 1
        return stats
