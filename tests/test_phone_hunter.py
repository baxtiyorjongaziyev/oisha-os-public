"""Unit tests for context-aware phone extraction, amoCRM contact binding, scanner, and seller replies."""
from __future__ import annotations

import sqlite3
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from unittest.mock import patch

import pytest

from src.handlers.missing_phone_reply import register_missing_phone_reply_handlers
from src.services.core.crm.phone_hunter import (
    OWNER_DEAL_CONTACT,
    OWNER_OTHER_CARD,
    OWNER_SELF,
    ChatTurn,
    PhoneOwnership,
    SharedContactMeta,
    apply_ownership_to_amocrm,
    bind_phone_to_lead,
    classify_phones_in_context,
    extract_candidate_phones,
    find_lead_by_prompt_msg,
    recover_phone_from_dm_history,
    resolve_deal_seller,
    scan_and_enrich_missing_phones,
    scan_chat_history_for_phones,
)
from src.services.core.crm.seller_field import SELLER_FIELD_ID


class FakePool:
    """Async SQLite pool wrapper matching `database_pool` execute/commit contract."""

    def __init__(self) -> None:
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute(
            "CREATE TABLE hunter_keys (key TEXT PRIMARY KEY, lead_id INTEGER, reserved_at INTEGER, updated_at INTEGER NOT NULL)"
        )
        self.conn.execute(
            "CREATE TABLE hunter_candidates (id INTEGER PRIMARY KEY AUTOINCREMENT, lead_id INTEGER, external_id TEXT)"
        )
        self.conn.execute(
            "CREATE TABLE lead_assignments (lead_id INTEGER PRIMARY KEY, employee_name TEXT, state TEXT)"
        )

    async def execute(self, query: str, params: Optional[list] = None) -> List[Dict[str, Any]]:
        cur = self.conn.execute(query, params or [])
        rows = cur.fetchall()
        return [dict(r) for r in rows] if rows else []

    async def commit(self) -> None:
        self.conn.commit()


class FakeAmoCRM:
    def __init__(self) -> None:
        self.subdomain = "jonbranding"
        self.leads: Dict[int, Dict[str, Any]] = {}
        self.contacts: Dict[int, Dict[str, Any]] = {}
        self.notes: Dict[int, List[str]] = {}
        self.tasks: List[Dict[str, Any]] = []
        self._next_cid = 7000

    async def get_lead(self, lead_id: int) -> Optional[Dict[str, Any]]:
        return self.leads.get(int(lead_id))

    async def get_leads(self, limit: int = 250, page: int = 1, with_contacts: bool = False, **kwargs: Any) -> List[Dict[str, Any]]:
        if page > 1:
            return []
        return list(self.leads.values())[:limit]

    async def search_leads(self, query: str, limit: int = 5) -> List[Dict[str, Any]]:
        q = query.lower().lstrip("@")
        out = []
        for lead in self.leads.values():
            tags = [t["name"].lower() for t in (lead.get("_embedded") or {}).get("tags") or []]
            if q in str(lead.get("name") or "").lower() or any(q in tg for tg in tags):
                out.append(lead)
        return out[:limit]

    async def get_contact_details_async(self, contact_id: int, **kwargs: Any) -> Optional[Dict[str, Any]]:
        return self.contacts.get(int(contact_id))

    async def find_contacts_by_phone_async(self, phone: str) -> List[Dict[str, Any]]:
        tail = "".join(ch for ch in phone if ch.isdigit())[-9:]
        found = []
        for c in self.contacts.values():
            for f in c.get("custom_fields_values") or []:
                for v in f.get("values") or []:
                    if "".join(ch for ch in str(v.get("value") or "") if ch.isdigit())[-9:] == tail:
                        found.append(c)
        return found

    async def find_contacts_by_query_async(self, query: str) -> List[Dict[str, Any]]:
        q = query.lower().lstrip("@")
        return [c for c in self.contacts.values() if q in str(c.get("name") or "").lower()]

    def create_contact(self, name: str, phone: str) -> int:
        self._next_cid += 1
        cid = self._next_cid
        self.contacts[cid] = {
            "id": cid,
            "name": name,
            "custom_fields_values": [{"field_code": "PHONE", "values": [{"value": phone, "enum_code": "MOB"}]}],
        }
        return cid

    async def add_phone_to_contact_async(self, contact_id: int, phone: str) -> bool:
        c = self.contacts.get(int(contact_id))
        if not c:
            return False
        c.setdefault("custom_fields_values", []).append(
            {"field_code": "PHONE", "values": [{"value": phone, "enum_code": "MOB"}]}
        )
        return True

    async def link_contact_to_lead_async(self, lead_id: int, contact_id: int) -> bool:
        lead = self.leads.get(int(lead_id))
        if not lead:
            return False
        emb = lead.setdefault("_embedded", {})
        emb.setdefault("contacts", []).append({"id": int(contact_id)})
        return True

    async def patch_lead(self, lead_id: int, payload: Dict[str, Any]) -> bool:
        lead = self.leads.get(int(lead_id))
        if not lead:
            return False
        lead.update(payload)
        return True

    def add_lead_note(self, lead_id: int, text: str) -> bool:
        self.notes.setdefault(int(lead_id), []).append(text)
        return True

    async def get_lead_notes(self, lead_id: int) -> List[Dict[str, Any]]:
        return [{"params": {"text": t}} for t in self.notes.get(int(lead_id), [])]

    async def create_task(self, element_id: int, text: str, complete_till: int) -> bool:
        self.tasks.append({"lead_id": int(element_id), "text": text, "due": complete_till})
        return True


