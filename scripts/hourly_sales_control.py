"""Oisha server hourly KPI report. Missing CRM evidence stays unknown."""
import argparse
import asyncio
import os
import sys
from pathlib import Path
from datetime import datetime, timedelta
from html import escape

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.daily_sales_calls_report import (
    TASHKENT, _api_url, send_telegram, split_message,
)
from src.private_identity import real_id
from src.services.call_analytics.call_arrival import call_key, late_calls, load_seen, save_seen
from src.services.call_analytics.moizvonki_roster import (
    load_excludes, load_roster, unmapped_accounts,
)
from src.services.call_analytics.sales_control import (
    FIRST_CONTACT_MIN, UNASSIGNED, SellerCrm, fetch_crm_outcomes, phone_summary,
)
from src.services.call_analytics.seller_ownership import OWNERSHIP_DAYS, ownership_mode, run_ownership
from src.services.call_analytics.stale_leads import run_stale
from src.services.call_analytics.talk_stage import (
    WINDOW_DAYS, load_outcomes, run_talk_stage, talk_stage_mode,
)
import requests


def fetch(start, end):
    rows, seen, offset = [], set(), 0
    for _ in range(200):
        response = requests.post(_api_url(os.environ.get('MOIZVONKI_DOMAIN')),
            json={'user_name': os.environ['MOIZVONKI_EMAIL'],
                  'api_key': os.environ['MOIZVONKI_API_KEY'], 'action': 'calls.list',
                  'from_date': start, 'to_date': end, 'max_results': 100,
                  'from_offset': offset, 'supervised': 1}, timeout=45)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict) or not isinstance(data.get('results'), list) or data.get('error'):
            raise ValueError('Moizvonki response incomplete')
        for call in data['results']:
            key = call_key(call)
            if key not in seen:
                seen.add(key)
                if start <= int(call.get('start_time') or 0) < end:
                    rows.append(call)
        if not data.get('results_remains'):
            return rows
        nxt = int(data.get('results_next_offset') or 0)
        if nxt <= offset or not data['results']:
            raise ValueError('Moizvonki pagination incomplete')
        offset = nxt
    raise ValueError('Moizvonki page limit reached')


AMO_LEAD_URL = 'https://jonbranding.amocrm.ru/leads/detail/'
MAX_PENDING = 8


def _crm_lines(row, plan=True):
    """amoCRM natijasi qatorlari; row=None -> tekshirilmagan."""
    if row is None:
        return ['Uchrashuv: tekshirilmagan / 3. Sotuv: tekshirilmagan / 1 (amoCRM oʻqilmadi).']
    lines = []
    if plan:
        lines.append(f"Uchrashuv: {row.meetings}/3 · Sotuv: {row.sales}/1 (amoCRM, bugun bosqichga oʻtgan).")
    elif row.meetings or row.sales:
        lines.append(f"Uchrashuv: {row.meetings} · Sotuv: {row.sales}.")
    if row.new_leads:
        avg = row.avg_touch
        avg_txt = f" · oʻrtacha {avg:.0f} daq." if avg is not None else ''
        fresh_txt = f" · {row.fresh} tasi hali 15 daqiqa ichida" if row.fresh else ""
        lines.append(f"Yangi lidlar: {row.new_leads} · {FIRST_CONTACT_MIN} daqiqada aloqa: {row.fast}/{row.due}{avg_txt}{fresh_txt}")
    for lid, name, mins in row.waiting[:MAX_PENDING]:
        lines.append(f'⚠️ Aloqa kutmoqda: <a href="{AMO_LEAD_URL}{lid}">{escape(name)}</a> — {mins} daq.')
    if len(row.waiting) > MAX_PENDING:
        lines.append(f"… yana {len(row.waiting) - MAX_PENDING} ta lid aloqa kutmoqda")
    return lines


# Timer bilan bir xil (deploy/systemd/oisha-sales-hourly.timer): 13:05 da ishlamaydi.
RUN_HOURS = (10, 11, 12, 14, 15, 16, 17, 18, 19)


