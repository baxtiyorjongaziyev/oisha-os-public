"""/v va /nazorat javoblari oddiy tilda (HTML).

Avval karta "#2 · Tetamura · yangi", "Mezon — ...", "Toshkent — ...", tarix
qatorlari va "Ijrochi → /v 2 ol" bilan kelardi. Endi eslatma bilan bir xil
koʻrinish: mijoz nomi havola, holat soʻz bilan, bitta muddat, oxirgi izoh va
bitta keyingi qadam.
"""
import html
from datetime import datetime

from src.services.core import delegation_digest as dg

STATE_WORDS = {
    "yangi": "yangi, hali olinmagan",
    "olindi": "olindi",
    "aniqlandi": "reja yozildi, rozilik kutilmoqda",
    "kelishildi": "kelishildi, boshlash kerak",
    "ishda": "ishda",
    "toʻsiq": "toʻxtab qoldi, yordam kerak",
    "savol": "savol berildi",
    "tekshiruvda": "tekshiruvda",
    "yopildi": "yopildi ✅",
}
ACTION_WORDS = {
    "berildi": "berildi", "ol": "oldi", "tushundim": "rejasini yozdi",
    "roziman": "rozi boʻldi", "boshladim": "boshladi", "topshirdim": "topshirdi",
    "qaytar": "qaytardi", "qabul": "qabul qildi", "avto-qabul": "Oisha qabul qildi",
    "savol": "savol berdi", "izoh": "javob yozdi", "tosiq": "yordam soʻradi",
    "muddat": "muddatni oʻzgartirdi",
}


def _esc(text: str) -> str:
    return html.escape(text or "", quote=False)


def _next(row, now: datetime) -> str:
    i, state = row["id"], row["state"]
    if state == "yopildi":
        return "👉 Ish yopildi, boshqa qadam kerak emas."
    if dg.needs_new_due(row, now):
        return (f"👉 Sabab va yangi muddatni taklif qiling: <code>/v {i} savol sabab va sana</code>\n"
                f"Rahbar bilan kelishing: <code>/v {i} muddat YYYY-MM-DD HH:MM</code>")
    if state in dg._BOSS_STEP:
        text, cmd = dg._BOSS_STEP[state]
        who = "rahbar"
    else:
        text, cmd = dg._WORKER_STEP.get(state, ("Aniqlik kiriting", "izoh matn"))
        who = _esc(row["name"] or "xodim")
    extra = " yoki <code>/v {i} qaytar kamchilik</code>".format(i=i) if state == "tekshiruvda" else ""
    return f"👉 Keyingi qadam ({who}): {text}: <code>/v {i} {cmd}</code>{extra}"


def card(row, last, now: datetime) -> str:
    """``last`` — oxirgi tarix qatori (action, note) yoki None."""
    lines = [dg.title(row, with_worker=True),
             f"📍 Holat: {STATE_WORDS.get(row['state'], row['state'])}",
             f"⏰ Muddat: {dg.human_due(row['due'], now) if row['state'] != 'yopildi' else row['due']}"]
    criteria = dg.plain_note(row["criteria"])
    if criteria:
        lines.append(f"✅ Qabul sharti: {_esc(dg._short(criteria, 120))}")
    if last and last["action"] != "berildi":
        note = dg.plain_note(last["note"])
        said = f": «{_esc(dg._short(note, 120))}»" if note and note != row["due"] else ""
        lines.append(f"💬 Oxirgi: {ACTION_WORDS.get(last['action'], _esc(last['action']))}{said}")
    lines.append(_next(row, now))
    return "\n".join(lines)


def list_line(n: int, row, now: datetime) -> str:
    return (f"{n}. {dg.title(row, with_worker=True)}\n"
            f"   ⏰ {dg.human_due(row['due'], now)} · {STATE_WORDS.get(row['state'], row['state'])}"
            f" · <code>/v {row['id']}</code>")
