"""Render an offline Uzbek dashboard from the private server snapshot."""
import datetime as dt
import html
import json
import sys


def usage_table(data):
    rows = []
    for item in data.get("usage") or []:
        keys = ("role", "task", "provider", "model", "attempts", "ok", "limited", "input_tokens",
                "output_tokens", "reported_usd", "unpriced", "unmetered")
        cells = [html.escape(str(item[k])) if item.get(k) is not None else "—" for k in keys]
        rows.append("<tr><td>" + "</td><td>".join(cells) + "</td></tr>")
    if not rows:
        return "<p>AI sarfi boʻyicha maʼlumot mavjud emas.</p>"
    return ("<h2>AI Gateway · oxirgi 24 soat</h2><p>Faqat xizmat orqali oʻtgan soʻrovlar. "
            "USD faqat provayder qaytargan xarajatni koʻrsatadi.</p>"
            "<section style='overflow:auto'><table><thead><tr><th>Bot</th><th>Vazifa</th>"
            "<th>Provayder</th><th>Model</th><th>Urinish</th><th>HTTP 200</th><th>429</th>"
            "<th>Kirish</th><th>Chiqish</th><th>USD</th><th>Narxsiz</th><th>Tokensiz</th>"
            "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></section>")


def render(data):
    when = dt.datetime.fromisoformat(data["as_of"]).astimezone(dt.timezone(dt.timedelta(hours=5)))
    rows = []
    for name in ("Amina", "Oisha", "Mr.Jon"):
        bot = data["bots"].get(name) or {}
        events = bot.get("events") or {}
        values = [bot.get("memory_mib"), events.get("rate_limit_lines"), events.get("timeout_lines"),
                  events.get("failed_reply_lines"), events.get("stalled_lines")]
        cells = "".join(f"<td>{int(n) if n is not None else '—'}</td>" for n in values)
        state = html.escape(str(bot.get("active") or "—"))
        rows.append(f"<tr><th>{name}</th><td>{state}</td>{cells}</tr>")
    pending = data.get("pending_calls")
    queue = str(int(pending)) if pending is not None else "maʼlumot yoʻq"
    return f"""<!doctype html><html lang="uz"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>JonBranding · Botlar</title><style>
body{{font:16px/1.55 system-ui;background:#f6f7f9;color:#122434;margin:7vw auto;padding:0 4vw;max-width:1080px}}
small{{letter-spacing:.13em;font-weight:650;color:#00614f}}h1{{font-size:clamp(28px,4vw,48px);margin:.4em 0}}
section{{overflow:auto;background:white;border:1px solid #dae0e4;border-radius:16px}}
table{{border-collapse:collapse;width:100%;text-align:right;font-variant-numeric:tabular-nums}}
td,th{{padding:20px 16px;border-bottom:1px solid #e6eaee}}th:first-child{{text-align:left}}
thead{{font-size:14px;color:#526479}}p{{color:#475866}}td:nth-child(2){{font-weight:600}}
</style><small>JONBRANDING / HETZNER</small><h1>Botlar holati</h1>
<p>{when:%d.%m.%Y · %H:%M} Toshkent vaqti · Oxirgi 15 daqiqadagi log satrlari</p>
<section><table><thead><tr><th>Bot</th><th>Xizmat</th><th>RAM, MiB</th><th>Limit</th>
<th>Vaqt tugadi</th><th>Javob xatosi</th><th>Qotib qolish</th></tr></thead>
<tbody>{"".join(rows)}</tbody></table></section>
<p>Telefoniya navbati — {queue}</p>
<p>Bir urinish bir nechta satrga yozilishi mumkin. Chiziq maʼlumot yetishmasligini bildiradi.
Xizmat faolligi Telegram orqali javob yetib kelganini tasdiqlamaydi.</p>{usage_table(data)}</html>"""


if __name__ == "__main__":
    sys.stdout.buffer.write(render(json.load(sys.stdin)).encode("utf-8"))
