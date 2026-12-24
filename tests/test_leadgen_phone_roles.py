"""Meta forms that ask for the phone twice: Meta's prefilled field and the customer own answer."""
import pytest

from tests.test_leadgen_quota import outage  # noqa: F401  (fixture)

from src.services.core.instagram import leadgen_parser as parser, leadgen_phone

PHONE = "+998900000000"
OTHER = "+998910000001"
TYPED = "telefon_raqamingizni_kiriting"


def field(value, key="phone"):
    return {"name": key, "values": [value]}


def form(native, typed):
    return [field(native), field(typed, key=TYPED), field("Ali", key="ismingizni_yozing")]


@pytest.mark.parametrize("native,typed,phone,extra", [
    # Customer typed another number than the Meta profile: customer's answer wins.
    ("+998 90 000 00 00", "910000001", OTHER, PHONE),
    ("900000000", "910000001", OTHER, PHONE),
    # Typed answer unreadable: Meta's prefilled number is used, typed text kept for the seller.
    (PHONE, "Fermer xoʻjaligi", PHONE, "xato yozilgan: Fermer xoʻjaligi"),
    (PHONE, "910000001, 99 ish raqami", PHONE, "xato yozilgan: 910000001, 99 ish raqami"),
    # Meta prefill broken (11 digits): customer's number is used.
    ("+99890000000", "+998910000001", OTHER, "xato yozilgan: +99890000000"),
    # Invisible direction mark from a phone keyboard is not part of the number.
    (PHONE, "\u200f900000000", PHONE, ""),
    (PHONE, PHONE, PHONE, ""),
])
def test_role_choice_delivers_and_keeps_the_other_answer(native, typed, phone, extra):
    fields, issue = parser.parse_form(form(native, typed))
    assert issue is None
    assert parser._pick_phone(fields) == phone
    assert fields.get(parser.EXTRA_PHONE_KEY, "") == extra
    assert parser.EXTRA_PHONE_KEY not in parser._excluded_leadgen_keys(fields)


@pytest.mark.parametrize("native,typed,issue", [
    ("9", "abc", "invalid_phone"),
    ("", "", None),
])
def test_no_usable_number_still_held(native, typed, issue):
    fields, problem = parser.parse_form(form(native, typed))
    assert problem == issue
    assert not parser._pick_phone(fields)


def test_same_role_conflict_is_still_held():
    data = [{"name": "phone", "values": [PHONE, OTHER]}]
    assert parser.parse_form(data)[1] == "phone_conflict"
    assert leadgen_phone.by_role([], [PHONE, OTHER])[2] == "phone_conflict"


def test_typed_conflict_falls_back_to_prefill_and_lists_both():
    phone, extra, issue = leadgen_phone.by_role([PHONE, OTHER], ["+998930000002"])
    assert issue is None and phone == "+998930000002"
    assert extra == f"{PHONE}; {OTHER}"


@pytest.mark.asyncio
async def test_router_delivers_two_number_form_with_check_tag(outage):
    from tests.test_leadgen_quota import EVENT, MID, router
    from src.services.core.instagram import leadgen_delivery as delivery

    event = dict(EVENT, field_data=[EVENT["field_data"][0], field(PHONE, key="phone_number"),
                                    field(OTHER, key=TYPED)])
    outage.phone = OTHER  # the customer own answer becomes the contact phone
    result = await router.route_leadgen_event(event, "synthetic")
    assert result["ok"]
    assert delivery.is_delivery_complete(MID)
    tags = [c.args[1] for c in outage.amo.add_lead_tag.await_args_list]
    assert "telefon_tekshirilsin" in tags


def test_russian_meta_form_keys_deliver_name_and_phone():
    data = [
        {"name": "полное_имя", "values": ["Ali Valiyev"]},
        {"name": "номер_телефона", "values": [PHONE]},
        {"name": "sizga_qanday_yordam_kerak?", "values": ["Patent"]},
    ]
    fields, issue = parser.parse_form(data)
    assert issue is None
    assert parser._pick_phone(fields) == PHONE
    assert parser._pick_name(fields) == "Ali Valiyev"
    assert fields["sizga_qanday_yordam_kerak"] == "Patent"


