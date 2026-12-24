"""Server-side project SLA. No Telegram login. All sends use the approval gateway."""
import asyncio
import hashlib
import json
import re
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Tashkent")
TEAM = None
TABLE = None
ROUTES = {}
STATUS = "SLA · Telegram holati"
READY = "SLA · Yuborish"
BODY = "SLA · Mijozga hisobot"
LAST = "SLA · Oxirgi hisobot"
CONTROL = "SLA · Nazorat"
NAME = "Loyiha nomi"
# Routing is never derived from editable message text or fuzzy matches.
def load_routes(directory):
    global TEAM, TABLE, ROUTES
    config = json.loads((directory / "routing.json").read_text(encoding="utf-8"))
    routes = config["ROUTES"]
    team = config["TEAM"]
    if not isinstance(team, int) or team >= 0 or not config["TABLE"].startswith("https://airtable.com/"):
        raise ValueError("Invalid SLA routing")
    for rid, (chat, title, project) in routes.items():
        if not rid or not title or not project or not isinstance(chat, int) or chat >= 0 or chat == team:
            raise ValueError("Invalid project route")
    TEAM, TABLE, ROUTES = team, config["TABLE"], routes


def rows(api, table, fields):
    params = {"fields[]": fields, "pageSize": 100}
    result = {}
    while True:
        response = api._request("GET", api._table_url(table), params=params)
        response.raise_for_status()
        page = response.json()
        result.update({r["id"]: r["fields"] for r in page["records"]})
        if not page.get("offset"):
            return result
        params["offset"] = page["offset"]


def update(api, rid, fields):
    response = api._request("PATCH", api.endpoint + "/" + rid, json={"fields": fields})
    response.raise_for_status()
    saved = response.json()["fields"]
    if any(saved.get(k, False) != v for k, v in fields.items()):
        raise RuntimeError("Airtable verification failed")


def route(rid, fields, groups):
    target = ROUTES.get(rid)
    if target and fields.get(NAME) == target[2] and groups.get(target[0]) == target[1]:
        return target[0]
    return None


def due(now):
    return now.weekday() < 5 and 9 <= now.hour < 18


def reserve(db, key):
    with db:
        return db.execute("INSERT OR IGNORE INTO sends VALUES (?,?)",
                          (key, "reserved")).rowcount == 1


def receipt(history, message):
    if not isinstance(history, str):
        return None
    for line in history.splitlines():
        if re.match(r"^ID: \d+ \| ", line) and line.partition(" | Message: ")[2] == message:
            match = re.search(r" \| Date: (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d[+]00:00)", line)
            if match:
                return datetime.fromisoformat(match[1]).astimezone(TZ).date().isoformat()
    return None


async def deliver(db, call, chat, key, message, allow):
    if allow and reserve(db, key):
        result = await call("send_message", chat_id=chat, message=message)
        state = "pending" if "pending_approval" in result else "unknown"
        with db:
            db.execute("UPDATE sends SET state=? WHERE id=?", (state, key))
    previous = db.execute("SELECT state FROM sends WHERE id=?", (key,)).fetchone()
    if not previous:
        return None, "Ish vaqtida yuboriladi"
    if previous[0].startswith("sent:"):
        return previous[0][5:], "Tasdiqlangan"
    history = await call("get_messages", chat_id=chat, page_size=50)
    sent = receipt(history, message)
    if sent:
        with db:
            db.execute("UPDATE sends SET state=? WHERE id=?", ("sent:" + sent, key))
        return sent, "Yuborildi"
    return None, "Oisha tasdigʻi yoki yetkazish tekshiruvi kutilmoqda"


