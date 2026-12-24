"""Bosqich SLA dry-run: amoCRMdan oʻqiydi, hech narsa yubormaydi/yozmaydi, natijani chop etadi.

Hetzner: ./venv/bin/python scripts/stage_sla_dry_run.py
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


async def main() -> None:
    from src import config
    from src.services.core.crm.amocrm.sync import AmoCRMSync
    from src.services.core.crm.stage_sla import format_signals, run_stage_sla
    from src.time_utils import get_local_now

    amo = AmoCRMSync(config.AMOCRM_SUBDOMAIN, config.AMOCRM_CLIENT_ID, config.AMOCRM_CLIENT_SECRET, config.AMOCRM_REDIRECT_URL)
    amo._load_token()
    now = get_local_now()
    if now.hour < 9:
        now = now.replace(hour=9, minute=0)
    res = await run_stage_sla(amo, None, None, now, mode="shadow")
    sigs = res["signals"]
    print(f"Signallar: {len(sigs)}")
    for kind in sorted({s.kind for s in sigs}):
        print(f"  {kind}: {sum(1 for s in sigs if s.kind == kind)}")
    print("\n=== RAHBAR SIGNALI ===\n" + (format_signals(sigs, "jonbranding") or "-"))
    for slug, text in res["reports"].items():
        print(f"\n=== HISOBOT: {slug} ===\n{text}")


if __name__ == "__main__":
    asyncio.run(main())