def ownership_window_start(end):
    """Oldingi ishga tushish soati: 14:00 da 12:00 dan, birinchi ishda 09:00 dan."""
    prev = [h for h in RUN_HOURS if h < end.hour]
    return end.replace(hour=prev[-1] if prev else 9)


def _lead(lid, name):
    return f'<a href="{AMO_LEAD_URL}{lid}">{escape(name)}</a>'


def ownership_lines(items, display):
    """15 kunlik qoida boʻlimi; items=None -> tekshirilmagan."""
    title = "\n<b>Lid egaligi (15 kun qoidasi)</b>"
    if items is None:
        return [title, "amoCRM oʻqilmadi, tekshirilmagan."]
    if not items:
        return []

    def who(slug):
        return escape(display.get(slug, slug))

    limit = MAX_PENDING * 2
    lines = [title]
    for it in items[:limit]:
        lead = _lead(it.lead_id, it.lead_name)
        if it.kind in ("assigned", "reassigned"):
            was = ("boʻsh edi" + ("" if it.answered else ", qoʻngʻiroq qildi, mijoz koʻtarmadi")) if it.kind == "assigned" else f"{who(it.previous)} edi, {OWNERSHIP_DAYS} kundan ortiq aloqa yoʻq"
            if it.applied:
                lines.append(f"✅ {lead} → {who(it.seller)} ({was}).")
            elif it.failed:
                lines.append(f"❗ {lead}: {who(it.seller)} ga oʻtkazib boʻlmadi ({was}). Qoʻlda oʻzgartiring.")
            else:
                lines.append(f"🔎 {lead}: {who(it.seller)} ga oʻtishi kerak ({was}). Maydon oʻzgartirilmadi.")
        elif it.kind == "kept":
            lines.append(f"ℹ️ {lead}: {who(it.seller)} gaplashdi, lid {who(it.previous)} niki "
                         f"(oxirgi aloqa {it.days} kun oldin). Sotuvchi oʻzgarmadi.")
        elif it.kind == "early_change":
            lines.append(f"⚠️ {lead}: «Sotuvchi» {who(it.previous)} → {who(it.seller)} qoʻlda oʻzgartirildi, "
                         f"lekin oxirgi aloqa {it.days} kun oldin edi ({OWNERSHIP_DAYS} kun oʻtmagan).")
    if len(items) > limit:
        lines.append(f"… yana {len(items) - limit} ta")
    return lines


STALE_HOUR = 10  # 15 kun aloqasiz lidlar kuniga bir marta, ertalabki hisobot bilan


def _mention(slug, display):
    """Sotuvchini Telegramda belgilash; roster mos kelmasa oddiy ism."""
    try:
        from src.services.call_analytics.hourly_roster import find_staff

        staff = find_staff(slug)
        if staff and staff.slug == slug:
            return staff.tg_html_mention()
    except Exception:  # noqa: BLE001 - ism yetarli
        pass
    return escape(display.get(slug, slug))


def stale_messages(p, display, *, publishing=False):
    """15 kun aloqasiz lidlar: har sotuvchiga eslatma va guruhga "kim oladi?". p=None -> []."""
    if p is None:
        return []
    note = "" if p.applied or publishing else "\n(amoCRM izohi yozilmadi: faqat roʻyxat.)"
    instructions = (
        "Bugun soat 17:00 gacha yozishmalarni, qoʻngʻiroqlarni va kelishilgan sanani tekshiring. "
        "Aloqa boʻlmagan va boshqa sana kelishilmagan boʻlsa, mijozga qoʻngʻiroq qiling. "
        "Natijani, aloqa vaqtini va keyingi qadamni CRMga yozing. Tekshiruv uchun xabar havolasini "
        "yoki qoʻngʻiroq qaydini ilova qiling. Bajara olmasangiz, shu muddatgacha sababini shu yerda rahbarga yozing."
    )
    out = []
    for slug, rows in sorted(p.remind.items()):
        lines = ["<b>Eslatma · Aloqa tarixini tekshiring</b>",
                 f"{_mention(slug, display)}, oxirgi {OWNERSHIP_DAYS} kunda CRMda aloqa qaydi topilmadi. "
                 + instructions]
        lines += [f"• {_lead(lid, name)}" for lid, name in rows]
        if p.backlog.get(slug):
            lines.append(f"Yana {p.backlog[slug]} ta shunday lid bor, keyingi kunlarda eslatiladi.")
        out.append("\n".join(lines) + note)
    if p.offer:
        lines = ["<b>Kim oladi? 🙋</b>",
                 "Eslatmadan keyin CRMda yangi aloqa qaydi topilmadi. "
                 "Takror qoʻngʻiroq boʻlmasligi uchun avval shu yerda kim qaysi lidni tekshirishini kelishib oling. "
                 + instructions]
        lines += [f"• {_lead(lid, name)} — avval {escape(display.get(owner, owner))}" for lid, name, owner in p.offer]
        out.append("\n".join(lines) + note)
    return out


