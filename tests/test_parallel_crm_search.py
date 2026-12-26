"""Board search over synthetic deals and contacts."""
import asyncio

import pytest

from tests.test_parallel_crm import lead, store as store


@pytest.fixture
def filled(store):
    def contact(number, name, phone=None, **extra):
        fields = [{"field_code": "PHONE", "values": [{"value": phone}]}] if phone else None
        asyncio.run(store.upsert("contacts", {"id": number, "name": name, "custom_fields_values": fields, **extra}, 1))

    def deal(number, name, *contacts, **extra):
        links = {"contacts": [{"id": item} for item in contacts]}
        asyncio.run(store.upsert("leads", lead(number, name=name, _embedded=links, **extra), 1))

    contact(1, "Oʻktam Sinov", "+998 (00) 111-22-33")
    contact(2, "Синов Мижоз", "998002223344")
    contact(3, "Oʻchirilgan", "998003334455", is_deleted=True)
    contact(4, "100% yangi")
    deal(11, "Logo", 1)
    deal(12, "Бренд", 2)
    deal(13, "Eski", 3)
    deal(14, "Ikki kontakt", 1, 4)
    deal(15, "Yoʻq", 1, is_deleted=True)
    deal(16, "Kontaktsiz")
    return store


@pytest.mark.parametrize("query,expected", [
    ("logo", [11]), ("  LOGO ", [11]), ("бренд", [12]), ("БРЕНД", [12]),
    ("oʻktam", [14, 11]), ("O'KTAM", [14, 11]), ("синов", [12]), ("мижоз", [12]),
    ("111 22 33", [14, 11]), ("+998 00 111-22-33", [14, 11]), ("2223344", [12]),
    ("998003334455", []), ("oʻchirilgan", []), ("100%", [14]), ("%", [14]), ("_", []),
    ("1122", []), ("topilmaydi", []), ("", [16, 14, 13, 12, 11]),
])
def test_deals_are_found_by_name_contact_and_phone(filled, query, expected):
    rows, total = asyncio.run(filled.entities("leads", query=query))
    assert ([row["id"] for row in rows], total) == (expected, len(expected))


def test_other_lists_still_search_their_own_name(filled):
    rows, _ = asyncio.run(filled.entities("contacts", query="синов"))
    assert [row["id"] for row in rows] == [2]


def test_search_never_compares_every_contact_with_every_deal(store):
    phone = [{"field_code": "PHONE", "values": [{"value": "+998000000001"}]}]
    contacts = [{"id": i, "name": "Mijoz", "custom_fields_values": phone} for i in range(1, 1501)]
    deals = [lead(i, name="Bitim", _embedded={"contacts": [{"id": i}]}) for i in range(1, 1501)]
    asyncio.run(store.upsert_many("contacts", contacts, 1))
    asyncio.run(store.upsert_many("leads", deals, 1))
    ticks = iter(range(20))  # 20 million SQLite steps; a nested loop needs far more
    store.pool.conn.set_progress_handler(lambda: next(ticks, None) is None, 1_000_000)
    assert asyncio.run(store.entities("leads", query="998000000001"))[1] == 1500
