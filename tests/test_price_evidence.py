"""Synthetic catalogue and fake Telegram history. Never open a live session."""
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.services.core.crm.tg_amo_bridge import accounts
from src.services.core.finance import price_evidence as pe
from src.services.core.finance import price_store as store

NOW = datetime(2026, 1, 9, 10, tzinfo=UTC)
SINCE = NOW - timedelta(days=7)
RID, OTHER = "recAAAAAAAAAAAAAA", "recBBBBBBBBBBBBBB"
SELLER = "recCCCCCCCCCCCCCC"
AUTHORS = {1: "", 2: SELLER, 3: "recDDDDDDDDDDDDDD", 4: ""}
TITLE = "Namuna — Logotip"
TOTAL = "Kelishilgan narx: 550 USD"
TEXT = f"PRJ-321\n{TOTAL}"


def project(rid=RID, title=TITLE, code="PRJ-321", service="Logo", **extra):
    fields = {store.NAME: title, store.CODE: code, store.SERVICES: [service], store.SELLER: [SELLER]}
    return {"id": rid, "fields": {**fields, **extra}}


ROW = project()
PATENT = project(OTHER, "Namuna — Patent", "PRJ-322", "Patent")


def evidence(text=TEXT, author=1, route="", message=7):
    return pe.Evidence(-3, message, author, NOW, text, route)


def select(*messages, row=ROW, others=()):
    return pe.select(row, [row, *others], AUTHORS, list(messages))


@pytest.mark.parametrize("prefix", [
    "PRJ-321", "Loyiha: PRJ-321", "PRJ-321 · Namuna - Logotip", "Namuna – Logotip",
    "Loyiha nomi: NAMUNA — LOGOTIP", "Loyiha: Namuna\nXizmat: Logo",
    "👤 Mijoz / Loyiha: Namuna\nXizmat turi: logotip",
])
def test_exact_code_or_title_or_unambiguous_service(prefix):
    msg = evidence(f"{prefix}\n{TOTAL}")
    assert select(msg, others=[PATENT]) == (550, "USD", msg)
    assert select(msg, row=PATENT, others=[ROW]) is None


@pytest.mark.parametrize("prefix", [
    "", "Namuna", "PRJ-3210", "PRJ-321 PRJ-322", "PRJ-321 Boshqa — Logotip",
    "PRJ-321 Namuna — Patent", "Boshqa — Logotip", "Loyiha: Namuna\nXizmat: Patent",
    "Loyiha: Namuna\nXizmat: click", "Loyiha: Boshqa\nXizmat: Logo", "Namuna\nXizmat: Logo",
])
def test_no_partial_or_inconsistent_project_match(prefix):
    assert select(evidence(f"{prefix}\n{TOTAL}")) is None


@pytest.mark.parametrize("title, second", [
    (TITLE, "Namuna — Logotip"),
    (TITLE, "namuna - logotip"),
    ("Oʻrnak — Logo", "O‘rnak — Logo"),
])
def test_priced_namesake_still_blocks_title_match(title, second):
    row = project(title=title)
    twin = project(OTHER, second, "PRJ-323", **{store.PRICE: 555})
    assert select(evidence(f"{second}\n{TOTAL}"), row=row, others=[twin]) is None
    assert select(evidence(), row=row, others=[twin]) == (550, "USD", evidence())


@pytest.mark.parametrize("code", ["PRJ-321", "prj-321"])
def test_duplicate_project_code_never_selects(code):
    assert select(evidence(), others=[project(OTHER, "Boshqa", code)]) is None


def test_author_must_be_officer_owner_or_assigned_seller():
    for author in (1, 2, 4):
        msg = evidence(author=author)
        assert select(msg) == (550, "USD", msg)
    assert select(evidence(author=2), row=project(**{store.SELLER: []})) is None
    assert select(evidence(author=3)) is None
    assert select(evidence(author=6)) is None
    assert select(evidence(), evidence("PRJ-321 Agreed price: $910", author=3)) == (550, "USD", evidence())


