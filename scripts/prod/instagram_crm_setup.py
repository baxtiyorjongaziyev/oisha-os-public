"""amoCRM bitimlarida «Oisha javobi» maydonini ochadi, bor boʻlsa tegmaydi. Shu nomli bot bor-yoʻqligini ham aytadi.

Faqat egasi rozi boʻlgandan keyin ishga tushiriladi. Repo ochiq: chiqishda faqat raqam va holat boʻladi.
"""
from __future__ import annotations

import sys

import requests

from scripts.prod.instagram_webhook_probe import _env, crm_key

NAME = "Oisha javobi"  # crm_deal.NAME bilan bir xil


def _named(body: dict, kind: str) -> list[dict]:
    return [row for row in (body.get("_embedded") or {}).get(kind) or []
            if " ".join(str(row.get("name") or "").split()).casefold() == NAME.casefold()]


def run(base: str, key: str) -> int:
    headers = {"Authorization": f"Bearer {key}"}
    page, found = 1, []
    while True:  # maydon bor-yoʻqligi aniq bilinmasa, yangisi ochilmaydi
        res = requests.get(f"{base}/leads/custom_fields", params={"limit": 50, "page": page}, headers=headers, timeout=20)
        if res.status_code == 204:
            break
        if res.status_code != 200:
            print("field: HTTP", res.status_code)
            return 1
        body = res.json()
        found += _named(body, "custom_fields")
        if not (body.get("_links") or {}).get("next"):
            break
        page += 1
    created = not found
    if created:
        res = requests.post(f"{base}/leads/custom_fields", json=[{"name": NAME, "type": "textarea"}],
                            headers=headers, timeout=20)
        if res.status_code not in (200, 201):
            print("field create: HTTP", res.status_code)
            return 1
        found = _named(res.json(), "custom_fields")
    print("field:", *(f"id={row['id']} type={row.get('type')} marker={{{{lead.cf.{row['id']}}}}}" for row in found),
          "created" if created else "already there")
    res = requests.get(f"{base}/bots", params={"limit": 250}, headers=headers, timeout=20)
    bots = _named(res.json(), "items") if res.status_code == 200 else []
    print("bot:", res.status_code, *(f"id={row['id']} active={(row.get('settings') or {}).get('active')}" for row in bots))
    return 0


def main() -> int:
    from dotenv import load_dotenv

    load_dotenv(override=True)
    return run(f"https://{_env('AMOCRM_SUBDOMAIN') or 'jonbranding'}.amocrm.ru/api/v4", crm_key())


if __name__ == "__main__":
    sys.exit(main())
