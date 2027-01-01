"""Synthetic sales digest delivery, without Telegram or CRM network access."""
from unittest.mock import Mock

import pytest

from scripts import daily_sales_calls_report as daily
from scripts import hourly_sales_control as hourly
from src.services.call_analytics import stale_leads as stale
from tests.test_seller_ownership import DAY, T, lead
from tests.test_stale_leads import Amo, note


def run(crm, **kwargs):
    return stale.run_stale(T, token="test", session=crm, base="https://example.invalid",
                           mode="live", **kwargs)


def test_no_delivery_means_no_redistribution_clock():
    crm = Amo([lead(1, "Sigmon")])
    assert not run(crm).applied
    assert not crm.posts


def test_failure_cannot_mark_remaining_sellers_or_offers():
    crm = Amo([lead(1, "Sigmon"), lead(2, "Tetamura"), lead(3, "Sigmon")],
              notes=[note(3, T - DAY, stale.REMIND_PREFIX)])

    def publish(batch):
        if "sigmona" in batch.remind:
            assert not crm.posts
        else:
            raise RuntimeError("Not delivered")

    with pytest.raises(RuntimeError, match="Not delivered"):
        run(crm, publish=publish)
    assert [url.rsplit("/", 2)[1] for url, _ in crm.posts] == ["1"]


def test_unshown_offer_is_not_written():
    crm = Amo([lead(n, "Sigmon") for n in (1, 2)],
              notes=[note(n, T - DAY, stale.REMIND_PREFIX) for n in (1, 2)])
    messages = []
    result = run(crm, publish=lambda b: messages.extend(hourly.stale_messages(b, {}, publishing=True)),
                 offer_limit=1)
    assert len(result.offer) == 2 and len(messages) == 1
    assert len(crm.posts) == 1
    assert "leads/detail/1" in messages[0] and "leads/detail/2" not in messages[0]
    assert crm.posts[0][0].endswith("/1/notes")


def test_unconfirmed_success_cannot_start_redistribution(monkeypatch):
    response = Mock(status_code=200)
    response.json.return_value = {"ok": True, "result": {}}
    monkeypatch.setattr(daily.requests, "post", Mock(return_value=response))
    crm = Amo([lead(1, "Sigmon")])
    with pytest.raises(RuntimeError, match="not confirm"):
        run(crm, publish=lambda _: daily.send_telegram("test", "group", "reminder"))
    assert not crm.posts


@pytest.mark.parametrize("decode", [True, False])
def test_ambiguous_send_is_not_replayed_or_logged_with_url(monkeypatch, decode):
    post = Mock()
    if decode:
        post.return_value.status_code = 200
        post.return_value.json.side_effect = daily.requests.exceptions.JSONDecodeError("invalid", "", 0)
    else:
        post.side_effect = daily.requests.ReadTimeout("private-url")
    monkeypatch.setattr(daily.requests, "post", post)
    with pytest.raises(RuntimeError) as err:
        daily.send_telegram("test", "group", "reminder")
    assert "private-url" not in str(err.value)
    post.assert_called_once()