async def report(api, db, call, rid, f, chat, now):
    body = " ".join(f.get(BODY, "").split())
    if not chat or not body or len(body) > 1700 or not f.get(CONTROL) or f[CONTROL].startswith("Bosqich"):
        return {STATUS: "Tekshiring: guruh, bosqich yoki hisobot matni"}
    key = hashlib.sha256(f"{rid}:{chat}:{body}".encode()).hexdigest()
    message = f"{f[NAME]} | Loyiha holati • {key[:8]} — {body} | Oxirgi hisobot uchun /holat"
    date, state = await deliver(db, call, chat, key, message, due(now))
    result = {STATUS: f"{state} · {key[:8]}"}
    if date:
        check = api._request("GET", api.endpoint + "/" + rid)
        check.raise_for_status()
        live = check.json()["fields"]
        if live.get(BODY) != f[BODY] or not live.get(READY):
            return {}
        result[READY] = False
        result[LAST] = max(date, live.get(LAST, ""))
        if date == result[LAST]:
            with db:
                db.execute("INSERT OR REPLACE INTO reports VALUES (?,?,?,?)", (rid, chat, date, body))
    return result


async def tracker(db, call, rid, chat, history, now):
    """Only repeat content already delivered to this same group."""
    row = db.execute("SELECT day,body FROM reports WHERE rid=? AND chat=?", (rid, chat)).fetchone()
    if not row:
        return
    date, body = row
    for line in history.splitlines():
        match = re.fullmatch(r"ID: (\d+) \| .+? \| Date: (.{25}) \| Message: /holat", line)
        if not match:
            continue
        at = datetime.fromisoformat(match[2]).astimezone(TZ)
        if timedelta() <= now - at < timedelta(hours=1):
            key = f"tracker:{rid}:{chat}:{match[1]}"
            if db.execute("SELECT 1 FROM sends WHERE id=?", (key,)).fetchone():
                return
            text = f"{ROUTES[rid][2]} · {date} kungi hisobot · {body} · #{match[1]}"
            await deliver(db, call, chat, key, text, True)
        return


def work_minutes(start, end):
    total = timedelta()
    while start.date() <= end.date():
        opening = start.replace(hour=9, minute=0, second=0, microsecond=0)
        if start.weekday() < 5:
            total += max(timedelta(), min(end, opening + timedelta(hours=9)) - max(start, opening))
        start = opening + timedelta(days=1)
    return total.total_seconds() // 60


async def review_chat(db, call, rid, chat, now):
    history = await call("get_messages", chat_id=chat, page_size=20)
    if not history.startswith("ID: "):
        raise RuntimeError("Telegram history unavailable")
    await tracker(db, call, rid, chat, history, now)
    line = history.splitlines()[0]
    match = re.search(r"Date: (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d[+]00:00)", line)
    if match and "?" in line.partition(" | Message: ")[2]:
        at = datetime.fromisoformat(match[1]).astimezone(TZ)
        if 60 <= work_minutes(at, now) <= 540:
            return line.split(" | ")[0][4:]
    return None


async def monitor(api, db, call, now):
    projects = rows(api, "Loyihalar", [NAME, CONTROL, "PM", STATUS, READY, BODY, LAST])
    if not projects:
        raise RuntimeError("No SLA data")
    groups = {}
    for archived in (False, True):
        data = await call("list_chats", chat_type="group", archived=archived, limit=500)
        groups.update({g["chat_id"]: g["title"] for g in json.loads(data)["results"]})
    queue = []
    linked = errors = 0
    for rid, f in projects.items():
        if not (f.get(CONTROL) or f.get(READY)):
            continue
        chat = route(rid, f, groups)
        linked += bool(chat)
        queue.append((rid, f, chat))
        try:
            if f.get(READY):
                patch = await report(api, db, call, rid, f, chat, now)
            elif chat and not f.get(STATUS):
                patch = {STATUS: "Bogʻlangan · " + groups[chat]}
            elif not chat and f.get(STATUS, "").startswith("Bogʻlangan"):
                patch = {STATUS: "Guruhni qayta tekshiring"}
            else:
                patch = {}
            if patch and any(f.get(k) != v for k, v in patch.items()):
                update(api, rid, patch)
        except Exception as exc:  # noqa: BLE001 - isolate each record, fail run after the remaining checks
            errors += 1
            print("project", rid, type(exc).__name__)
    print(now.isoformat(), "records", len(projects), "queue", len(queue), "linked", linked, "errors", errors)
    if groups.get(TEAM) == "Loyihalar | Jon.Branding":
        await alerts(api, db, call, queue, now)
    else:
        raise RuntimeError("Team group unavailable")
    if errors:
        raise RuntimeError("Partial SLA run")