def test_cyrillic_question_keeps_its_answer():
    fields, _ = parser.parse_form([field(PHONE), {"name": "Какой у вас бизнес?", "values": ["Savdo"]}])
    assert "Savdo" in fields.values()


@pytest.mark.parametrize("value,phone", [("+901234567", "+998901234567"), ("+90 123 45 67", "+998901234567")])
def test_uz_number_without_country_code_is_completed_and_flagged(value, phone):
    fields, issue = parser.parse_form([field(value), field("Ali", key="full_name")])
    assert issue is None
    assert parser._pick_phone(fields) == phone
    assert "998 qoʻshildi" in fields[parser.EXTRA_PHONE_KEY]


@pytest.mark.parametrize("values", [["+998901234"], ["+123456789"], ["+901234567", "+911234567"]])
def test_other_short_numbers_still_held(values):
    _, issue = parser.parse_form([{"name": "phone", "values": values}])
    assert issue in ("invalid_phone", "phone_conflict")


def test_budget_question_is_not_the_brand_name():
    from src.services.core.instagram.leadgen_custom_fields import FIELD_BRAND_NAME, extract_lead_custom_fields

    fields, _ = parser.parse_form([
        field(PHONE, key="номер_телефона"),
        {"name": "brendni_patentlash_uchun_qancha_mablag‘_ajratdingiz?", "values": ["10_million_so‘m"]},
    ])
    assert all(cf["field_id"] != FIELD_BRAND_NAME for cf in extract_lead_custom_fields(fields))
    fields["brend_nomi"] = "Shirona"
    brand = [cf for cf in extract_lead_custom_fields(fields) if cf["field_id"] == FIELD_BRAND_NAME]
    assert brand[0]["values"][0]["value"] == "Shirona"


def test_unknown_question_with_a_clear_number_is_the_phone():
    data = [{"name": "Ваш номер", "values": ["+998 91 000 00 01"]}, field("Ali", key="ismingizni_yozing")]
    fields, issue = parser.parse_form(data)
    assert issue is None and parser._pick_phone(fields) == OTHER


@pytest.mark.parametrize("key", ["Budjetingiz qancha", "Summa"])
def test_number_shaped_budget_is_not_taken_as_phone(key):
    data = [{"name": key, "values": ["99891000000"]}]
    fields, _ = parser.parse_form(data)
    assert not parser._pick_phone(fields)


def test_two_unknown_number_answers_are_not_guessed():
    data = [{"name": "nomer", "values": [PHONE]}, {"name": "ikkinchi", "values": [OTHER]}]
    assert not parser._pick_phone(parser.parse_form(data)[0])


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["abc", None])
async def test_router_opens_deal_without_phone_instead_of_holding(outage, answer):
    from unittest.mock import AsyncMock

    from tests.test_leadgen_quota import EVENT, MID, router
    from src.services.core.instagram import leadgen_delivery as delivery

    phone_item = [field(answer, key="phone_number")] if answer else []
    event = dict(EVENT, field_data=[EVENT["field_data"][0], *phone_item])
    outage.amo.create_standalone_lead = AsyncMock(return_value=91)
    result = await router.route_leadgen_event(event, "synthetic")
    assert result["ok"] and result["lead_id"] == 91
    assert delivery.is_delivery_complete(MID)
    kwargs = outage.amo.create_standalone_lead.await_args.kwargs
    assert "Telefon raqami aniqlanmadi" in kwargs["note"]
    assert ("xato yozilgan: abc" if answer else "telefon raqami yoʻq") in kwargs["note"].lower()
    outage.amo.create_contact.assert_not_called()
    tags = [c.args[1] for c in outage.amo.add_lead_tag.await_args_list]
    assert "telefon_tekshirilsin" in tags