def test_extract_candidate_phones_rejects_cards_inn_and_internal_staff():
    text = (
        "Karta: 8600 0000 0000 0003, STIR: 201234567, bitim #59900010, "
        "korporativ: +998330001002, mijoz raqami: 970001056"
    )
    phones = extract_candidate_phones(text)
    assert phones == ["+998970001056"]


@pytest.mark.asyncio
async def test_jonibek_dm_history_recovers_self_phone():
    """Exact regression for Jonibek Testov screenshot: manager asked phone, user replied 970001056."""
    turns = [
        ChatTurn("manager", "Boʻladi win win boʻladigan boʻlsa barterga ishlaymiz."),
        ChatTurn("client", "Boʻladi", "Jonibek Testov"),
        ChatTurn("manager", "Telefon raqamizni yozib yuborez batafsil gaplashib olardik"),
        ChatTurn("client", "970001056", "Jonibek Testov"),
        ChatTurn("client", "Gaplashib oldik", "Jonibek Testov"),
    ]
    found = await scan_chat_history_for_phones(
        turns, sender_id=200000003, sender_name="Jonibek Testov"
    )
    assert len(found) == 1
    assert found[0].phone == "+998970001056"
    assert found[0].owner_kind == OWNER_SELF

    class _MemDB:
        async def get_recent_messages(self, user_id: int, limit: int = 30):
            return [
                {"role": "model", "parts": [{"text": "Telefon raqamizni yozib yuborez"}]},
                {"role": "user", "parts": [{"text": "970001056"}]},
            ]

    recovered = await recover_phone_from_dm_history(
        sender_id=200000003, sender_name="Jonibek", db=_MemDB()
    )
    assert recovered == "+998970001056"


@pytest.mark.asyncio
async def test_shared_foreign_contact_classified_as_deal_contact():
    shared = SharedContactMeta(phone="+998901234567", first_name="Alisher", last_name="Karimov", user_id=999)
    items = await classify_phones_in_context(
        current_text="",
        recent_turns=[],
        sender_id=111,
        sender_name="Jonibek",
        shared_contact=shared,
    )
    assert len(items) == 1
    assert items[0].owner_kind == OWNER_DEAL_CONTACT
    assert items[0].person_name == "Alisher Karimov"


