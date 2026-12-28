"""Fictional cards and catalogue rows. No external writes."""
import pytest

from src.services.core.finance import price_store as store
from src.services.core.finance.project_intake import Draft, decide, from_card, make

SELLER = "recAAAAAAAAAAAAAA"
OTHER = "recBBBBBBBBBBBBBB"
PID = "recCCCCCCCCCCCCCC"
DRAFT = Draft("Namuna", "Logo", SELLER)


def row(title="Namuna — Logo", service="Logo", seller=SELLER, stage="", rid=PID):
    return {"id": rid, "fields": {
        store.NAME: title, store.SERVICES: [service], store.SELLER: [seller], store.STAGE: stage,
    }}


@pytest.mark.parametrize(("caption", "name", "service"), [
    ("#kirim #NBU\n👤 Mijoz /SINOV Loyiha:NAMUNA\nXizmat:Moshina dizayn\n🧾 To’lov turi: click",
     "NAMUNA", "Car wrap"),
    ("#kirim #naqd\n👤 Mijoz: Sinovchi opa – Namuna matolari\n🧾 To’lov turi: Logotip",
     "Namuna matolari", "Logo"),
    ("#kirim\n👤 Mijoz / Loyiha: Namuna\n🧾 To’lov turi: ekspert tekshiruvi", "Namuna", "Naming check"),
    ("💰 TOʻLOV TASDIQLASH\nMijoz: Namuna\nToʻlov turi: patentlash", "Namuna", "Patent"),
    ("#KIRIM\nLoyiha nomi: Namuna\nXizmat turi: Packaging design", "Namuna", "Packaging design"),
])
def test_cards(caption, name, service):
    assert from_card(caption, SELLER) == Draft(name, service, SELLER)


def test_manual_confirmation_uses_same_identity_as_card():
    assert DRAFT.title == "Namuna — Logo"
    assert make(" NAMUNA ", "logotip", OTHER).key == DRAFT.key
    assert make("Namuna", "Patent", SELLER).key != DRAFT.key
    assert make("Namuna", "Logo", "bad") is None


@pytest.mark.parametrize("body", [
    "Mijoz: Namuna\nXizmat: Logo",
    "#chiqim\nMijoz: Namuna\nXizmat: Logo",
    "#kirim #chiqim\nMijoz: Namuna\nXizmat: Logo",
    "#kirim\nMijoz: Namuna\nToʻlov turi: Click",
    "#kirim\nMijoz: Namuna\nXizmat: Logo\nToʻlov turi: Patent",
    "#kirim\nMijoz: Namuna\nXizmat: Logo\nXizmat: Nomaʼlum",
    "#kirim\nMijoz: Namuna\nLoyiha: Boshqa\nXizmat: Logo",
    "#kirim\nMijoz: Namuna\nXizmat: Logo + Patent",
    "#kirim\nMijoz: Namuna\nXizmat: Logo\n+ Patent",
    "#kirim\nMijoz: Namuna\nXizmat: Logo\nPatent",
])
def test_reject_unverified_or_conflicting_structure(body):
    assert from_card(body, SELLER) is None


@pytest.mark.parametrize("client", [
    "", "??", "Mijoz", "nomaʼlum", "Mijoz A", "Yangi mijoz", "Ak", "123456", "Sinovchi aka",
    "https://example.org", "Namuna\nBoshqa", "Namuna — Logo", "Namuna / Boshqa", "Namuna?", "PRJ-88",
    "Opa", "Korsatilmagan", "Anonim",
])
def test_no_vague_clients(client):
    assert make(client, "logo", SELLER) is None


def test_distinct_and_compatible_records():
    assert decide(DRAFT, []) == "create"
    patent = row("Namuna — Patent", "Patent", rid=OTHER)
    assert decide(DRAFT, [patent]) == "create"
    assert decide(DRAFT, [row("Namuna - Logotip"), patent]) == PID
    assert decide(DRAFT, [row("Boshqa — Logo")]) == "create"
    for service in ("Billboard", "Marketing", "3D", "Social Media Design"):
        item = make("Namuna", service, SELLER)
        assert decide(item, [row(item.title, service)]) == PID


def test_near_names_cannot_hide_a_new_service_or_select_another_brand():
    older = [row("Namunna — Patent", "Patent", rid=OTHER),
             row("Namunalar — Patent tekshiruvi", "Naming check", rid=SELLER)]
    assert decide(DRAFT, older) == "create"
    assert decide(DRAFT, [*older, row()]) == PID
    assert decide(DRAFT, [row("Namunna — Logo")]) == "ask"


@pytest.mark.parametrize("rows", [
    [row(seller=OTHER)], [row(stage="Toʻxtatilgan")], [row(stage="Yakunlangan")],
    [row("Namuna - Patent", "Logo")], [row("Namuna - Logo + Patent")],
    [row(), row(rid=OTHER)], [row("Namuna Matolari — Logo")],
    [row("Namunna — Logo")], [row("Sinovchi opa - Namuna — Logo")],
    [row("Namauna — Logo"), row()], [row(rid="invalid")],
    [{"id": PID, "fields": {store.NAME: "Namuna — Logo"}}],
])
def test_no_creation_or_guess_for_possible_duplicates(rows):
    assert decide(DRAFT, rows) == "ask"
