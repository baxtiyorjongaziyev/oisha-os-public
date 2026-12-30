"""Bitta kontaktning oʻtkazib yuborilgan eski suhbatlarini tahlil qiladi: natija faqat bitim kartasiga yoziladi.

Guruhga xabar, vazifa, teg, maydon yoki etap oʻzgarishi va baza yozuvi boʻlmaydi. Oxirgi 24 soat odatdagi skanga qoladi.
Egasi soʻraganda qoʻlda ishga tushadi. Jurnalda faqat suhbat vaqti, davomiyligi va holati chiqadi.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import re
import sys
from datetime import date, datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

MARK = "Oisha-OS: eski suhbat tahlili"  # jonli tahlil belgisi emas: vazifa yopuvchi uni yangi dalil deb olmaydi
MIN_SECONDS = 10
_ID = re.compile(r"\bID: (\S+)")


def called_at(note: Dict[str, Any]) -> datetime:
    from src.time_utils import get_local_timezone

    return datetime.fromtimestamp(int(note.get("created_at") or 0), get_local_timezone())


def label(note: Dict[str, Any], seconds: int) -> str:
    return f"{called_at(note):%d.%m.%Y %H:%M} ({seconds // 60}:{seconds % 60:02d})"


def done_ids(notes: List[Dict[str, Any]]) -> set[str]:
    """Kartada tahlili bor suhbatlar: jonli skan yozgani ham, shu skript yozgani ham."""
    texts = (str((note.get("params") or {}).get("text") or "") for note in notes)
    return {found for text in texts if "[AI_CALL_ANALYSIS]" in text or MARK in text for found in _ID.findall(text)}


def pick(analyzer: Any, calls: List[Dict[str, Any]], done: set[str], since: date, until: date,
         now: datetime) -> List[Tuple[Dict[str, Any], str, int]]:
    """Oraliqdagi, yozuvi bor va tahlilsiz suhbatlar, eskisidan yangisiga."""
    rows = []
    for note in sorted(calls, key=lambda item: int(item.get("created_at") or 0)):
        when, seconds = called_at(note), analyzer._extract_call_duration_seconds(note)
        call_id = analyzer._extract_call_id(note, 0, "")
        fits = since <= when.date() <= until and when < now - timedelta(hours=24) and seconds >= MIN_SECONDS
        if fits and call_id not in done and analyzer._find_audio_url(note):
            rows.append((note, call_id, seconds))
    return rows


def talked_before(analyzer: Any, calls: List[Dict[str, Any]], note: Dict[str, Any]) -> bool:
    """Shu suhbatdan oldin mijoz bilan gaplashilganmi. Birinchi suhbat qayta aloqa deb baholanmaydi."""
    start = int(note.get("created_at") or 0)
    return any(int(item.get("created_at") or 0) < start
               and analyzer._extract_call_duration_seconds(item) >= MIN_SECONDS for item in calls)


class CallOnlyContext:
    """Karta maʼlumoti ataylab berilmaydi, model esa buni "kartada yoʻq" deb yozmasligi kerak."""

    def __init__(self, is_follow_up: bool) -> None:
        self.is_follow_up = is_follow_up

    def format_crm_prompt_block(self) -> str:
        return (
            "Bu eski suhbat. CRM, izoh, Telegram va Instagram maʼlumotlari bu tahlilga ataylab berilmadi. "
            "Faqat transkripsiyaga tayaning. Byudjet, izoh yoki yozishma yoʻqligi haqida HECH NARSA yozmang."
        )


def freeze_clock(when: datetime) -> None:
    """"Ertaga" suhbat boʻlgan kunga nisbatan hisoblanadi, bugunga emas."""
    from src.services.call_analytics import helpers, scorer

    helpers.get_local_now = scorer.get_local_now = lambda: when


def build_note(analyzer: Any, analysis: Dict[str, Any], transcript: str, call_id: str, title: str) -> str:
    # Bugungi CRM holati eski suhbatga tegishli emas, shu sabab kontekst bloki yozilmaydi.
    clean = {**analysis, "omnichannel_context": None}
    body = analyzer._build_amocrm_note(analysis=clean, transcript_snippet=transcript)
    return f"{MARK}, {title} | ID: {call_id}\n" + body.split("\n", 1)[-1]


async def analyze(analyzer: Any, note: Dict[str, Any], seconds: int,
                  follow_up: bool) -> Optional[Tuple[str, Dict[str, Any]]]:
    from src.services.call_analytics.helpers import _transcript_impossible_for_duration

    url = analyzer._find_audio_url(note)
    recovery = {"note": note} if (note.get("params") or {}).get("source") == "moizvonkiru" else {}
    audio = await analyzer._fetch_audio_bytes(url, **recovery)
    if not audio or len(audio[0]) > analyzer.max_audio_mb * 1024 * 1024:
        return None
    manager = await analyzer._resolve_manager_name(note.get("responsible_user_id"))
    transcript = await analyzer._transcribe_inline(*audio, manager_name=manager)
    if not transcript or _transcript_impossible_for_duration(transcript, seconds):
        return None
    freeze_clock(called_at(note))
    context = CallOnlyContext(follow_up)
    analysis = await analyzer.analyze_transcript(transcript, duration_seconds=seconds, omnichannel_context=context)
    return None if not analysis or analysis.get("_analysis_failed") else (transcript, analysis)


async def find_lead(amocrm: Any, contact_id: int) -> Tuple[int, List[int]]:
    """(izoh yoziladigan bitim, kontaktning barcha bitimlari)."""
    from src.services.call_analytics.contact_routing import choose_lead

    linked = await amocrm.get_contact_linked_leads(contact_id)
    leads = [await amocrm.get_lead(int(item["id"])) for item in linked]
    lead, several_open = choose_lead(leads) if all(leads) else (None, False)
    if lead is None or several_open:
        raise RuntimeError("bitim aniq emas")
    return int(lead["id"]), [int(item["id"]) for item in leads]


async def run(analyzer: Any, contact_id: int, since: date, until: date, live: bool,
              say: Callable[[str], Any] = print) -> int:
    """Tahlil boʻlmay qolgan suhbatlar soni."""
    from src.time_utils import get_local_now

    amocrm = analyzer.amocrm
    lead_id, all_leads = await find_lead(amocrm, contact_id)
    calls = await amocrm.get_notes("contacts", entity_id=contact_id, note_types=["call_in", "call_out"])
    if amocrm.last_error:
        raise RuntimeError("qoʻngʻiroqlar oʻqilmadi")
    done: set[str] = set()
    for item in all_leads:  # tahlil boshqa bitim kartasida ham turgan boʻlishi mumkin
        done |= done_ids(await amocrm.get_lead_notes(item))
        if amocrm.last_error:
            raise RuntimeError("karta oʻqilmadi")
    rows, left = pick(analyzer, calls, done, since, until, get_local_now()), 0
    say(f"Tahlilsiz suhbat: {len(rows)}")
    for note, call_id, seconds in rows:
        title, state = label(note, seconds), "kutmoqda"
        if live:
            try:
                found = await analyze(analyzer, note, seconds, talked_before(analyzer, calls, note))
                text = build_note(analyzer, found[1], found[0], call_id, title) if found else ""
                saved = bool(text) and bool(await asyncio.to_thread(amocrm.add_lead_note, lead_id, text))
                state = "yozildi" if saved else ("kartaga yozilmadi" if text else "tahlil boʻlmadi")
            except Exception as exc:  # noqa: BLE001 - xato matnida mijoz maʼlumoti boʻlishi mumkin
                state = f"xato {type(exc).__name__}"
            left += state != "yozildi"
        say(f"{title}: {state}")
    return left


def quiet_stdout() -> Callable[[str], Any]:
    """Ilova jurnali (structlog) stdoutʼga suhbat parchasini yozishi mumkin: u yopiladi, faqat hisobot chiqadi."""
    report = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(os.open(os.devnull, os.O_WRONLY), 1)
    return lambda line: print(line, file=report, flush=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--contact", type=int, required=True)
    parser.add_argument("--since", type=date.fromisoformat, required=True)
    parser.add_argument("--until", type=date.fromisoformat, required=True)
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()

    from scripts.prod.receipt_read_check import load_service_env

    load_service_env()
    say = quiet_stdout()
    logging.disable(logging.CRITICAL)
    try:
        from src.services.core.call_analyzer import CallAnalyzer
        from src.services.core.crm.amocrm_sync import AmoCRMSync

        analyzer = CallAnalyzer(amocrm=AmoCRMSync(), db=None)
        return 1 if asyncio.run(run(analyzer, args.contact, args.since, args.until, args.live, say)) else 0
    except Exception as exc:  # noqa: BLE001
        say(f"toʻxtadi: {type(exc).__name__}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
