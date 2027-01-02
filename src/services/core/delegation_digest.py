"""Xodimga bitta, oddiy tilda yozilgan eslatma xabari.

Avval har bir vazifa alohida "Eslatma" boʻlib, xom amoCRM/t.me havolalari,
#59900001 kabi raqamlar, "Mezon", "Ijrochi → /v 2 ol" va tarix qatorlari bilan
kelardi. Bu modul bir kishining barcha eslatmalarini bitta qisqa xabarga
yigʻadi: mijoz nomi havola boʻladi, bitta muddat va bitta keyingi qadam qoladi.
Sinov vazifalari umuman yuborilmaydi.
"""
import html
import os
import re
from datetime import datetime, timedelta

FMT = "%Y-%m-%d %H:%M"
MAX_ITEMS = 10
MONTHS = ("yanvar", "fevral", "mart", "aprel", "may", "iyun", "iyul",
          "avgust", "sentabr", "oktabr", "noyabr", "dekabr")

_LEAD_URL_RE = re.compile(r"https?://[\w.-]*amocrm\.(?:ru|com)/leads/detail/(\d+)[^\s)\]]*", re.I)
_TG_RE = re.compile(r"(?:https?://)?(?:t|telegram)\.me/([A-Za-z0-9_]{4,32})[^\s)\]]*", re.I)
_URL_RE = re.compile(r"https?://[^\s)\]]+", re.I)
_HASH_ID_RE = re.compile(r"(?:\b(?:lead|lid|sdelka|ID)\s*)?#\s?\d{4,}", re.I)
_LONG_ID_RE = re.compile(r"\b\d{7,}\b")
_EMPTY_BRACKETS_RE = re.compile(r"[(\[]\s*[,;:|/]*\s*[)\]]")
_TEST_RE = re.compile(r"^\W*(?:sinov|test)(?:\b|[-_ ]?\d)", re.I)
_SPLIT_RE = re.compile(r"[.:;|,(\[–—]|\s-\s")

# Holat: (kimning navbati, oddiy tilda qadam, namunaviy buyruq)
_WORKER_STEP = {
    "yangi": ("Ishni olganingizni bildiring", "ol"),
    "olindi": ("Nima qilishingizni qisqa yozing", "tushundim reja"),
    "aniqlandi": ("Muddatga rozi boʻlsangiz yozing", "roziman"),
    "kelishildi": ("Ishni boshlang va birinchi qadamni yozing", "boshladim qadam"),
    "ishda": ("Tugagach natijani yuboring", "topshirdim natija"),
}
_BOSS_STEP = {
    "savol": ("Xodimning savoliga javob bering", "izoh javob"),
    "toʻsiq": ("Xodim yordam soʻradi, javob bering", "izoh javob"),
    "tekshiruvda": ("Ishni tekshirib qabul qiling yoki qaytaring", "qabul xulosa"),
}


def is_test(row) -> bool:
    """SINOV-7 kabi mashq vazifalari xodimlarga eslatma boʻlib ketmaydi."""
    return bool(_TEST_RE.match(row["goal"] or "") or _TEST_RE.match(row["criteria"] or ""))


def _lead_link(lead_id: str) -> str:
    sub = (os.getenv("AMOCRM_SUBDOMAIN") or "jonbranding").strip() or "jonbranding"
    return f"https://{sub}.amocrm.ru/leads/detail/{lead_id}"


def _tidy(text: str) -> str:
    text = _EMPTY_BRACKETS_RE.sub(" ", text)
    if text.count("(") != text.count(")"):
        text = text.replace("(", " ").replace(")", " ")
    text = re.sub(r"\s+([,.;:!?)])", r"\1", text)
    text = re.sub(r"([(\[])\s+", r"\1", text)
    text = re.sub(r"\s{2,}", " ", text)
    return text.strip(" ,;:|-–—→")


def _label_before(text: str, start: int) -> tuple[str, int]:
    """Havoladan oldin turgan 1–4 soʻzli nomni topadi (masalan "Aziz Karimov")."""
    head = text[:start].rstrip(" ,;:|-–—(→")
    piece = _SPLIT_RE.split(head)[-1].strip()
    piece = re.sub(r"^(?:mijoz|lid|lead|klient)\s*:?\s*", "", piece, flags=re.I)
    words = piece.split()
    if 1 <= len(words) <= 4 and len(piece) <= 40 and piece[:1].isalpha():
        return piece, head.rfind(piece)
    return "", -1


MARK = "\x00"


def clean_goal(goal: str) -> tuple[str, str, str]:
    """Matndan havolalar va raqamlarni olib tashlaydi.

    Qaytaradi: (oddiy matn, havola, havola soʻzi). Mijoz nomi topilsa, matnda
    uning oʻrnida ``MARK`` turadi — u yerga havola qoʻyiladi.
    """
    goal = (goal or "").replace(MARK, " ").strip()
    link, start = "", -1
    found = _LEAD_URL_RE.search(goal)
    if found:
        link, start = _lead_link(found.group(1)), found.start()
    else:
        found = re.search(r"#\s?(\d{6,})", goal)
        if found:
            link, start = _lead_link(found.group(1)), found.start()
        else:
            found = _TG_RE.search(goal)
            if found:
                link, start = f"https://t.me/{found.group(1)}", found.start()
    label = ""
    if link:
        label, at = _label_before(goal, start)
        if label:
            goal = goal[:at] + MARK + goal[at + len(label):]
    for pattern in (_LEAD_URL_RE, _TG_RE, _URL_RE, _HASH_ID_RE, _LONG_ID_RE):
        goal = pattern.sub(" ", goal)
    if link.startswith("https://t.me/"):
        goal = re.sub(r"(?<!\w)@[A-Za-z0-9_]{4,32}", " ", goal)
    return _tidy(goal), link, label