@pytest.mark.asyncio
async def test_bind_phone_to_standalone_lead_creates_contact_links_and_renames():
    crm = FakeAmoCRM()
    pool = FakePool()
    crm.leads[59900011] = {
        "id": 59900011,
        "name": "DM Lead: Jonibek",
        "status_id": 87609514,
        "_embedded": {"contacts": [], "tags": [{"name": "hunter:telegram_dm"}, {"name": "tg:@jtestov"}]},
    }
    await pool.execute(
        "INSERT INTO hunter_keys(key, lead_id, reserved_at, updated_at) VALUES (?, ?, NULL, 1)",
        ["ext:tg:200000003", 59900011],
    )
    await pool.commit()

    ownership = PhoneOwnership(
        phone="+998970001056",
        owner_kind=OWNER_SELF,
        person_name="Jonibek Testov",
        source="chat_reply",
    )
    res = await apply_ownership_to_amocrm(
        crm,
        ownership,
        sender_id=200000003,
        username="jtestov",
        sender_name="Jonibek",
        db_pool=pool,
    )
    assert res.ok is True
    assert res.action == "created_and_linked"
    assert crm.leads[59900011]["name"] == "DM Lead: Jonibek (+998970001056)"
    linked_cids = [c["id"] for c in crm.leads[59900011]["_embedded"]["contacts"]]
    assert res.contact_id in linked_cids
    rows = await pool.execute("SELECT lead_id FROM hunter_keys WHERE key=?", ["phone:+998970001056"])
    assert rows[0]["lead_id"] == 59900011


@pytest.mark.asyncio
async def test_other_card_routes_phone_to_matching_amocrm_card():
    crm = FakeAmoCRM()
    crm.contacts[801] = {"id": 801, "name": "Sardor", "custom_fields_values": []}
    crm.leads[1001] = {
        "id": 1001,
        "name": "DM Lead: Jonibek",
        "status_id": 87609514,
        "_embedded": {"contacts": [], "tags": [{"name": "tg:@jtestov"}]},
    }
    crm.leads[2002] = {
        "id": 2002,
        "name": "Organic Food — Sardor",
        "status_id": 87609514,
        "_embedded": {"contacts": [{"id": 801}], "tags": []},
    }

    ownership = PhoneOwnership(
        phone="+998991112233",
        owner_kind=OWNER_OTHER_CARD,
        person_name="Sardor",
        target_hint="Organic Food",
        role_note="asoschi",
        source="ai_context",
    )
    res = await apply_ownership_to_amocrm(
        crm,
        ownership,
        sender_id=200000003,
        username="jtestov",
        sender_name="Jonibek",
    )
    assert res.ok is True
    assert res.lead_id == 2002
    assert res.contact_id == 801
    assert crm.contacts[801]["custom_fields_values"][0]["values"][0]["value"] == "+998991112233"


@pytest.mark.asyncio
async def test_scanner_auto_recovers_and_prompts_assigned_seller_once(_daytime):
    crm = FakeAmoCRM()
    pool = FakePool()
    # 1) Recoverable from deal title
    crm.leads[59900012] = {
        "id": 59900012,
        "name": "ClickOne | Автоконтакт +998910001044",
        "status_id": 87609514,
        "_embedded": {"contacts": [], "tags": []},
    }
    # 2) Anonymous call with internal SIM tag — must NOT attach internal SIM; no seller -> alerts General topic
    crm.contacts[59900013] = {"id": 59900013, "name": "Anon", "custom_fields_values": []}
    crm.leads[59900014] = {
        "id": 59900014,
        "name": "Call to Номер не определен (Answered)",
        "status_id": 87609514,
        "_embedded": {"contacts": [{"id": 59900013}], "tags": [{"name": "+998330001002"}, {"name": "Outgoing"}]},
    }
    # 3) Seller-assigned deal (Sigmon enum 1390507) with no phone anywhere -> must alert Sigmona once
    crm.leads[59900010] = {
        "id": 59900010,
        "name": "DM Lead: Behzod",
        "status_id": 87609514,
        "custom_fields_values": [{"field_id": SELLER_FIELD_ID, "values": [{"enum_id": 1390507, "value": "Sigmon"}]}],
        "_embedded": {"contacts": [], "tags": [{"name": "hunter:telegram_dm"}, {"name": "tg:@behzodtestov"}]},
    }
    assert await resolve_deal_seller(crm.leads[59900010], pool) == "sigmona"

    sent_messages: List[Dict[str, Any]] = []

    class _FakeBotRuntime:
        async def send_message(self, chat_id: int, text: str, **kwargs: Any):
            msg_id = 4240 + len(sent_messages) + 1
            sent_messages.append({"chat_id": chat_id, "text": text, "msg_id": msg_id, **kwargs})
            return SimpleNamespace(message_id=msg_id)

    summary1 = await scan_and_enrich_missing_phones(
        crm, db_pool=pool, bot_runtime=_FakeBotRuntime()
    )
    summary2 = await scan_and_enrich_missing_phones(
        crm, db_pool=pool, bot_runtime=_FakeBotRuntime()
    )

    assert summary1.auto_recovered == 1
    assert (59900012, "+998910001044") in summary1.recovered_leads
    assert crm.contacts[59900013]["custom_fields_values"] == []
    assert summary1.seller_prompts_sent == 1
    assert summary1.general_prompts_sent == 1
    assert summary2.seller_prompts_sent == 0  # 24h cooldown dedup
    assert summary2.general_prompts_sent == 0

    general_msg = next(m for m in sent_messages if m["message_thread_id"] is None)
    seller_msg = next(m for m in sent_messages if m["message_thread_id"] == 2976)
    assert "#59900014" in general_msg["text"]
    assert "@behzodtestov" in seller_msg["text"]
    assert "#59900010" in seller_msg["text"]

    stored = await find_lead_by_prompt_msg(pool, seller_msg["chat_id"], seller_msg["msg_id"])
    assert stored is not None and stored["lead_id"] == 59900010