async def alerts(api, db, call, queue, now):
    for rid, f, chat in queue:
        if chat:
            mid = await review_chat(db, call, rid, chat, now)
            if mid and due(now):
                text = f"Javobni tekshiring · {f[NAME]} · https://t.me/c/{str(chat)[4:]}/{mid}"
                await deliver(db, call, TEAM, f"question:{chat}:{mid}", text, True)
    if not due(now) or now.hour not in (10, 16):
        return
    slot = now.strftime("%Y-%m-%d %H")
    if db.execute("SELECT 1 FROM sends WHERE id=?", (slot,)).fetchone():
        return
    people = rows(api, "Jamoa", ["Ism"])
    lines = []
    for rid, f, chat in queue:
        control = f.get(CONTROL, "")
        if not f.get(READY) and control.startswith("Muddat bor / Keyingi aloqa"):
            continue
        pm = ", ".join(people.get(p, {}).get("Ism", "?") for p in f.get("PM", [])) or "PM yoʻq"
        priority = any(word in control for word in ("Bugun", "Yaqin", "Aloqa kerak"))
        group = "" if chat else " · guruhni aniqlang"
        lines.append((0 if priority else 1,
                      f"{pm[:24]} · {f.get(NAME, '?')[:45]} · {control[:58]}{group}"))
    if lines:
        lines.sort()
        start = (now.toordinal() * 2 + int(now.hour == 16)) * 8
        hot = [s for p, s in lines if p == 0]
        other = [s for p, s in lines if p]
        if other:
            start %= len(other)
            other = other[start:] + other[:start]
        detail = "\n".join((hot + other)[:10])
        summary = ""
        if now.weekday() == 4 and now.hour == 16:
            missing = sum(not f.get("PM") for _, f, _ in queue)
            dates = sum("Sana yoʻq" in f.get(CONTROL, "") for _, f, _ in queue)
            groups = sum(bool(chat) for _, _, chat in queue)
            summary = f"\nJuma · Guruhlar {groups}/{len(queue)}, PMsiz {missing}, sanasiz {dates}."
        text = (f"SLA {slot}:00 · {len(lines)} ta yozuvni tekshiring. "
                f"Sana oʻtgan boʻlsa, haqiqiy holatni aniqlang.{summary}\n{detail}\nToʻliq roʻyxat {TABLE}")
        await deliver(db, call, TEAM, slot, text, True)


async def main():
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    from scripts.oisha_mcp_server import _airtable

    directory = Path.home() / ".local/state/oisha-sla"
    load_routes(directory)
    db = sqlite3.connect(directory / "ledger.sqlite")
    db.execute("CREATE TABLE IF NOT EXISTS sends(id TEXT PRIMARY KEY, state TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS reports(rid TEXT PRIMARY KEY, chat INTEGER, day TEXT, body TEXT)")
    server = StdioServerParameters(command=sys.executable,
                                   args=["-m", "scripts.run_telegram_mcp_agent", "--agent", "codex"])
    async with stdio_client(server) as (read, write), ClientSession(read, write) as session:
        await session.initialize()

        async def call(name, **args):
            result = await session.call_tool(name, args)
            if result.isError:
                raise RuntimeError(name)
            return result.content[0].text

        await monitor(_airtable(), db, call, datetime.now(TZ))


if __name__ == "__main__":
    asyncio.run(main())
