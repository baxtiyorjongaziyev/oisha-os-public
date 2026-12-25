"""Instagram Direct yozishmasi amoCRM webhookʼidan yigʻiladi va Oisha javobining holati kuzatiladi.

Meta Direct xabarini bizga bermaydi, amoCRM esa beradi. Matn shu serverdagi bazada 30 kun turadi.
Funksiyalar sinxron, async koddan `asyncio.to_thread` orqali chaqiriladi.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

from ..chat_manager import store
from ..crm.privacy_exclusions import is_private_chat, is_private_contact
from . import direct_events as events
from . import start_offer
from .direct_sources import instagram
from .dm_policy import crm_reply_mode

CLIENT, TEAM, OISHA = "mijoz", "jamoa", "oisha"
TRIAL = re.compile(r"\boisha\s+sinov\b", re.IGNORECASE)  # sinov holatida faqat shu soʻzni yozgan mijozga javob beriladi
_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_NUMBER = re.compile(r"[1-9][0-9]{0,18}")
_KEEP = 30 * 86400
_CONFIRM_SECONDS = 420  # amoCRM yetib bormagan hodisani 5 daqiqadan keyin qayta yuboradi
_ALERT_GAP = 3 * 3600  # bitta narsa haqida jamoaga ketma-ket ogohlantirish yuborilmaydi
_PER_HOUR, _PER_DAY = 20, 60  # bitta suhbatga javoblar: bitta odam umumiy kreditni tugatmasin
_LAST = 200  # suhbatning shuncha oxirgi gapi oʻqiladi: minglab gap yozgan odam serverni band qilmasin
_CANNOT_OPEN = {"voice", "audio", "picture", "video", "file"}  # matnsiz kelsa, yozib yuborish soʻraladi
_TEAM_MARK = "(hamkasbim yozgan)"
_QUIET = "-"
# Oisha javob bergan, lekin jamoadan ham ish kutilayotgan mavzular (crm_reply)
_TEAM_TOPICS = ("odam:{}", "vaʼda:{}", "uchrashuv:{}:0", "vaqt:{}:0", "raqam:{}:?")
_TABLES = """
CREATE TABLE IF NOT EXISTS ig_crm_messages (
    id TEXT PRIMARY KEY, chat TEXT NOT NULL, contact INTEGER NOT NULL, lead INTEGER NOT NULL,
    name TEXT NOT NULL, side TEXT NOT NULL, text TEXT NOT NULL, at INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS ig_crm_messages_chat ON ig_crm_messages(chat, at);
CREATE TABLE IF NOT EXISTS ig_crm_answers (
    message TEXT PRIMARY KEY, chat TEXT NOT NULL, text TEXT NOT NULL, state TEXT NOT NULL, at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS ig_crm_own (text TEXT PRIMARY KEY, at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS ig_crm_alerts (topic TEXT PRIMARY KEY, at INTEGER NOT NULL);
"""
_FORGET = ("DELETE FROM ig_crm_messages WHERE chat=?", "DELETE FROM ig_crm_answers WHERE chat=?")
_CLEAN = (("DELETE FROM ig_crm_messages WHERE at<?", _KEEP), ("DELETE FROM ig_crm_answers WHERE at<?", _KEEP),
          ("DELETE FROM ig_crm_own WHERE at<?", _KEEP), ("DELETE FROM ig_crm_alerts WHERE at<?", _KEEP))


@dataclass(frozen=True)
class Talk:
    """Javob kutayotgan suhbat."""
    chat: str
    contact: int
    lead: int
    name: str
    message: str  # mijozning oxirgi xabari
    since: int  # mijoz qachondan beri kutyapti
    text: str  # javobsiz turgan gaplari, bir nechta boʻlsa birga. Boʻsh: faqat rasm yoki ovoz
    history: list[dict] = field(default_factory=list)


def _db():
    db = store._conn()
    db.executescript(_TABLES)
    return db


def plain(text: str) -> str:
    """Taqqoslash uchun: tegsiz, boʻshliq va emojisiz. amoCRM matnni biroz oʻzgartirib qaytarishi mumkin."""
    return re.sub(r"[^\w]+", "", text.partition("[LEAD_DATA:")[0].casefold())


def _lead_of(row: dict) -> int:
    for kind, number in (("entity_type", "entity_id"), ("element_type", "element_id")):
        if str(row.get(kind) or "").lower() in {"lead", "leads", "2"} and _NUMBER.fullmatch(str(row.get(number) or "")):
            return int(row[number])
    return 0


def _text(row: dict, side: str) -> str:
    """Bitta qatorda: mijoz qator tashlab, «Oisha:» yoki hamkasb nomidan soxta gap qoʻsha olmaydi."""
    text = " ".join(str(row.get("text") or "")[:2000].split())
    if side == CLIENT and _TEAM_MARK.strip("()") in text.casefold():
        text = text.replace("(", "").replace(")", "")
    return text


def _on_trial(db, chat: str) -> bool:
    return any(TRIAL.search(row["text"]) for row in db.execute(
        "SELECT text FROM ig_crm_messages WHERE chat=? AND side=?", (chat, CLIENT)))


def _asked_start(db, chat: str) -> bool:
    return any(start_offer.matches(row["text"]) for row in db.execute(
        "SELECT text FROM ig_crm_messages WHERE chat=? AND side=?", (chat, CLIENT)))


def _wanted(chat: str, side: str, text: str) -> bool:
    """Sinov holatida boshqa mijozlarning yozishmasi saqlanmaydi: egasi faqat sinov suhbatiga ruxsat bergan.

    START deb yozganning shu bitta soʻzi va jamoa unga yozgani saqlanadi: usiz javob ikki marta ketishi mumkin."""
    if crm_reply_mode() != "test" or (side == CLIENT and TRIAL.search(text)):
        return True
    with _db() as db:
        if _on_trial(db, chat):
            return True
        if side == TEAM:
            return _asked_start(db, chat)
        return start_offer.wanted(text, time.time()) and not _asked_start(db, chat)


def record(data: dict) -> None:
    """Webhookdagi kiruvchi va chiquvchi Instagram xabarlari. Shaxsiy suhbat saqlanmaydi."""
    found = [*((row, CLIENT) for row in events._messages(data)),
             *((row, TEAM) for row in events._messages(data, "outgoing_message"))]
    for row, side in found:
        author = row.get("author") if isinstance(row.get("author"), dict) else {}
        if not instagram(row.get("origin")) or (side == CLIENT and author.get("type") != "external"):
            continue
        ids = [str(row.get(key) or "") for key in ("id", "chat_id", "contact_id", "created_at")]
        if not (_ID.fullmatch(ids[0]) and _ID.fullmatch(ids[1]) and _NUMBER.fullmatch(ids[2])
                and re.fullmatch(r"[0-9]{10}", ids[3])):
            continue
        person = author if side == CLIENT else row.get("recipient") if isinstance(row.get("recipient"), dict) else {}
        name, lead, text = str(person.get("name") or "")[:120], _lead_of(row), _text(row, side)
        if is_private_chat(ids[1], name) or is_private_contact(contact_id=ids[2], lead_id=lead or None):
            forget(ids[1])
            continue
        if not _wanted(ids[1], side, text):
            continue
        kind = str(row.get("message_type") or "").lower()
        if side == CLIENT and not text and kind and kind not in _CANNOT_OPEN:
            continue  # yurakcha, stiker, eslatma: javob kutilmaydi
        _add(ids[0], ids[1], int(ids[2]), lead, name if side == CLIENT else "", side, text, int(ids[3]))


def forget(chat: str) -> None:
    """Egasi shaxsiy deb belgilagan suhbat bazada qolmaydi."""
    with _db() as db:
        for command in _FORGET:
            db.execute(command, (chat,))


def clean(now: float) -> None:
    """30 kundan eski yozuvlar oʻchiriladi, yoʻl oʻchiq boʻlsa ham. Sinov holatida begona suhbatlar ham:
    Oisha javob berganlari qoladi, ular hammaga yoqilgan paytdan."""
    with store._conn() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='ig_crm_alerts'").fetchone():
            return  # yoʻl hali yoqilmagan
        for command, keep in _CLEAN:
            db.execute(command, (int(now) - keep,))
        if crm_reply_mode() == "test":
            chats = db.execute("SELECT DISTINCT chat FROM ig_crm_messages "
                               "WHERE chat NOT IN (SELECT chat FROM ig_crm_answers)").fetchall()
            for chat in [row["chat"] for row in chats if not (_on_trial(db, row["chat"]) or _asked_start(db, row["chat"]))]:
                db.execute(_FORGET[0], (chat,))


def remember_own(text: str) -> None:
    """Oisha Meta orqali yuborayotgan xabar (izohga shaxsiy javob). amoCRM uni qaytarsa, odam yozgan deb olinmaydi."""
    if key := plain(text):
        with _db() as db:
            db.execute("INSERT OR REPLACE INTO ig_crm_own VALUES (?,?)", (key, int(time.time())))


def _add(uid: str, chat: str, contact: int, lead: int, name: str, side: str, text: str, at: int) -> None:
    with _db() as db:
        if side == TEAM:
            ours = [row["message"] for row in db.execute(
                "SELECT message, text FROM ig_crm_answers WHERE chat=? AND state<>'ushlandi' ORDER BY at DESC LIMIT 5",
                (chat,)) if plain(row["text"]) == plain(text)]
            if ours:  # amoCRM javobimizni chiqardi. Instagram rad etsa (2113), bu yerda koʻrinmaydi: «yetdi» emas
                db.execute("UPDATE ig_crm_answers SET state='yuborildi' WHERE message=?", (ours[0],))
                return
            if db.execute("SELECT 1 FROM ig_crm_own WHERE text=?", (plain(text),)).fetchone():
                side = OISHA  # suhbat izohga yozgan shaxsiy javobimizdan boshlangan
        db.execute("INSERT OR IGNORE INTO ig_crm_messages VALUES (?,?,?,?,?,?,?,?)",
                   (uid, chat, contact, lead, name, side, text, at))


def waiting(now: float, *, pause: int, human_wait: int, window: int) -> list[Talk]:
    """Oxirgi gap mijozniki, u yozib boʻlgan (pause), 24 soatlik oyna yopilmagan (window).

    Suhbatga jamoadan odam yozgan boʻlsa, unga human_wait soniya beriladi, keyin Oisha davom ettiradi.
    Tartib kelish vaqti boʻyicha: javobimizdan keyin yetib kelgan kechikkan xabar javobsiz qolmaydi."""
    talks = []
    with _db() as db:
        chats = [row["chat"] for row in db.execute(
            "SELECT DISTINCT chat FROM ig_crm_messages WHERE side=? AND at>?", (CLIENT, int(now) - window))]
        for chat in chats:
            rows = db.execute("SELECT * FROM ig_crm_messages WHERE chat=? ORDER BY rowid DESC LIMIT ?",
                              (chat, _LAST)).fetchall()[::-1]
            cut = len(rows)
            while cut and rows[cut - 1]["side"] == CLIENT:
                cut -= 1
            fresh, last = rows[cut:], rows[-1]
            if not fresh or now - last["at"] < pause or now - last["at"] > window:
                continue
            if cut and rows[cut - 1]["side"] == TEAM and now - fresh[0]["at"] < human_wait:
                continue
            if db.execute("SELECT 1 FROM ig_crm_answers WHERE message=? OR (chat=? AND state='ketyapti')",
                          (last["id"], chat)).fetchone():
                continue
            talks.append(Talk(
                chat, last["contact"], next((r["lead"] for r in reversed(rows) if r["lead"]), 0),
                next((r["name"] for r in reversed(rows) if r["name"]), ""), last["id"], fresh[0]["at"],
                " / ".join(r["text"] for r in fresh if r["text"])[-3000:],
                [{"role": "user" if r["side"] == CLIENT else "assistant",
                  "content": f"{_TEAM_MARK} {r['text']}" if r["side"] == TEAM else r["text"]}
                 for r in rows[:cut] if r["text"].strip()]))
    return talks


def claim(talk: Talk, reply: str, now: float) -> bool:
    """Javob band qilinadi: bitta gapga bir marta. Mijoz shu orada yana yozgan boʻlsa, False."""
    with _db() as db:
        last = db.execute(
            "SELECT id FROM ig_crm_messages WHERE chat=? ORDER BY rowid DESC LIMIT 1", (talk.chat,)).fetchone()
        if not last or last["id"] != talk.message:
            return False
        if db.execute("INSERT OR IGNORE INTO ig_crm_answers VALUES (?,?,?,'ketyapti',?)",
                      (talk.message, talk.chat, reply, int(now))).rowcount != 1:
            return False
        db.execute("INSERT OR IGNORE INTO ig_crm_messages VALUES (?,?,?,?,?,?,?,?)",
                   (f"oisha-{talk.message}"[:128], talk.chat, talk.contact, talk.lead, "", OISHA, reply, int(now)))
        return True


def release(talk: Talk) -> None:
    """Javob aniq ketmagan: joy boʻshatiladi, keyin qayta uriniladi."""
    with _db() as db:
        db.execute("DELETE FROM ig_crm_answers WHERE message=?", (talk.message,))
        db.execute("DELETE FROM ig_crm_messages WHERE id=?", (f"oisha-{talk.message}"[:128],))


def hold(talk: Talk, now: float, quiet: bool = False) -> bool:
    """Bu gapga Oisha javob yozmaydi. True: birinchi marta ushlandi. quiet: jamoadan ham javob kutilmaydi."""
    with _db() as db:
        return db.execute("INSERT OR IGNORE INTO ig_crm_answers VALUES (?,?,?,'ushlandi',?)",
                          (talk.message, talk.chat, _QUIET if quiet else "", int(now))).rowcount == 1


def seller_clock(lead: int, now: float) -> float | None:
    """Shu bitimda sotuvchi qachondan beri kutilyapti. None: Oisha yozishmagan, odatdagi hisob.

    now: suhbatni Oisha olib boryapti, sotuvchini shoshiltirish kerak emas. Raqam berilgan yoki jamoa chaqirilgan
    boʻlsa, oʻshalarning eng birinchisi qaytadi: suhbatni keyin Oisha davom ettirsa ham, ish jamoada turibdi."""
    from .dm_manager import extract_phone

    with _db() as db:
        chat = db.execute("SELECT chat FROM ig_crm_messages WHERE lead=? ORDER BY rowid DESC LIMIT 1", (lead,)).fetchone()
        rows = chat and db.execute("SELECT text, state, at FROM ig_crm_answers WHERE chat=? ORDER BY at, rowid",
                                   (chat["chat"],)).fetchall()
        if not rows:
            return None
        said = db.execute("SELECT text, at FROM ig_crm_messages WHERE chat=? AND side=? ORDER BY rowid",
                          (chat["chat"], CLIENT)).fetchall()
        told = [row for topic in _TEAM_TOPICS for row in db.execute(
            "SELECT at FROM ig_crm_alerts WHERE topic=?", (topic.format(chat["chat"]),))]
    waits = [*(row["at"] for row in said if extract_phone(row["text"])), *(row["at"] for row in told),
             *(row["at"] for row in rows if row["state"] == "ushlandi" and row["text"] != _QUIET),
             *(row["at"] for row in rows[-1:] if row["state"] == "tasdiqsiz")]
    return min(waits, default=now)


def first(topic: str, now: float) -> bool:
    """Shu mavzuda jamoaga oxirgi 3 soatda hali yozilmagan. Qayta ishga tushganda ham takrorlanmaydi."""
    with _db() as db:
        if db.execute("SELECT 1 FROM ig_crm_alerts WHERE topic=? AND at>?", (topic, int(now) - _ALERT_GAP)).fetchone():
            return False
        db.execute("INSERT OR REPLACE INTO ig_crm_alerts VALUES (?,?)", (topic, int(now)))
        return True


def too_many(chat: str, now: float) -> bool:
    """Shu suhbatda bir soatda yoki bir kunda juda koʻp gap koʻrib chiqildi."""
    with _db() as db:
        return any(db.execute("SELECT COUNT(*) FROM ig_crm_answers WHERE chat=? AND at>?",
                              (chat, int(now) - span)).fetchone()[0] >= limit
                   for span, limit in ((3600, _PER_HOUR), (86400, _PER_DAY)))


def stuck(now: float, pause: int) -> bool:
    """Oxirgi ikkita javob ham yetmagan: yoʻlning oʻzi buzilgan boʻlishi mumkin. Tasdiq kechikib kelsa, oʻzi ochiladi."""
    with _db() as db:
        last = db.execute("SELECT state, at FROM ig_crm_answers WHERE state IN ('yuborildi','tasdiqsiz') "
                          "ORDER BY at DESC, rowid DESC LIMIT 2").fetchall()
    return [row["state"] for row in last] == ["tasdiqsiz"] * 2 and now - last[0]["at"] < pause


def unconfirmed(now: float) -> list[Talk]:
    """Yuborilgan, lekin amoCRM mijozga ketganini tasdiqlamagan javoblar (text: javobimiz). Har biri bir marta qaytadi."""
    with _db() as db:
        rows = db.execute("SELECT a.message, a.chat, a.text, m.contact, m.lead, m.name FROM ig_crm_answers a "
                          "JOIN ig_crm_messages m ON m.id=a.message WHERE a.state='ketyapti' AND a.at<?",
                          (int(now) - _CONFIRM_SECONDS,)).fetchall()
        for row in rows:
            db.execute("UPDATE ig_crm_answers SET state='tasdiqsiz' WHERE message=?", (row["message"],))
        return [Talk(row["chat"], row["contact"], row["lead"], row["name"], row["message"], 0,
                     row["text"].partition("[LEAD_DATA:")[0].strip()) for row in rows]