@pytest.mark.asyncio
async def test_seller_reply_handler_writes_phone_into_amocrm_contact():
    crm = FakeAmoCRM()
    pool = FakePool()
    crm.leads[59900010] = {
        "id": 59900010,
        "name": "DM Lead: Behzod",
        "status_id": 87609514,
        "_embedded": {"contacts": [], "tags": [{"name": "tg:@behzodtestov"}]},
    }

    registered: List[Any] = []

    class _FakeRouter:
        def register(self, handler: Any, predicate: Any) -> None:
            registered.append((handler, predicate))

    dispatcher = SimpleNamespace(message=_FakeRouter())
    register_missing_phone_reply_handlers(
        dispatcher,
        get_amocrm_client=lambda: crm,
        is_admin=lambda uid: False,
        group_ids_getter=lambda: {-1009000001001},
    )
    assert len(registered) == 1
    handler, predicate = registered[0]

    replies: List[str] = []

    async def _reply(txt: str, **kwargs: Any) -> None:
        replies.append(txt)

    prompt_msg = SimpleNamespace(
        message_id=4242,
        text="📞 Telefon raqami yoʻq sdelka — Sigmona\n• Bitim: DM Lead: Behzod (#59900010)",
        caption=None,
    )
    seller_msg = SimpleNamespace(
        chat=SimpleNamespace(id=-1009000001001, type="supergroup"),
        from_user=SimpleNamespace(id=7100000002, is_bot=False, first_name="Sigmona", username="SigmonJonbranding"),
        text="Behzod Testov 90 555 66 77",
        caption=None,
        contact=None,
        reply_to_message=prompt_msg,
        reply=_reply,
    )

    with patch("src.database_pool.db_pool", pool):
        assert await predicate(seller_msg) is True
        await handler(seller_msg)

    assert len(replies) == 1
    assert "+998905556677" in replies[0]
    assert "#59900010" in replies[0]
    linked = crm.leads[59900010]["_embedded"]["contacts"]
    assert len(linked) == 1
    created_contact = crm.contacts[linked[0]["id"]]
    assert created_contact["name"] == "Behzod Testov"
    assert created_contact["custom_fields_values"][0]["values"][0]["value"] == "+998905556677"


def _seller_lead(lead_id: int) -> Dict[str, Any]:
    return {
        "id": lead_id,
        "name": f"DM Lead: Test {lead_id}",
        "status_id": 87609514,
        "custom_fields_values": [{"field_id": SELLER_FIELD_ID, "values": [{"enum_id": 1390507}]}],
        "_embedded": {"contacts": [], "tags": []},
    }