def _hm(ts):
    return f"{datetime.fromtimestamp(int(ts), TASHKENT):%H:%M}"


def _minutes(calls):
    return sum(int(c.get('duration') or 0) for c in calls) / 60


def call_lines(day, team_calls, end, late=()):
    """Bitta sotuvchining qoʻngʻiroq qatorlari: ``(qatorlar, oraliqdagi suhbatlar, PhoneSummary)``.

    Roʻyxat boʻsh boʻlsa 0 yozilmaydi: ilova hali yubormagan boʻlishi mumkin.
    """
    ph = phone_summary(day, team_calls)
    if not day:
        return (["Qoʻngʻiroqlar: bugun Moizvonkidan hali maʼlumot kelmadi (bu 0 ta degani emas).",
                 "Qoʻngʻiroq qilgan boʻlsangiz, telefonda «Мои Звонки» ilovasini oching va internetni tekshiring."], [], ph)
    window = ownership_window_start(end)
    label = 'Soatda' if end - window <= timedelta(hours=1) else f"{window:%H:%M}–{end:%H:%M}"
    recent = [c for c in day if int(c.get('start_time') or 0) >= int(window.timestamp())]
    spoken = [c for c in recent if str(c.get('answered')) == '1']
    answered = [c for c in day if str(c.get('answered')) == '1']
    solid = sum(int(c.get('duration') or 0) >= 180 for c in answered)
    lines = [f"{label}: {len(recent)} urinish · {len(spoken)} javobli suhbat · {_minutes(spoken):.1f} daqiqa.",
             f"Kun boshidan: {len(day)} urinish · {len(answered)} javobli · {_minutes(answered):.1f} daqiqa."]
    if late:
        first, last = _hm(late[0]['start_time']), _hm(late[-1]['start_time'])
        when = first if first == last else f"{first}–{last}"
        lines.append(f"⏳ {len(late)} ta qoʻngʻiroq ({when}) ilovadan kechikib keldi, kun hisobiga endi qoʻshildi.")
    lines += [f"Oxirgi kelgan qoʻngʻiroq: {_hm(max(int(c.get('start_time') or 0) for c in day))}.",
              f"Mijozlar: {ph.clients} ta raqam · {ph.reached} tasi bilan gaplashildi"
              + (f" ({ph.recovered} tasi qayta qoʻngʻiroqda)" if ph.recovered else '')
              + f" · {len(ph.pending)} tasi hali javob bermadi.",
              f'≥3 daqiqa: {solid}/50 · qoldi: {max(0,50-solid)}.']
    return lines, spoken, ph