def _short(text: str, limit: int = 140) -> str:
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def human_due(due: str, now: datetime) -> str:
    try:
        when = datetime.strptime(due, FMT)
    except (TypeError, ValueError):
        return due or ""
    clock = when.strftime("%H:%M")
    day = when.date()
    if day == now.date():
        text = f"bugun {clock}"
    elif day == (now + timedelta(days=1)).date():
        text = f"ertaga {clock}"
    elif day == (now - timedelta(days=1)).date():
        text = f"kecha {clock}"
    else:
        text = f"{when.day}-{MONTHS[when.month - 1]} {clock}"
    return text + (", vaqti oʻtdi" if when <= now else "")


def _esc(text: str) -> str:
    return html.escape(text, quote=False)


def needs_new_due(row, now: datetime) -> bool:
    return row["state"] in {"olindi", "aniqlandi"} and row["due"] <= now.strftime(FMT)


def _step(row, uid: int, last_note: str, now: datetime) -> str:
    i, state = row["id"], row["state"]
    if needs_new_due(row, now):
        if uid == row["boss"]:
            return f"👉 Yangi muddatni kelishing: <code>/v {i} muddat YYYY-MM-DD HH:MM</code>"
        return f"👉 Sabab va yangi muddatni yozing: <code>/v {i} savol sabab va sana</code>"
    if uid == row["boss"]:
        step = _BOSS_STEP.get(state)
        if not step:
            if state == "yangi":
                return f"👉 Qabul tasdigʻi yoʻq. <code>/v {i}</code>"
            return f"👉 Holat: {_esc(state)}. <code>/v {i}</code>"
    else:
        step = _WORKER_STEP.get(state)
        if not step:
            return "👉 Rahbar javobini kuting."
    text, cmd = step
    said = ""
    if uid == row["boss"] and last_note and state in _BOSS_STEP:
        said = f"💬 Xodim yozdi: «{_esc(_short(last_note, 100))}»\n"
    return f"{said}👉 {text}: <code>/v {i} {cmd}</code>"


def title(row, with_worker: bool = False) -> str:
    """Vazifa sarlavhasi: mijoz nomi havola, qolgani oddiy matn (HTML)."""
    text, link, label = clean_goal(row["goal"])
    if link and label:
        anchor = f'<a href="{html.escape(link)}">{_esc(label)}</a>'
        head, _, tail = text.partition(MARK)
        result = _esc(head) + anchor + _esc(_short(tail, 140))
    elif link:
        result = f'<a href="{html.escape(link)}">Mijoz kartasi</a> — {_esc(_short(text)) or "vazifa"}'
    else:
        result = _esc(_short(text)) or "vazifa"
    if with_worker:
        result += f" ({_esc(row['name'] or 'xodim')})"
    return result


def plain_note(note: str) -> str:
    """Izohdan havola va raqamlarni olib, oddiy matn qiladi."""
    return clean_goal(note)[0].replace(MARK, "")


def item(row, uid: int, now: datetime, last_note: str = "") -> str:
    return (f"{title(row, uid == row['boss'])}\n⏰ Muddat: {human_due(row['due'], now)}\n"
            f"{_step(row, uid, plain_note(last_note), now)}")


def delivery_warning(missing) -> str:
    if not missing:
        return ""
    ids = ", ".join(f"№{job}" for job in missing[:MAX_ITEMS])
    return (f"⚠️ Xodimga yuborish tasdiqlanmadi ({len(missing)} ta): {ids}. "
            "Botda /start va /nazorat ni ochishlarini tekshiring.")


def digest(uid: int, entries: list, now: datetime, failed=()) -> str:
    """Bir kishiga bitta xabar. ``entries`` — (row, oxirgi izoh) juftlari."""
    entries = sorted(entries, key=lambda e: (e[0]["due"], e[0]["id"]))
    shown = entries[:MAX_ITEMS]
    count = len(entries)
    head = "Bugun eslatadigan 1 ta ish bor:" if count == 1 else f"Bugun eslatadigan {count} ta ish bor:"
    lines = [head]
    waiting = [r for r, _ in entries if uid == r["boss"] and r["state"] == "yangi"]
    if waiting:
        lines.append(f"Qabul tasdigʻi kutilmoqda: {len(waiting)} ta. Xodimdan «Oldim» tugmasini bosishni soʻrang.")
    warning = delivery_warning([r["id"] for r in waiting if r["id"] in failed])
    if warning:
        lines.append(warning)
    for n, (row, note) in enumerate(shown, 1):
        lines.append(f"\n{n}. {item(row, uid, now, note)}")
    if count > len(shown):
        lines.append(f"\nYana {count - len(shown)} ta ish bor. Hammasini koʻrish: /nazorat")
    return "\n".join(lines)