@pytest.mark.parametrize("other", [
    "Kelishilgan narx: $551", "Agreed price: 550 UZS", "Kelishilgan narx: 550–650 USD",
    "Shartnoma summasi: 550 USD?", "Contract total: 750", "Agreed price: $550\nAvans: $100",
])
def test_conflicting_or_uncertain_terms_block_selection_in_both_orders(other):
    new = evidence(f"{TITLE}\n{other}", author=2, message=8)
    assert select(evidence(), new) is None
    assert select(new, evidence()) is None


def test_repeated_consistent_amount_and_unrelated_messages():
    repeated = evidence("Loyiha: Namuna\nXizmat: Logo\nShartnoma summasi: $550", author=2, message=9)
    other = evidence("PRJ-322 Agreed price: $560")
    result = select(evidence(), other, repeated, others=[PATENT])
    assert result[:2] == (550, "USD")
    assert result[2] in (evidence(), repeated)


def test_verified_route_scopes_an_unlabelled_project_but_still_requires_explicit_total():
    msg = evidence(TOTAL, route=RID)
    assert select(msg) == (550, "USD", msg)
    assert select(evidence("550 USD", route=RID)) is None
    assert select(evidence("PRJ-322 Agreed price: $640", route=RID)) is None
    assert select(evidence(route=OTHER)) is None
    assert select(evidence(TOTAL)) is None
    assert select(evidence(f"Loyiha: {TOTAL}", route=RID)) is None


@pytest.mark.parametrize("correction", [
    evidence("PRJ-321 narxi oʻzgardi"),
    evidence("Namuna - Logotip shartnomasi bekor qilindi"),
    evidence("Summa xato", route=RID),
    evidence("PRJ-321 Other — Logo\nAgreed price: $700"),
])
def test_revision_or_mislabelled_project_vetoes_an_older_declaration(correction):
    assert select(evidence(), correction) is None
    assert select(evidence(), evidence("PRJ-322 bekor qilindi")) is not None


def message(mid, raw=TEXT, author=1, when=NOW, **kwargs):
    return SimpleNamespace(id=mid, sender_id=author, raw_text=raw, date=when, **kwargs)


class History:
    def __init__(self):
        self.chats = {}
        self.requests = []
        self.get_entity = AsyncMock(return_value=SimpleNamespace(title="Test client", broadcast=False))

    async def iter_messages(self, chat, limit):
        self.requests.append((chat, limit))
        for item in self.chats.get(chat, [])[:limit]:
            yield item


@pytest.mark.asyncio
async def test_history_filters_untrusted_messages_and_bounds_by_time():
    client = History()
    client.chats[-3] = [
        message(11, author=99), message(10, fwd_from=object()), message(9, via_bot_id=33),
        message(8, "PRJ-321 Avans 550 USD"), message(7), message(6, None),
        message(5, when=SINCE), message(4, when=SINCE - timedelta(seconds=1)),
    ]
    records = await pe._history(client, -3, AUTHORS, SINCE)
    assert [r.message for r in records] == [7, 5]
    assert records[0] == evidence()
    assert records[1].when == SINCE


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["No", "Нет", "Yoʻq", "Notoʻgʻri", "❌", None])
async def test_rejection_reply_vetoes_declaration_during_collection(reply):
    client = History()
    client.chats[-3] = [message(8, reply, author=2, reply_to_msg_id=7), message(7)]
    messages = await pe._history(client, -3, AUTHORS, SINCE)
    assert select(*messages) is None
    client.chats[-3][0].reply_to_msg_id = 6
    unrelated = await pe._history(client, -3, AUTHORS, SINCE)
    assert select(*unrelated)[:2] == (550, "USD")


@pytest.mark.asyncio
async def test_history_does_not_mistake_a_partial_window_for_complete_evidence(monkeypatch):
    client = History()
    monkeypatch.setattr(pe, "_LIMIT", 2)
    client.chats[-3] = [message(4), message(3), message(2, author=99)]
    with pytest.raises(ValueError):
        await pe._history(client, -3, AUTHORS, SINCE)
    client.chats[-3][-1] = message(2, when=SINCE - timedelta(seconds=1))
    assert len(await pe._history(client, -3, AUTHORS, SINCE)) == 2