def render(calls, names, end, unmapped=None, crm=None, ownership=(), seen=None):
    """crm: {slug: SellerCrm} yoki None (amoCRM oʻqilmadi). seen: bugungi oldingi hisobot holati."""
    grouped = {}
    for account, name in names.items():
        grouped.setdefault(name, set()).add(account.lower())
    parts = [f'<b>Sotuv nazorati · {end:%d.%m.%Y %H:%M}</b>',
             'Kunlik reja: 50 ta ≥3 daqiqalik suhbat · 3 uchrashuv · 1 sotuv.',
             f"Qoida: yangi lid tushishi bilan {FIRST_CONTACT_MIN} daqiqa ichida qoʻngʻiroq."]
    roster_accounts = {a for accs in grouped.values() for a in accs}
    team_calls = [c for c in calls if str(c.get('user_account', '')).lower() in roster_accounts]
    for name, accounts in grouped.items():
        day = [c for c in calls if str(c.get('user_account', '')).lower() in accounts]
        lines, spoken, ph = call_lines(day, team_calls, end, late_calls(day, seen))
        parts += [f'\n<b>{escape(name)}</b>', *lines]
        slugs = sorted(a.split('@')[0] for a in accounts)
        slug = next((x for x in slugs if crm and x in crm), slugs[0])
        parts += _crm_lines(None if crm is None else crm.get(slug, SellerCrm()))
        for c in spoken:
            who = c.get('client_name') or c.get('client_number') or 'Mijoz nomi noma’lum'
            parts.append(f'• {escape(str(who))} — {int(c.get("duration") or 0)/60:.1f} daq.')
        if ph.pending:
            parts.append('Qayta qoʻngʻiroq qiling:')
            for p in ph.pending[:MAX_PENDING]:
                kind = 'kiruvchi, javobsiz' if p['incoming'] else f"{p['attempts']} urinish"
                parts.append(f"↻ {escape(str(p['name']))} — {kind}, oxirgisi {datetime.fromtimestamp(p['last_ts'], TASHKENT):%H:%M}")
            if len(ph.pending) > MAX_PENDING:
                parts.append(f'… yana {len(ph.pending) - MAX_PENDING} ta')
    orphan = (crm or {}).get(UNASSIGNED)
    if orphan and (orphan.new_leads or orphan.meetings or orphan.sales):
        parts.append('\n<b>Sotuvchi belgilanmagan lidlar</b>')
        parts += _crm_lines(orphan, plan=False)
        for lid, lead_name in orphan.won:
            parts.append(f'❗ Sotuvchisiz sotuv: <a href="{AMO_LEAD_URL}{lid}">{escape(lead_name)}</a> — «Sotuvchi» maydonini toʻldiring.')
    display = {a.split('@')[0]: n for a, n in names.items()}
    parts += ownership_lines(ownership, display)
    if unmapped:
        parts.append('\n<b>Ro‘yxatda yo‘q akkauntlar</b> (hisobotga kirmadi, config/moizvonki_roster.json ga qo‘shing):')
        for account, count in sorted(unmapped.items(), key=lambda item: (-item[1], item[0])):
            parts.append(f'• {escape(account)} — {count} qo‘ng‘iroq')
    parts += ['\nManba: Moizvonki (qoʻngʻiroqlar) va amoCRM Sotuv voronkasi («Sotuvchi» maydoni). '
              'Suhbat davomiyligi sifat yoki sotuv isboti emas.',
              'Tavsiya: har suhbat oxirida keyingi qadam va vaqtni kelishing; bu umumiy tavsiya.']
    return '\n'.join(parts)


def talk_moves(end, mode):
    """Gaplashilgan, lekin «Telefon koʻtarmadi»da qolgan bitimlar; None -> tekshirilmagan."""
    if mode == 'off':
        return []
    try:
        outcomes = asyncio.run(load_outcomes())
        calls = []
        for back in range(WINDOW_DAYS, 0, -7):  # haftalik boʻlak: 14 kun bittada soʻralsa Moizvonki javob bermadi
            since = end - timedelta(days=back)
            span = int(since.timestamp()), int((since + timedelta(days=7)).timestamp())
            try:
                calls += fetch(*span)
            except requests.RequestException:  # Moizvonki baʼzan javob bermaydi: bir marta qayta soʻraladi
                calls += fetch(*span)
    except Exception as exc:  # noqa: BLE001 - asosiy hisobot baribir ketishi kerak
        print(f"Talk stage unavailable: {type(exc).__name__}", file=sys.stderr)
        return None
    return run_talk_stage(calls, outcomes, int(end.timestamp()), mode=mode)


