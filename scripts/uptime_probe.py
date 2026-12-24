#!/usr/bin/env python3
"""Tashqi kuzatuv (external uptime) uchun holat mashinasi.

`.github/workflows/external-uptime.yml` har 10 daqiqada GitHub serveridan
Hetznerʻni tekshiradi va natijani shu skriptga beradi. Skript oldingi holatni
(JSON fayl, actions/cache orqali saqlanadi) oʻqiydi va faqat holat OʻZGARGANDA
Telegram uchun xabar matnini qaytaradi:

- biror tekshiruv ketma-ket ``FAIL_STREAK`` marta yiqilsa — "toʻxtadi" xabari;
- oldin xabar berilgan tekshiruv yana ishlasa — "tiklandi" xabari.

Server ichidagi ``oisha-watchdog`` servislarni qayta ishga tushiradi va oʻzi
ham xabar beradi. Bu skriptning vazifasi — server butunlay oʻchganda yoki
watchdogʻning oʻzi oʻlganda ham sizga xabar yetkazish.

Kirish (env):
    HEALTH_CODE      — ``/healthz`` HTTP kodi ("000" = ulanmadi)
    SSH_OK           — "true" boʻlsa SSH ulandi
    SERVICES_OUTPUT  — SSH natijasi, har qatorda ``unit=holat``
    STATE_FILE       — holat fayli yoʻli (oʻqiladi)
    STATE_OUT        — yangi holat yoziladigan fayl (standart: STATE_FILE).
                       Workflow uni Telegram xabari yetgandan keyingina
                       STATE_FILE ustiga koʻchiradi, aks holda xabar yoʻqolmaydi.
    GITHUB_OUTPUT    — boʻlsa, ``message`` shu faylga yoziladi
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

FAIL_STREAK = 2

LABELS: Dict[str, str] = {
    "server": "Hetzner server (SSH ulanmadi)",
    "api": "Oisha API (oisha.jonbranding.uz/healthz)",
    "oisha": "Oisha (oisha.service)",
    "openclaw-gateway": "Mr.Jon (openclaw-gateway.service)",
    "hermes-gateway": "Amina (hermes-gateway.service)",
}
SERVICE_UNITS = ("oisha", "openclaw-gateway", "hermes-gateway")


def parse_services(output: str) -> Dict[str, str]:
    """``unit=holat`` qatorlarini lugʻatga aylantiradi."""
    states: Dict[str, str] = {}
    for line in (output or "").splitlines():
        unit, sep, state = line.strip().partition("=")
        if sep and unit:
            states[unit.strip()] = state.strip()
    return states


def collect_checks(health_code: str, ssh_ok: bool, services_output: str) -> Dict[str, bool]:
    """Har bir tekshiruv uchun ``True`` (ishlayapti) yoki ``False``.

    SSH ulanmasa servislar holati nomaʼlum — ular natijaga qoʻshilmaydi,
    faqat ``server`` yiqilgan deb belgilanadi.
    """
    checks = {"api": str(health_code).strip() == "200", "server": ssh_ok}
    if ssh_ok:
        states = parse_services(services_output)
        for unit in SERVICE_UNITS:
            checks[unit] = states.get(unit) == "active"
    return checks


def load_state(path: Path) -> Dict[str, object]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {}


def step(
    state: Dict[str, object], checks: Dict[str, bool]
) -> Tuple[Dict[str, object], List[str], List[str]]:
    """Yangi holat, yangi yiqilganlar va tiklanganlar roʻyxatini qaytaradi."""
    streaks = dict(state.get("streaks") or {})
    alerted = set(state.get("alerted") or [])
    down: List[str] = []
    recovered: List[str] = []
    for key, ok in checks.items():
        if ok:
            streaks[key] = 0
            if key in alerted:
                alerted.discard(key)
                recovered.append(key)
            continue
        streaks[key] = int(streaks.get(key) or 0) + 1
        if streaks[key] >= FAIL_STREAK and key not in alerted:
            alerted.add(key)
            down.append(key)
    return {"streaks": streaks, "alerted": sorted(alerted)}, down, recovered


def build_message(down: List[str], recovered: List[str]) -> str:
    lines: List[str] = []
    if down:
        lines.append("🔴 Tashqi kuzatuv: toʻxtadi")
        lines += [f"• {LABELS.get(k, k)}" for k in down]
    if recovered:
        if lines:
            lines.append("")
        lines.append("🟢 Tashqi kuzatuv: tiklandi")
        lines += [f"• {LABELS.get(k, k)}" for k in recovered]
    return "\n".join(lines)


def run(env: Optional[Dict[str, str]] = None) -> str:
    env = dict(os.environ if env is None else env)
    state_file = Path(env.get("STATE_FILE") or "uptime-state/state.json")
    checks = collect_checks(
        env.get("HEALTH_CODE", "000"),
        env.get("SSH_OK", "").strip().lower() == "true",
        env.get("SERVICES_OUTPUT", ""),
    )
    new_state, down, recovered = step(load_state(state_file), checks)
    out_file = Path(env.get("STATE_OUT") or state_file)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(json.dumps(new_state, ensure_ascii=False), encoding="utf-8")
    message = build_message(down, recovered)
    print(json.dumps({"checks": checks, "down": down, "recovered": recovered}))
    out = env.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write("message<<UPTIME_EOF\n" + message + "\nUPTIME_EOF\n")
    return message


if __name__ == "__main__":
    run()
    sys.exit(0)
