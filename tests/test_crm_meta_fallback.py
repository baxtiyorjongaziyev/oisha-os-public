"""Synthetic CRM creation responses. No network calls."""
from unittest.mock import Mock

import pytest

from src.services.core.crm.amocrm import leads_create as module
from src.services.core.instagram.leadgen_custom_fields import FIELD_META_LEAD_ID


META = {"field_id": FIELD_META_LEAD_ID, "values": [{"value": "12345678901234567"}]}
OTHER = {"field_id": 1, "values": [{"value": "synthetic"}]}


def response(status):
    result = Mock(status_code=status, text="synthetic")
    result.json.return_value = {"_embedded": {"leads": [{"id": 7}]}}
    return result


@pytest.mark.asyncio
@pytest.mark.parametrize("standalone", [False, True])
async def test_meta_id_survives_rejected_optional_fields(monkeypatch, standalone):
    post = Mock(side_effect=[response(400), response(201)])
    monkeypatch.setattr(module.requests, "post", post)
    client = module.AmoCRMLeadsCreateMixin()
    client._load_token = Mock()
    client._get_headers = Mock(return_value={})
    client.base_url = "https://synthetic.invalid"
    fields = [OTHER, META]
    if standalone:
        lead = await client._publish_standalone("Synthetic", 0, 1, 2, fields, [], None)
    else:
        lead = client.create_lead_for_contact(8, "Synthetic", custom_fields=fields)
    assert lead == 7
    first, retry = [c.kwargs["json"][0] for c in post.call_args_list]
    assert first["custom_fields_values"] == [OTHER, META]
    assert retry == {**first, "custom_fields_values": [META]}


@pytest.mark.parametrize("status", [400, 401, 429, 500, 503])
def test_only_explicit_second_rejection_allows_minimal_fallback(monkeypatch, status):
    post = Mock(side_effect=[response(status), response(200)])
    monkeypatch.setattr(module.requests, "post", post)
    payload = {"name": "Synthetic", "custom_fields_values": [META, OTHER]}
    result = module._retry_rejected_fields("https://synthetic.invalid", {}, payload)
    assert post.call_count == (2 if status == 400 else 1)
    assert result.status_code == (200 if status == 400 else status)
    if status == 400:
        assert post.call_args.kwargs["json"] == [{"name": "Synthetic"}]


def test_timeout_never_creates_another_deal(monkeypatch):
    post = Mock(side_effect=module.requests.Timeout())
    monkeypatch.setattr(module.requests, "post", post)
    with pytest.raises(module.requests.Timeout):
        module._retry_rejected_fields("https://synthetic.invalid", {}, {"custom_fields_values": [META, OTHER]})
    post.assert_called_once()
