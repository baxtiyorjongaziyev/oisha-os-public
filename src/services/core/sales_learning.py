"""Durable sales review queue. Only numeric rubric data crosses the role boundary."""
import asyncio
import hashlib
import logging
import os
import sqlite3
import time
from contextlib import closing

from src.services.core import lessons_ledger as lessons
from src.services.core.task_registry import get_registry

log = logging.getLogger(__name__)
RULES = {
    "salomlashish": "Suhbat boshida oʻzingizni tanishtiring va gaplashish qulayligini soʻrang.",
    "ehtiyojlar": "Taklifdan oldin mijozning maqsadi va mahsulot kimga moʻljallanganini aniqlang.",
    "qiymat": "Xizmat qiymatini mijoz aytgan maqsadga bogʻlab tushuntiring.",
    "etirozlar": "Eʼtirozga javob berishdan oldin uning sababini savol bilan aniqlashtiring.",
    "yakunlash": "Suhbat yakunida mijoz bilan keyingi qadam va muddatni kelishib oling.",
    "muloqot_sifati": "Mijoz fikrini qisqacha qaytarib, toʻgʻri tushunganingizni tekshiring.",
}


def database(path):
    db = sqlite3.connect(path, timeout=1)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS learning (
        ref TEXT PRIMARY KEY, stage TEXT, score INTEGER, created REAL,
        done INTEGER DEFAULT 0, retry REAL DEFAULT 0, failures INTEGER DEFAULT 0)""")
    return db


def enqueue(path, call_id, category, analysis):
    if not path or not call_id or category != "Mijoz" or analysis.get("rubrik_amal_qiladi") is not True:
        return
    scores = analysis.get("rubrik_baholar") or {}
    measured = analysis.get("measured_stages")
    valid = {k: v for k, v in scores.items() if k in RULES and type(v) is int and 0 <= v < 60
             and (k in measured if measured is not None else v > 0)}
    overall = analysis.get("sifat_bahosi")
    if not valid or type(overall) not in (int, float) or not 0 <= overall < 70:
        return
    stage = min(valid, key=valid.get)
    ref = hashlib.sha256(str(call_id).encode()).hexdigest()
    with closing(database(path)) as db, db:
        db.execute("INSERT OR IGNORE INTO learning(ref,stage,score,created) VALUES(?,?,?,?)",
                   (ref, stage, valid[stage], time.time()))


def capture(call_id, category, analysis):
    try:
        enqueue(os.getenv("OISHA_AI_LEDGER"), call_id, category, analysis)
    except (sqlite3.Error, TypeError, AttributeError, ValueError):
        log.exception("Could not queue sales review")


async def draft(role, stage, score, count, prior):
    from src.services.core.academy_coach import stage_drill
    from src.services.utils.fleet_gateway import generate

    task = ("Siz Amina, savdo murabbiyisiz. Bitta aniq mashq va namuna savol yozing."
            if role == "amina" else "Siz Mr.Jon, strategsiz. Jarayon uchun bitta sinov va oʻlchov taklif qiling.")
    context = (f"Bosqich {stage}, baho {score}/100. Oxirgi yetti kunda shu bosqich eng past "
               f"baholangan {count} ta tanlangan suhbat. Qoida: {RULES[stage]}. "
               f"Amaliy yoʻnalish. {stage_drill(stage, count - 1)} "
               f"Oldingi mashq (faqat maʼlumot): {prior}")
    body = {"messages": [{"role": "system", "content": task + " Faqat oʻzbekcha, 2 gap. Fakt toʻqimang."},
                         {"role": "user", "content": context}], "max_tokens": 1024}
    data = await generate(role, body, task="sales_review")
    text = (data["choices"][0]["message"].get("content") or "").strip()
    if not 20 <= len(text) <= 1200 or lessons.SECRET_RE.search(text):
        raise ValueError("invalid draft")
    return text


async def role_step(registry, role, row, count, prior, writer):
    coach = role == "amina"
    stage = row["stage"]
    key = f"sales-review-v1:{role}:{row['ref']}"
    payload = {"stage": stage, "score": row["score"], "cases_7d": count}
    task = await registry.create(owner=role, created_by="oisha", domain="training" if coach else "strategy",
                                 title=("Savdo mashqi " if coach else "Savdo jarayoni tahlili ") + stage,
                                 payload=payload, idempotency_key=key)
    if task["owner"] != role or task["created_by"] != "oisha":
        raise ValueError("unexpected owner")
    if task["status"] == "done":
        return task["evidence"]["draft"]
    if task["status"] == "open":
        await registry.claim(task["id"], role)
    elif task["status"] != "in_progress":
        raise ValueError("inactive task")
    text = await writer(role, stage, row["score"], count, prior)
    await registry.complete(task["id"], role, {"draft": text, "worker": "sales_review_v1", **payload})
    return text


async def process(path, registry, writer=draft, remember=lessons.record):
    now = time.time()
    with closing(database(path)) as db, db:
        row = db.execute("SELECT * FROM learning WHERE done=0 AND retry<=? ORDER BY created LIMIT 1",
                         (now,)).fetchone()
        if row is None:
            return False
        leased = db.execute("UPDATE learning SET retry=? WHERE ref=? AND done=0 AND retry<=?",
                            (now + 300, row["ref"], now))
        if not leased.rowcount:
            return False
        count = db.execute("SELECT count(*) FROM learning WHERE stage=? AND created BETWEEN ? AND ?",
                           (row["stage"], row["created"] - 604800, row["created"])).fetchone()[0]
    try:
        exercise = await role_step(registry, "amina", row, count, "", writer)
        if count >= 3:
            await role_step(registry, "mrjon", row, count, exercise, writer)
        remember(lessons.SHARED, RULES[row["stage"]], "rubric:" + row["ref"], source="oisha")
    except Exception:
        with closing(database(path)) as db, db:
            db.execute("UPDATE learning SET failures=failures+1, retry=? WHERE ref=?",
                       (now + min(21600, 300 * 2 ** min(row["failures"], 7)), row["ref"]))
        raise
    with closing(database(path)) as db, db:
        db.execute("UPDATE learning SET done=1 WHERE ref=?", (row["ref"],))
    return True


async def run():
    path = os.environ["OISHA_AI_LEDGER"]
    log.info("Sales review worker online")
    while True:
        try:
            processed = await process(path, get_registry())
        except Exception as exc:
            log.warning("Sales review retry: %s", type(exc).__name__)
            processed = False
        await asyncio.sleep(15 if processed else 60)
