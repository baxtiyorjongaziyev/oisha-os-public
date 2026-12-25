"""Holat hodisalari, GIF chastotasi va Telegram file_id keshi (alohida kichik SQLite fayl).

Alohida fayl kerak: bot ham, Telegram MCP xizmati ham (boshqa jarayon) shu chegaraga boʻysunadi.
"""
from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Callable, Optional

GLAD, SAD, WAITING = "xursand", "xafa", "zerikdi"
BUSY, SLEEP, CALM = "ishda", "uxlayapti", "tinch"
MOODS = (GLAD, SAD, WAITING, BUSY, SLEEP, CALM)
SALE_GIFS = (GLAD, "tabrik", "qarsak")  # sotuv tabrigida navbat bilan ketadi
PUBLIC_MOODS = frozenset({GLAD, BUSY, SLEEP, CALM})  # xato va kutish ichki ish: mijozga aytilmaydi

DB = Path("data/oisha_mood.db")
COOLDOWN_SECONDS = 3 * 3600  # bitta chatga ketma-ket GIF tushmasin
DAILY_LIMIT = 3
PUBLIC_COOLDOWN_SECONDS, PUBLIC_DAILY_LIMIT = 30, 10  # begona chat ketma-ket soʻrab bezovta qilmasin
DAY_SECONDS = 24 * 3600
KEEP_SECONDS = 7 * DAY_SECONDS
SEEN_SECONDS = 60 * DAY_SECONDS  # bir marta koʻrilgan GIF shuncha vaqt qayta olinmaydi

_SCHEMA = """
CREATE TABLE IF NOT EXISTS events(mood TEXT NOT NULL, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS sent(id INTEGER PRIMARY KEY, chat TEXT NOT NULL, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS files(name TEXT PRIMARY KEY, digest TEXT NOT NULL, file_id TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS found(id INTEGER PRIMARY KEY, mood TEXT NOT NULL, data BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS turn(name TEXT PRIMARY KEY, n INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS checked(key TEXT PRIMARY KEY, at REAL NOT NULL);
"""


class MoodStore:
    def __init__(self, path: Optional[Path] = None, clock: Callable[[], float] = time.time):
        self.path = Path(path) if path else DB
        self.clock = clock

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=5)
        db.executescript(_SCHEMA)
        return db

    def record(self, mood: str) -> None:
        now = self.clock()
        with closing(self._connect()) as db, db:
            db.execute("INSERT INTO events VALUES(?,?)", (mood, now))
            db.execute("DELETE FROM events WHERE at < ?", (now - KEEP_SECONDS,))
            db.execute("DELETE FROM sent WHERE at < ?", (now - KEEP_SECONDS,))

    def last_event(self, within_seconds: float) -> Optional[tuple[str, float]]:
        """Oxirgi hodisa: (holat, necha soniya oldin) yoki None."""
        now = self.clock()
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT mood, at FROM events WHERE at >= ? ORDER BY at DESC, rowid DESC LIMIT 1",
                (now - within_seconds,),
            ).fetchone()
        return (str(row[0]), max(0.0, now - float(row[1]))) if row else None

    def reserve(self, chat: int, *, cooldown: float = COOLDOWN_SECONDS, limit: int = DAILY_LIMIT) -> Optional[int]:
        """Shu chatga hozir GIF mumkin boʻlsa joy band qiladi (ikki jarayon birga yubormasin)."""
        now, key = self.clock(), str(chat)
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            count, last = db.execute(
                "SELECT COUNT(*), MAX(at) FROM sent WHERE chat = ? AND at > ?", (key, now - DAY_SECONDS)
            ).fetchone()
            if count >= limit or (last is not None and now - last < cooldown):
                return None
            return db.execute("INSERT INTO sent(chat, at) VALUES(?,?)", (key, now)).lastrowid

    def release(self, slot: Optional[int]) -> None:
        if slot is None:
            return
        with closing(self._connect()) as db, db:
            db.execute("DELETE FROM sent WHERE id = ?", (slot,))

    def next_sale_gif(self) -> str:
        """Sotuv tabrigi uchun navbatdagi GIF: ketma-ket ikki sotuvga bir xili tushmaydi."""
        with closing(self._connect()) as db, db:
            db.execute("INSERT INTO turn VALUES('sale', 1) ON CONFLICT(name) DO UPDATE SET n = n + 1")
            count = db.execute("SELECT n FROM turn WHERE name = 'sale'").fetchone()[0]
        return SALE_GIFS[count % len(SALE_GIFS)]

    def file_id(self, name: str, digest: str) -> Optional[str]:
        with closing(self._connect()) as db:
            row = db.execute("SELECT file_id FROM files WHERE name = ? AND digest = ?", (name, digest)).fetchone()
        return str(row[0]) if row else None

    def save_file_id(self, name: str, digest: str, file_id: str) -> None:
        with closing(self._connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO files VALUES(?,?,?)", (name, digest, file_id))

    def forget_file(self, name: str) -> None:
        with closing(self._connect()) as db, db:
            db.execute("DELETE FROM files WHERE name = ?", (name,))

    def start_check(self, key: str, daily_limit: int) -> bool:
        """Yangi topilgan GIFʼni koʻrishga ruxsat: oldin koʻrilmagan va kunlik chegara tugamagan boʻlsa."""
        now = self.clock()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM checked WHERE at < ?", (now - SEEN_SECONDS,))
            today = db.execute("SELECT COUNT(*) FROM checked WHERE at > ?", (now - DAY_SECONDS,)).fetchone()[0]
            if today >= daily_limit:
                return False
            return db.execute("INSERT OR IGNORE INTO checked VALUES(?,?)", (key, now)).rowcount == 1

    def forget_check(self, key: str) -> None:
        with closing(self._connect()) as db, db:
            db.execute("DELETE FROM checked WHERE key = ?", (key,))

    def add_found(self, mood: str, data: bytes) -> None:
        with closing(self._connect()) as db, db:
            db.execute("INSERT INTO found(mood, data) VALUES(?,?)", (mood, data))

    def count_found(self, mood: str) -> int:
        with closing(self._connect()) as db:
            return int(db.execute("SELECT COUNT(*) FROM found WHERE mood = ?", (mood,)).fetchone()[0])

    def take_found(self, mood: str) -> Optional[bytes]:
        """Zaxiradan bitta GIF oladi va oʻchiradi: bitta GIF ikki marta yuborilmaydi."""
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT id, data FROM found WHERE mood = ? ORDER BY id LIMIT 1", (mood,)).fetchone()
            if row is None:
                return None
            db.execute("DELETE FROM found WHERE id = ?", (row[0],))
        return bytes(row[1])
