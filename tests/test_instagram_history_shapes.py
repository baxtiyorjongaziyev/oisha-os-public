"""Synthetic provider formats and rejection statistics. No real records."""
from collections import Counter

import pytest

from src.services.core.instagram import direct_sources as source
from tests.test_instagram_direct_intake import PHONE, example


def test_shape_counts_before_rejection():
    counts = Counter()
    row = example(service="facebook", last_message_text=PHONE)
    row["_embedded"]["contacts"] = []
    source.audit_shape(row, counts)
    assert counts["raw_phone"] == counts["raw_missing_contact"] == counts["raw_facebook"] == 1
    assert PHONE not in repr(counts)
    assert not source.parse(row, historical=True)


@pytest.mark.parametrize("uid", ["one.two:three_4", "prefix_12345=","a" * 150])
def test_query_only_uid(uid):
    row = example(last_message_text=PHONE)
    row["uid"] = uid
    row["_embedded"] = {"leads": [{"id": "51"}], "contacts": [{"id": "41"}]}
    assert not source.parse(row)
    item = source.parse(row, historical=True)
    assert item and item.lead == 51 and item.contact == 41 and item.uid == uid


@pytest.mark.parametrize("uid", ["../link", "x\n", "https://example.invalid", "", "a"*320])
def test_no_path_injection(uid):
    assert not source.parse(dict(example(), uid=uid), historical=True)


@pytest.mark.parametrize("service", ["facebook", "amo.ext.32681154", "telegram", "whatsapp", "vk.com"])
def test_reject_other_transport_when_only_name_claims_ig(service):
    assert not source.parse(example(service=service), historical=True)


def test_explicit_transport_not_just_display_name():
    row = example(service="facebook.instagram")
    assert source.parse(row, historical=True)
    assert not source.parse(row)
