"""Instagram kalit soʻz qoidalari, yuborish navbati va har javobning haqiqiy holati.

Lokal SQLite (`follow_gate_store` bilan bitta fayl): Turso uzilsa ham navbat yoʻqolmaydi. Funksiyalar
sinxron, async koddan `asyncio.to_thread` orqali chaqiriladi.

Holatlar: navbatda, yuborilmoqda, yuborildi (Meta qabul qildi va raqam berdi), yetdi (Instagram suhbatida
paydo boʻldi), oqildi, rad_etildi, muddati_otdi, nomalum (Meta javob bermadi, takror yuborilmaydi),
sotuvchi (odam yozgan), bekor (qoida oʻchirilgan), takror (shu odam javobni avval olgan).
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator, Optional

from src.services.core.instagram import follow_gate_store

QUEUED, SENDING, SENT, DELIVERED, READ = "navbatda", "yuborilmoqda", "yuborildi", "yetdi", "oqildi"
REJECTED, EXPIRED, UNKNOWN = "rad_etildi", "muddati_otdi", "nomalum"
HUMAN, CANCELLED, REPEAT = "sotuvchi", "bekor", "takror"
FAILED = (REJECTED, EXPIRED, UNKNOWN)
COMMENT, DIRECT = "comment", "direct"
# Meta: izohga shaxsiy javob 7 kun, Directʼga javob 24 soat. Chegaradan biroz oldin toʻxtaymiz.
WINDOW = {COMMENT: 7 * 86400 - 3600, DIRECT: 24 * 3600 - 900}
HUMAN_PAUSE = 24 * 3600
_STALE_SENDING = 120
_KEEP = 90 * 86400
_TEXT_BYTES = 1000  # Instagram bitta xabarda shuncha baytgacha oladi
_TASHKENT = timezone(timedelta(hours=5))
_TABLES = """
CREATE TABLE IF NOT EXISTS ig_rules (id INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS ig_rule_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, event TEXT NOT NULL UNIQUE, rule_id INTEGER NOT NULL, once_key TEXT UNIQUE,
    maybe INTEGER NOT NULL DEFAULT 0, checked INTEGER NOT NULL DEFAULT 1,
    channel TEXT NOT NULL, target TEXT NOT NULL, person TEXT NOT NULL, name TEXT NOT NULL, body TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, next_at REAL NOT NULL, event_at REAL NOT NULL,
    error TEXT NOT NULL DEFAULT '', message_id TEXT, alerted INTEGER NOT NULL DEFAULT 0, sent_at REAL,
    updated_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS ig_rule_events_state ON ig_rule_events(state, next_at);
CREATE INDEX IF NOT EXISTS ig_rule_events_message ON ig_rule_events(message_id);
CREATE TABLE IF NOT EXISTS ig_rule_people (person TEXT PRIMARY KEY, human_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS ig_rule_pause (one INTEGER PRIMARY KEY CHECK (one=1), until REAL NOT NULL, why TEXT NOT NULL);
"""


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    """Bitta yozuvchi: tekshirish va yozish orasiga boshqa jarayon kira olmaydi."""
    conn = follow_gate_store._conn()
    try:
        conn.executescript(_TABLES)
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
    finally:
        conn.close()


def norm(text: Any) -> str:
    """Kichik harf, belgisiz. @nom va #teg soʻz hisoblanmaydi."""
    text = re.sub(r"[@#]\w+", " ", str(text or "").casefold())
    return " ".join(re.sub(r"[^\w ]+", " ", re.sub(r"['‘’ʻʼ`]", "", text)).split())


def _until(value: Any) -> Optional[float]:
    """Boʻsh: muddatsiz. "2026-12-31": Toshkent boʻyicha shu kun tugaguncha."""
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    try:
        day = datetime.strptime(str(value), "%Y-%m-%d").replace(tzinfo=_TASHKENT)
    except ValueError as exc:
        raise ValueError("Muddat YYYY-MM-DD koʻrinishida boʻlsin") from exc
    return (day + timedelta(days=1)).timestamp()


def _bool(raw: dict, key: str, default: bool) -> bool:
    value = raw.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f"{key} true yoki false boʻlsin")
    return value


def clean_rule(raw: dict[str, Any]) -> dict[str, Any]:
    words = raw.get("keywords")
    words = words if isinstance(words, list) else re.split(r"[,\n]", str(words or ""))
    rule = {
        "name": " ".join(str(raw.get("name") or "").split())[:80],
        "keywords": list(dict.fromkeys(filter(None, map(norm, words)))),
        "text": str(raw.get("text") or "").strip(),
        "public_ack": " ".join(str(raw.get("public_ack") or "").split()),
        "match": raw.get("match", "exact"),
        "on_comment": _bool(raw, "on_comment", True), "on_direct": _bool(raw, "on_direct", True),
        "once": _bool(raw, "once", True), "active": _bool(raw, "active", False), "until": _until(raw.get("until")),
    }
    if not rule["keywords"]:
        raise ValueError("Kamida bitta kalit soʻz kerak")
    if len(rule["keywords"]) > 20 or max(map(len, rule["keywords"])) > 40:
        raise ValueError("Kalit soʻzlar 20 tadan, har biri 40 belgidan oshmasin")
    if not rule["text"] or len(rule["text"].encode()) > _TEXT_BYTES:
        raise ValueError("Javob matni boʻsh boʻlmasin va 1000 baytdan oshmasin")
    if len(rule["public_ack"]) > 300:
        raise ValueError("Izoh ostidagi javob 300 belgidan oshmasin")
    if rule["match"] not in ("exact", "contains"):
        raise ValueError("match: exact yoki contains")
    if not (rule["on_comment"] or rule["on_direct"]):
        raise ValueError("Izoh yoki Directʼdan kamida bittasi yoqilsin")
    rule["name"] = rule["name"] or rule["keywords"][0].upper()
    return rule


def _rule(row: sqlite3.Row) -> dict[str, Any]:
    return {**json.loads(row["data"]), "id": row["id"], "updated_at": row["updated_at"]}


def _rules(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [_rule(row) for row in conn.execute("SELECT * FROM ig_rules ORDER BY id")]


def live(rule: dict[str, Any], now: float) -> bool:
    return bool(rule["active"]) and (rule["until"] is None or now < rule["until"])


def list_rules() -> list[dict[str, Any]]:
    with _db() as conn:
        return _rules(conn)


def save_rule(raw: dict[str, Any], rule_id: Optional[int] = None) -> dict[str, Any]:
    """rule_id bilan: faqat berilgan maydonlar oʻzgaradi, masalan {"active": false}. LookupError: qoida yoʻq."""
    now = time.time()
    with _db() as conn:
        rules = _rules(conn)
        old = next((rule for rule in rules if rule["id"] == rule_id), None)
        if rule_id is not None and old is None:
            raise LookupError("Qoida topilmadi")
        rule = clean_rule({**(old or {}), **raw})
        if rule["active"]:
            for other in rules:
                common = set(other["keywords"]) & set(rule["keywords"])
                meet = any(other[key] and rule[key] for key in ("on_comment", "on_direct"))
                if other["id"] != rule_id and live(other, now) and common and meet:
                    raise ValueError(f"«{sorted(common)[0]}» soʻzi «{other['name']}» qoidasida bor")
        # Qoida yoqilishidan oldin yozilgan izohlarga xabar ketmaydi. Yangi soʻz yoki kanal ham yangidan boshlanadi.
        same = old and live(old, now) and all(old[key] == rule[key] for key in ("keywords", "match", "on_comment", "on_direct"))
        rule["since"] = old["since"] if same else now if rule["active"] else None
        data = json.dumps(rule, ensure_ascii=False)
        if old:
            conn.execute("UPDATE ig_rules SET data=?, updated_at=? WHERE id=?", (data, now, rule_id))
        else:
            rule_id = conn.execute("INSERT INTO ig_rules (data, updated_at) VALUES (?,?)", (data, now)).lastrowid
        return _rule(conn.execute("SELECT * FROM ig_rules WHERE id=?", (rule_id,)).fetchone())


def delete_rule(rule_id: int) -> bool:
    with _db() as conn:
        return bool(conn.execute("DELETE FROM ig_rules WHERE id=?", (rule_id,)).rowcount)


def _matches(rule: dict[str, Any], text: str) -> bool:
    if rule["match"] == "exact":
        return text in rule["keywords"]
    return any(f" {word} " in f" {text} " for word in rule["keywords"])


def capture(channel: str, event_id: str, target: str, person: str, name: str, text: str, at: float,
            checked: bool = True) -> bool:
    """Hodisa qoidaga tegishli boʻlsa navbatga yoziladi. True: boshqa avtojavob yozilmasin.

    Bir hodisa (izoh yoki xabar raqami) bir marta yoziladi, Meta uni necha marta yuborsa ham.
    checked=False: hodisa vaqti taxminiy, yuborishdan oldin haqiqiysi Metaʼdan soʻraladi."""
    now, event = time.time(), f"{channel}:{event_id}"
    if not (event_id and target and person) or now - at > WINDOW[channel]:
        return False
    with _db() as conn:
        if conn.execute("SELECT 1 FROM ig_rule_events WHERE event=?", (event,)).fetchone():
            return True
        words = norm(text)
        found = [rule for rule in _rules(conn) if rule[f"on_{channel}"] and live(rule, now)
                 and rule["since"] is not None and at >= rule["since"] and _matches(rule, words)]
        if not found:
            return False
        rule = min(found, key=lambda item: item["match"] != "exact")  # aynan mos soʻz ustun
        once = f"{rule['id']}:{person}" if rule["once"] else None
        repeat = bool(once and conn.execute("SELECT 1 FROM ig_rule_events WHERE once_key=?", (once,)).fetchone())
        if repeat and words not in rule["keywords"]:
            return False  # javobni olgan odamning yangi savoli: odatdagi javob yoʻli ishlasin
        conn.execute(
            "INSERT INTO ig_rule_events (event,rule_id,once_key,channel,target,person,name,state,next_at,event_at,updated_at,"
            "checked) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (event, rule["id"], None if repeat else once, channel, target, person, name[:120],
             REPEAT if repeat else QUEUED, now, min(at, now), now, int(checked)))
        return True


def seen(channel: str, event_id: str) -> bool:
    with _db() as conn:
        return bool(conn.execute("SELECT 1 FROM ig_rule_events WHERE event=?", (f"{channel}:{event_id}",)).fetchone())


def _finish(conn: sqlite3.Connection, row_id: int, state: str, error: str, now: float) -> None:
    """Javob ketmagan yakun: odam soʻzni qayta yozsa (yoki yozib boʻlgan boʻlsa), yana urinib koʻriladi.
    Oldingi urinish yetib borgan boʻlishi mumkin boʻlsa, holat nomaʼlum va ikkinchi xabar ketmaydi."""
    row = conn.execute("SELECT once_key, rule_id, person, maybe FROM ig_rule_events WHERE id=?", (row_id,)).fetchone()
    if row["maybe"] or state == UNKNOWN:
        conn.execute("UPDATE ig_rule_events SET state=?, error=?, updated_at=? WHERE id=?",
                     (UNKNOWN, error[:300], now, row_id))
        return
    conn.execute("UPDATE ig_rule_events SET state=?, error=?, updated_at=?, once_key=NULL WHERE id=?",
                 (state, error[:300], now, row_id))
    if row["once_key"] and state != HUMAN:
        conn.execute("UPDATE ig_rule_events SET state=?, once_key=?, next_at=?, updated_at=? WHERE id=("
                     "SELECT MAX(id) FROM ig_rule_events WHERE rule_id=? AND person=? AND state=?)",
                     (QUEUED, row["once_key"], now, now, row["rule_id"], row["person"], REPEAT))


def recover(now: float) -> None:
    """Server yuborish oʻrtasida toʻxtagan. Izohga Meta ikkinchi shaxsiy javobni oʻzi rad etadi, shuning uchun
    qayta uriniladi. Directʼda bunday himoya yoʻq: takror ketmasligi uchun nomaʼlum deb belgilanadi."""
    with _db() as conn:
        rows = conn.execute("SELECT id, channel FROM ig_rule_events WHERE state=? AND updated_at<?",
                            (SENDING, now - _STALE_SENDING)).fetchall()
        for row in rows:
            if row["channel"] == COMMENT:
                conn.execute("UPDATE ig_rule_events SET state=?, next_at=?, updated_at=?, maybe=1, error='uzilib qolgan' WHERE id=?",
                             (QUEUED, now, now, row["id"]))
            else:
                _finish(conn, row["id"], UNKNOWN, "Yuborish oʻrtasida server toʻxtagan", now)
        conn.execute("DELETE FROM ig_rule_events WHERE once_key IS NULL AND updated_at<? AND state NOT IN (?,?)",
                     (now - _KEEP, QUEUED, SENDING))
        conn.execute("DELETE FROM ig_rule_people WHERE human_at<?", (now - _KEEP,))


def claim_next(now: float, per_hour: int) -> Optional[dict[str, Any]]:
    """Navbatdagi keyingi javob band qilinadi. None: navbat boʻsh, pauza yoki soatlik chegara."""
    with _db() as conn:
        if conn.execute("SELECT 1 FROM ig_rule_pause WHERE until>?", (now,)).fetchone():
            return None
        if conn.execute("SELECT COUNT(*) FROM ig_rule_events WHERE sent_at>?", (now - 3600,)).fetchone()[0] >= per_hour:
            return None
        rules = {rule["id"]: rule for rule in _rules(conn)}
        for row in conn.execute("SELECT * FROM ig_rule_events WHERE state=? AND next_at<=? ORDER BY next_at, id",
                                (QUEUED, now)).fetchall():
            rule = rules.get(row["rule_id"])
            human = conn.execute("SELECT 1 FROM ig_rule_people WHERE person=? AND human_at>?",
                                 (row["person"], now - HUMAN_PAUSE)).fetchone()
            # Muddat ichida yozgan odam navbatda qolib ketsa ham javobini oladi.
            if not rule or not rule["active"] or (rule["until"] is not None and row["event_at"] >= rule["until"]):
                _finish(conn, row["id"], CANCELLED, "Qoida oʻchirilgan yoki muddati tugagan", now)
            elif human:
                _finish(conn, row["id"], HUMAN, "Suhbatga sotuvchi yozgan", now)
            elif now - row["event_at"] > WINDOW[row["channel"]]:
                _finish(conn, row["id"], EXPIRED, row["error"] or "Meta ruxsat bergan muddat oʻtdi", now)
            else:
                conn.execute("UPDATE ig_rule_events SET state=?, attempts=attempts+1, body=?, updated_at=? WHERE id=?",
                             (SENDING, rule["text"], now, row["id"]))
                return {**dict(row), "attempts": row["attempts"] + 1, "body": rule["text"], "ack": rule["public_ack"],
                        "since": rule["since"]}
        return None


def mark_sent(row_id: int, message_id: str, now: float) -> None:
    with _db() as conn:
        conn.execute("UPDATE ig_rule_events SET state=?, message_id=COALESCE(NULLIF(?,''), message_id), error='', "
                     "sent_at=?, updated_at=? WHERE id=? AND state=?", (SENT, message_id, now, now, row_id, SENDING))
        # Yetgani haqidagi hodisa javobdan oldin kelgan boʻlsa, holat orqaga qaytmaydi.
        conn.execute("UPDATE ig_rule_events SET sent_at=COALESCE(sent_at,?) WHERE id=?", (now, row_id))


def retry(row_id: int, error: str, at: float, now: float, *, free: bool = False, maybe: bool = False) -> None:
    """free: Meta chegarasi yoki kalit xatosi, bu urinish hisobga olinmaydi. maybe: xabar yetgan boʻlishi mumkin."""
    with _db() as conn:
        conn.execute("UPDATE ig_rule_events SET state=?, error=?, next_at=?, updated_at=?, attempts=attempts-?, "
                     "maybe=MAX(maybe,?) WHERE id=? AND state=?",
                     (QUEUED, error[:300], at, now, int(free), int(maybe), row_id, SENDING))


def set_time(row_id: int, at: float) -> None:
    """Izohning Metaʼdan olingan haqiqiy vaqti."""
    with _db() as conn:
        conn.execute("UPDATE ig_rule_events SET event_at=?, checked=1 WHERE id=?", (at, row_id))


def fail(row_id: int, state: str, error: str, now: float) -> None:
    with _db() as conn:
        if conn.execute("SELECT 1 FROM ig_rule_events WHERE id=? AND state=?", (row_id, SENDING)).fetchone():
            _finish(conn, row_id, state, error, now)


def pause(until: float, why: str) -> bool:
    """Hamma yuborish toʻxtaydi, navbat saqlanadi. True: pauza yangi boshlandi yoki sababi oʻzgardi."""
    with _db() as conn:
        old = conn.execute("SELECT until, why FROM ig_rule_pause").fetchone()
        conn.execute("INSERT OR REPLACE INTO ig_rule_pause VALUES (1,?,?)", (until, why[:300]))
        return not old or old["why"] != why[:300] or time.time() - old["until"] > 3600


def echo(message_id: str, person: str, text: str, ours: bool, now: float) -> None:
    """Suhbatda bizning akkauntdan chiqqan xabar: oʻzimizniki boʻlsa «yetdi», boʻlmasa sotuvchi yozgan."""
    with _db() as conn:
        row = conn.execute("SELECT id FROM ig_rule_events WHERE message_id=?", (message_id,)).fetchone()
        if not row:  # Meta javobi hali yozilmagan yoki xato qaytargan, lekin xabar chiqqan: matn va odam boʻyicha
            row = next((r for r in conn.execute(
                "SELECT id, body FROM ig_rule_events WHERE (state IN (?,?) OR (state=? AND attempts>0)) "
                "AND person=? AND message_id IS NULL", (SENDING, UNKNOWN, QUEUED, person)) if norm(r["body"]) == norm(text)), None)
        if row:
            conn.execute("UPDATE ig_rule_events SET state=?, message_id=?, error='', sent_at=COALESCE(sent_at,?), updated_at=? "
                         "WHERE id=? AND state<>?", (DELIVERED, message_id, now, now, row["id"], READ))
        elif not ours and person:
            conn.execute("INSERT OR REPLACE INTO ig_rule_people VALUES (?,?)", (person, now))


def read(message_id: str, now: float) -> None:
    with _db() as conn:
        conn.execute("UPDATE ig_rule_events SET state=?, updated_at=? WHERE message_id=? AND state IN (?,?)",
                     (READ, now, message_id, SENT, DELIVERED))


def failures() -> list[dict[str, Any]]:
    """Egasiga hali aytilmagan yakuniy xatolar."""
    with _db() as conn:
        return [dict(row) for row in conn.execute(
            f"SELECT * FROM ig_rule_events WHERE alerted=0 AND state IN ({','.join('?' * len(FAILED))}) ORDER BY id",  # nosec B608
            FAILED)]


def mark_alerted(ids: list[int]) -> None:
    with _db() as conn:
        conn.executemany("UPDATE ig_rule_events SET alerted=1 WHERE id=?", [(i,) for i in ids])


def status(limit: int = 50) -> dict[str, Any]:
    with _db() as conn:
        counts = {row[0]: row[1] for row in conn.execute("SELECT state, COUNT(*) FROM ig_rule_events GROUP BY state")}
        held = conn.execute("SELECT until, why FROM ig_rule_pause WHERE until>?", (time.time(),)).fetchone()
        rows = conn.execute("SELECT id, rule_id, channel, name, state, error, attempts, event_at, sent_at, updated_at "
                            "FROM ig_rule_events ORDER BY id DESC LIMIT ?", (max(1, min(limit, 200)),)).fetchall()
    return {"counts": counts, "pause": dict(held) if held else None, "events": [dict(row) for row in rows]}
