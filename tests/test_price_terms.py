"""Synthetic contract statements. No network or database required."""
import pytest

from src.services.core.finance.price_terms import parse_total, split_declaration


@pytest.mark.parametrize("message, expected", [
    (" PRJ-123 \nKelishilgan   narx: 400 USD ", ("prj-123", "kelishilgan narx: 400 usd")),
    ("Namuna — Logo\nKelishilgan narx: 500–600 USD?", ("namuna — logo", "kelishilgan narx: 500–600 usd?")),
    ("PRJ-123\n1,5 mln so‘mga kelishdik.", ("prj-123", "1,5 mln soʻmga kelishdik.")),
    ("Agreed price: $500", ("", "agreed price: $500")),
    ("Namuna\nContract total: $50\nAgreed price: $60", ("namuna", "contract total: $50\nagreed price: $60")),
    ("400 USD", None),
])
def test_split_declaration_before_judging_the_price(message, expected):
    assert split_declaration(message) == expected


@pytest.mark.parametrize("prefix", ["Other", "PRJ-123", "PRJ-123\nNamuna"])
def test_direct_reply_cannot_switch_the_target_project(prefix):
    assert parse_total(f"{prefix} Kelishilgan narx: 700 USD", direct=True) is None
    assert parse_total(f"{prefix}\n700 USD ga kelishdik", direct=True) is None
    assert parse_total(f"{prefix}\n700 USD", direct=True) is None


@pytest.mark.parametrize("message, expected", [
    ("PRJ-123\nKelishilgan narx: 1 500 000 soʻm", (1500000, "UZS")),
    ("Namuna — Logo. Kelishilgan narxi 1,5 mln so‘m.", (1500000, "UZS")),
    ("Loyiha: Namuna\n💵 Shartnoma summasi — 880.000 UZS", (880000, "UZS")),
    ("PRJ-123 Jami loyiha narxi: $400", (400, "USD")),
    ("Loyihaning umumiy narxi: 2\u00a0000\u00a0000 so\x27m", (2000000, "UZS")),
    ("Namuna | Сумма договора: 1,25 млн сум", (1250000, "UZS")),
    ("Келишилган нарх: 850 000 сўм", (850000, "UZS")),
    ("Contract total: USD 900", (900, "USD")),
    ("Agreed price: 950 dollars", (950, "USD")),
    ("PRJ-123\nMijoz bilan 400 dollarga kelishdik.", (400, "USD")),
    ("1,5 mln soʻmga kelishdik", (1500000, "UZS")),
])
def test_agreed_price_has_explicit_currency(message, expected):
    assert parse_total(message) == expected


@pytest.mark.parametrize("message, expected", [
    ("400 USD", (400, "USD")),
    ("$400", (400, "USD")),
    ("400$ toʻliq", (400, "USD")),
    ("Toʻliq: 400 dollar", (400, "USD")),
    ("1 500 000 soʻm", (1500000, "UZS")),
    ("1,5 mln soʻm", (1500000, "UZS")),
    ("1.5 million UZS", (1500000, "UZS")),
])
def test_only_a_requested_direct_answer_can_omit_the_label(message, expected):
    assert parse_total(message) is None
    assert parse_total(message, direct=True) == expected


@pytest.mark.parametrize("message", [
    "", "Toʻliq", "Narxi 400 USD", "Kelishilgan narx: 500", "Kelishilgan narx: 800 EUR",
    "PRJ-012 avans 300 USD", "Toʻlov 700 USD", "Jami toʻlov: 400 USD", "Byudjet: $500",
    "Kelishilgan narx: $100 yoki $200", "Kelishilgan narx: 400-500 USD",
    "Kelishilgan narx: 400\n000 USD", "Kelishilgan narx: 400 USD\n500",
    "200\nKelishilgan narx: 400 USD", "Avans $80\nKelishilgan narx: 400 USD",
    "Kelishilgan narx: 400 USD\nqoldiq 200 USD", "Kelishilgan narx: 400 USD?",
    "Taxminiy kelishilgan narx: 400 USD", "Not agreed price: 400 USD",
    "Не согласованная цена: 400 USD", "Eski kelishilgan narx 400 USD",
    "Kelishilgan narx: 100 USD edi", "Chegirma bilan kelishilgan narx 400 USD",
    "Kelishilgan narx: 1.5 USD", "Kelishilgan narx: 1,5 soʻm",
    "Kelishilgan narx: 10,00,000 soʻm", "Kelishilgan narx: 4 50 USD",
    "Kelishilgan narx: -400 USD", "Kelishilgan narx: 0 UZS", "$400 USD",
    "400 USD emas", "400 USD + QQS", "400 USD 50", "Kelishilgan narx: 500.25 USD",
    "Kelishilgan narx: 400 USD/oy", "Shartnoma summasi: 12345678901234567890 USD",
    "USD Kelishilgan narx 400 UZS", "200\n400 USD ga kelishdik", "400 ga kelishdik",
    "Taxminan 400 dollarga kelishdik", "400–500 USD ga kelishdik",
    "Kelishilgan narx: 100 000 000 000 000 UZS",
])
def test_unclear_statements_are_never_money(message):
    assert parse_total(message) is None
    assert parse_total(message, direct=True) is None