class _RecordingRuntime:
    def __init__(self, fail_times: int = 0) -> None:
        self.fail_times = fail_times
        self.sent: List[Dict[str, Any]] = []

    async def send_message(self, chat_id: int, text: str, **kwargs: Any):
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("telegram down")
        self.sent.append({"chat_id": chat_id, "text": text, **kwargs})
        return SimpleNamespace(message_id=100 + len(self.sent))


@pytest.fixture
def _daytime():
    base = "src.services.core.crm.phone_hunter."
    with patch(base + "scanner.is_quiet_hours", return_value=False), patch(
        base + "seller_notify.is_quiet_hours", return_value=False
    ):
        yield


@pytest.mark.parametrize(
    "text",
    ["500000000", "STIR raqami 201234567", "telegram user 901234567", "byudjet 501234567 soʻm", "$ 501234567", "UZS 501234567"],
)
def test_extract_rejects_sums_and_labelled_ids(text):
    assert extract_candidate_phones(text) == []


@pytest.mark.parametrize("text", ["Vohid 901234567", "Rashid: 90 123 45 67", "901234567 Sumaya"])
def test_extract_keeps_phone_after_name_ending_with_id(text):
    assert extract_candidate_phones(text) == ["+998901234567"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "notes",
    [
        ["Manba: Raʼno (hamkor, +998901112233) tavsiyasi"],
        ["Tavsiya qildi: Ali\nTel: +998901112233"],
        ["Tel: +998901112233", "Tel: +998904445566"],
    ],
)
async def test_scanner_skips_third_party_or_ambiguous_note_phones(notes):
    crm = FakeAmoCRM()
    crm.leads[1] = {"id": 1, "name": "Networking", "status_id": 1, "_embedded": {"contacts": []}}
    crm.notes[1] = list(notes)
    summary = await scan_and_enrich_missing_phones(crm, db_pool=FakePool())
    assert summary.auto_recovered == 0
    assert crm.contacts == {}


@pytest.mark.asyncio
async def test_seller_prompt_goes_to_topic_and_send_failure_creates_no_task(_daytime):
    crm, pool = FakeAmoCRM(), FakePool()
    crm.leads = {1: _seller_lead(1), 2: _seller_lead(2)}
    runtime = _RecordingRuntime(fail_times=1)

    first = await scan_and_enrich_missing_phones(crm, db_pool=pool, bot_runtime=runtime)
    assert first.seller_prompts_sent == 1  # one failed lead does not abort the others
    assert [t["lead_id"] for t in crm.tasks] == [2]

    await scan_and_enrich_missing_phones(crm, db_pool=pool, bot_runtime=runtime)
    assert [t["lead_id"] for t in crm.tasks] == [2, 1]
    rows = await pool.execute("SELECT task_created FROM missing_phone_alerts")
    assert [r["task_created"] for r in rows] == [1, 1]
    assert {m["message_thread_id"] for m in runtime.sent} == {2976}
    assert all("reply_to" not in m for m in runtime.sent)


@pytest.mark.asyncio
async def test_failed_contact_batch_aborts_pass_without_prompts(_daytime):
    crm = FakeAmoCRM()
    lead = _seller_lead(1)
    lead["_embedded"]["contacts"] = [{"id": 5}]
    crm.leads = {1: lead}
    crm.base_url = "https://example.test"
    crm._get_headers = lambda: {}
    crm._load_token = lambda: None
    runtime = _RecordingRuntime()
    with patch(
        "src.services.core.crm.phone_hunter.scanner.requests.get",
        return_value=SimpleNamespace(status_code=429),
    ), pytest.raises(RuntimeError):
        await scan_and_enrich_missing_phones(crm, db_pool=FakePool(), bot_runtime=runtime)
    assert runtime.sent == [] and crm.tasks == []


@pytest.mark.asyncio
async def test_pool_commit_turns_rust_panic_into_regular_exception():
    from src.database_pool import DatabasePool

    class _Panic(BaseException):
        pass

    class _Conn:
        def commit(self) -> None:
            raise _Panic("Option::unwrap() on None")

        def close(self) -> None:
            pass

    pool = object.__new__(DatabasePool)
    pool._connection = _Conn()
    with pytest.raises(RuntimeError, match="database_pool_commit_failed"):
        await pool.commit()
    assert pool._connection is None