@pytest.fixture
def telegram(monkeypatch):
    history = History()
    staff = [
        SimpleNamespace(active=active, role=role, tg_user_id=uid, airtable_record_id=rid)
        for uid, role, active, rid in [
            (2, "seller", True, SELLER), (3, "seller", False, SELLER),
            (6, "designer", True, SELLER), (7, "seller", True, None),
        ]
    ]
    monkeypatch.setattr(accounts, "OWNER", SimpleNamespace(get_client=lambda: history))
    monkeypatch.setattr(pe, "get_active_staff", lambda: staff)
    monkeypatch.setattr(pe, "settings", SimpleNamespace(OWNER_ID=4, CRM_SALES_REPORT_GROUP_ID=-2))
    monkeypatch.setattr(pe, "project_destination", lambda: (-3, None))
    history.routes = {}
    monkeypatch.setattr(pe, "_routes", lambda: history.routes)
    return history


@pytest.mark.asyncio
async def test_telegram_uses_running_client_active_staff_and_verified_private_route(telegram):
    telegram.routes[RID] = [-4, "Test client", TITLE]
    telegram.chats[-4] = [message(7, TOTAL, author=2)]
    telegram.chats[-1] = [message(9, author=3), message(8, author=6)]
    authors, messages = await pe.telegram([ROW], NOW, -1, 1)
    assert authors == {1: "", 2: SELLER, 4: ""}
    assert sorted(chat for chat, _ in telegram.requests) == [-4, -3, -2, -1]
    assert len(messages) == 1 and messages[0].project == RID and messages[0].chat == -4
    assert pe.select(ROW, [ROW], authors, messages) == (550, "USD", messages[0])


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["missing", "wrong_project", "wrong_title", "shared", "internal", "dm", "broadcast"])
async def test_unverified_optional_routes_never_confer_identity(telegram, case):
    if case != "missing":
        telegram.routes[RID] = [-4, "Test client", TITLE]
    if case == "wrong_project":
        telegram.routes[RID][2] = "Old name"
    elif case == "wrong_title":
        telegram.routes[RID][1] = "Wrong chat"
    elif case == "shared":
        telegram.routes[OTHER] = [-4, "Test client", "Other project"]
    elif case == "internal":
        telegram.routes[RID][0] = -1
    elif case == "dm":
        telegram.routes[RID][0] = 11
    elif case == "broadcast":
        telegram.get_entity.return_value.broadcast = True
    telegram.chats[-4] = [message(7, TOTAL)]
    _, messages = await pe.telegram([ROW], NOW, -1, 1)
    assert not messages
    assert sorted(chat for chat, _ in telegram.requests) == [-3, -2, -1]


@pytest.mark.asyncio
async def test_unreachable_private_route_only_blocks_its_own_project(telegram):
    telegram.routes[RID] = [-4, "Test client", TITLE]
    telegram.get_entity.side_effect = OSError("unavailable")
    telegram.chats[-1] = [message(10), message(9, "PRJ-322 Agreed price: $680")]
    rows = [ROW, PATENT]
    authors, messages = await pe.telegram(rows, NOW, -1, 1)
    assert pe.select(ROW, rows, authors, messages) is None
    assert pe.select(PATENT, rows, authors, messages)[:2] == (680, "USD")


@pytest.mark.asyncio
async def test_revision_without_currency_is_retained_and_blocks_old_price(telegram):
    telegram.chats[-1] = [message(10, "PRJ-321 narx xato"), message(8)]
    authors, messages = await pe.telegram([ROW], NOW, -1, 1)
    assert len(messages) == 2
    assert pe.select(ROW, [ROW], authors, messages) is None


@pytest.mark.asyncio
async def test_no_client_does_not_create_a_new_telegram_session(monkeypatch):
    monkeypatch.setattr(accounts, "OWNER", SimpleNamespace(get_client=lambda: None))
    with pytest.raises(RuntimeError):
        await pe.telegram([ROW], NOW, -1, 1)
