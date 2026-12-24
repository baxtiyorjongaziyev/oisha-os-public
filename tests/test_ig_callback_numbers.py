"""Synthetic numbers and simulated CRM."""
from unittest.mock import AsyncMock, Mock

import pytest

from src.services.core.instagram.dm_phones import append_verified, phones


def test_named():
    assert phones("+998 90 111 22 33 A\n91-222-33-44 B 901112233") == (
        "+998901112233", "+998912223344",
    )
    assert not phones("123456789012345")


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["save", "missing", "multiple", "duplicate", "excluded", "failed"])
async def test_append(case, monkeypatch):
    monkeypatch.setattr("src.services.core.instagram.dm_phones.is_excluded_phone", lambda _: case == "excluded")
    nums = phones("901112233 A 912223344 B")
    old = [{"value": "90 111 22 33", "enum_code": "MOB"}, {"value": "+123", "enum_code": "HOME"}]
    saved = old + [{"value": nums[1], "enum_code": "WORK"}]
    contacts = [{"id": 2}] * (2 if case == "multiple" else 1)
    response = Mock()
    response.json.return_value = {"_embedded": {"contacts": contacts}}
    amo = Mock(base_url="https://example.invalid")
    amo._request_with_auth = AsyncMock(return_value=response)

    def record(values):
        return {"custom_fields_values": [{"field_code": "PHONE", "values": values}]}

    initial = {"duplicate": saved, "missing": old[1:]}.get(case, old)
    amo.get_contact_details.side_effect = [record(initial), record(old if case == "failed" else saved)]
    assert await append_verified(amo, 1, nums) == (case in ("save", "duplicate", "excluded"))
    if case in ("save", "failed"):
        call = amo._request_with_auth.await_args
        assert call.args[1].endswith("/contacts/2")
        assert call.kwargs["json"] == record(saved)
    else:
        assert amo._request_with_auth.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("bound,expected", [(7, 7), (9, None), (None, None)])
async def test_existing_lead_requires_sender_binding(monkeypatch, bound, expected):
    from src.services.core.instagram import dm_phones, lead_qualifier, leadgen_router
    from src.services.core.leads import hunter

    writer = Mock()
    writer.init = AsyncMock()
    writer._known_lead = AsyncMock(return_value=bound)
    writer.submit = AsyncMock(return_value=hunter.WriteResult(True, hunter.DUPLICATE, 7))
    monkeypatch.setattr(hunter, "HunterWriter", Mock(return_value=writer))
    amo = Mock()
    monkeypatch.setattr(leadgen_router, "_amocrm_instance", lambda: amo)
    append = AsyncMock(return_value=True)
    monkeypatch.setattr(dm_phones, "append_verified", append)
    nums = phones("901112233 A 912223344 B")
    result = await lead_qualifier.sync_lead_to_amocrm(
        "Synthetic", nums[0], ig_user_id="fixture", callbacks=nums,
    )
    assert result == expected
    writer.init.assert_awaited_once()
    assert writer.submit.await_args.args[0].require_sender_match
    writer._known_lead.assert_awaited_once_with(["ext:ig:fixture"])
    if expected:
        append.assert_awaited_once_with(amo, 7, nums)
    else:
        append.assert_not_awaited()


def test_restart():
    from src.services.core.instagram.dm_manager import rebuild_lead

    lead = rebuild_lead([
        {"role": "user", "content": "901112233 A 912223344 B"},
        {"role": "assistant", "content": "932223344"},
    ])
    assert lead.callbacks == ("+998901112233", "+998912223344")
    assert lead.data["phone"] == lead.callbacks[0]


@pytest.mark.asyncio
async def test_unverified_match_cannot_bind_on_retry():
    from src.services.core.leads import hunter

    writer = Mock()
    writer._known_lead = AsyncMock(return_value=None)
    writer._bind = AsyncMock()
    candidate = hunter.Candidate(hunter.INSTAGRAM, "Synthetic", external_id="ig:test", require_sender_match=True)
    for _ in range(2):
        result = await hunter.HunterWriter._append(writer, candidate, [], 7, AsyncMock())
        assert not result.ok
    writer._bind.assert_not_awaited()
    writer.amocrm.add_lead_note.assert_not_called()