def talk_lines(items):
    if items is None:
        return ['\n<b>Gaplashilgan bitimlar</b>', 'Bosqichlar tekshirilmagan: maʼlumot oʻqilmadi.']
    if not items:
        return []
    lines = ['\n<b>Gaplashilgan bitimlar: «Mazmunli suhbat» bosqichi</b>']
    for it in items:
        mark = '✅' if it.applied else '❗' if it.failed else '🔎'
        tail = ' Oʻtkazib boʻlmadi, qoʻlda oʻtkazing.' if it.failed else ' Oʻtkazildi.' if it.applied else ' Oʻtishi kerak, oʻtkazilmadi.'
        basis = ', telefonni koʻtargan' if not it.meaningful else '' if it.analyzed else ', tahlil yoʻq'
        lines.append(f'{mark} {_lead(it.lead_id, it.lead_name)} — {it.seconds / 60:.1f} daq. suhbat{basis}.{tail}')
    return lines


def _send_sales_message(text):
    for part in split_message(text):
        send_telegram(os.environ['BOT_TOKEN'], str(real_id(-1009000001001)), part, '115')


def _morning_followup(end, display, dry_run):
    mode = "report" if dry_run else ownership_mode()

    def publish(batch):
        for msg in stale_messages(batch, display, publishing=True):
            _send_sales_message(msg)

    plan = run_stale(int(end.timestamp()), display=display, mode=mode,
                     publish=publish if mode == "live" else None, offer_limit=MAX_PENDING * 2,
                     journal=Path('data/shared/stale_delivery.sqlite') if mode == 'live' else None)
    if plan is None:
        print("Stale lead check unavailable", file=sys.stderr)
        return []
    return stale_messages(plan, display) if mode == "report" else []


def _hourly_report(end, names, dry_run):
    day = f"{end:%Y-%m-%d}"
    seen = load_seen(day)
    if not dry_run and seen and seen.until == int(end.timestamp()):
        print('Hourly report already sent')
        return
    start = end.replace(hour=9)
    calls = fetch(int(start.timestamp()), int(end.timestamp()))
    exclude = [os.environ.get('MOIZVONKI_EMAIL', ''), *load_excludes()]
    crm = fetch_crm_outcomes(int(end.replace(hour=0).timestamp()), int(end.timestamp()))
    ownership = []
    if ownership_mode() != 'off':
        account_slugs = {a: a.split('@')[0] for a in names}
        display = {a.split('@')[0]: n for a, n in names.items()}
        mode = ownership_mode() if not dry_run else 'report'
        ownership = run_ownership(calls, account_slugs, int(ownership_window_start(end).timestamp()),
                                  int(end.timestamp()), display=display, mode=mode)
    text = render(calls, names, end, unmapped_accounts(calls, names, exclude), crm, ownership, seen=seen)
    text += '\n'.join(['', *talk_lines(talk_moves(end, 'report' if dry_run and talk_stage_mode() != 'off' else talk_stage_mode()))]).rstrip('\n')
    if dry_run:
        print(text)
        return
    _send_sales_message(text)
    save_seen(day, int(end.timestamp()), calls)
    print('Hourly report sent')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    end = datetime.now(TASHKENT).replace(minute=0, second=0, microsecond=0)
    names = load_roster()
    if not names:
        raise ValueError('Roster unavailable: config/moizvonki_roster.json')
    _hourly_report(end, names, args.dry_run)
    if end.hour == STALE_HOUR and ownership_mode() != 'off':
        display = {a.split('@')[0]: n for a, n in names.items()}
        if args.dry_run:
            for msg in _morning_followup(end, display, True):
                print('\n' + msg)
            return
        try:
            for msg in _morning_followup(end, display, False):
                _send_sales_message(msg)
        except Exception as exc:  # noqa: BLE001 - already delivered the hourly report
            print(f"Morning follow-up failed: {type(exc).__name__}", file=sys.stderr)


if __name__ == '__main__':
    main()
