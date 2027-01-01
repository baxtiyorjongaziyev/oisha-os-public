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


@pytest.mark.parametrize("result", [{}, {"message_id": True}, {"message_id": "missing"}, {"message_id": -1}, None])
def test_unconfirmed_success_cannot_start_redistribution(monkeypatch, result):
    response = Mock(status_code=200)
    response.json.return_value = {"ok": True, "result": result}
    post = Mock(return_value=response)
    monkeypatch.setattr(daily.requests, "post", post)
    crm = Amo([lead(1, "Sigmon")])
    with pytest.raises(RuntimeError, match="not confirm"):
        run(crm, publish=lambda _: daily.send_telegram("test", "group", "reminder"))
    post.assert_called_once()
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


def test_morning_followup_failure_does_not_replay_hourly_report(monkeypatch, capsys):
    now = hourly.datetime.fromtimestamp(T, hourly.TASHKENT).replace(hour=hourly.STALE_HOUR)
    clock = Mock()
    clock.now.return_value = now
    monkeypatch.setattr(hourly, "datetime", clock)
    monkeypatch.setattr(hourly.sys, "argv", ["hourly"])
    for name, value in {"load_roster": {"agent@example.invalid": "Agent"}, "load_excludes": [],
                        "fetch": [], "fetch_crm_outcomes": {}, "run_ownership": [], "render": "report",
                        "talk_stage_mode": "off", "ownership_mode": "live", "real_id": -1001234}.items():
        monkeypatch.setattr(hourly, name, Mock(return_value=value))
    monkeypatch.setenv("BOT_TOKEN", "test")
    monkeypatch.setattr(hourly, "load_seen", Mock(side_effect=[None, Mock(until=int(now.timestamp()))]))
    history = Mock()
    for name in ("send_telegram", "save_seen", "run_stale"):
        monkeypatch.setattr(hourly, name, getattr(history, name))
    history.run_stale.side_effect = RuntimeError("private-url")
    hourly.main()
    hourly.main()
    assert [name for name, _, _ in history.mock_calls] == ["send_telegram", "save_seen", "run_stale", "run_stale"]
    history.send_telegram.assert_called_once_with("test", "-1001234", "report", "115")
    assert history.run_stale.call_args.kwargs["journal"] == hourly.Path("data/shared/stale_delivery.sqlite")
    err = capsys.readouterr().err
    assert "Morning follow-up failed" in err and "private-url" not in err


def test_both_messages_request_verification_without_asserting_inactivity():
    plan = stale.StalePlan(remind={"agent": [(1, "A")]}, offer=[(2, "B", "agent")])
    messages = hourly.stale_messages(plan, {}, publishing=True)
    assert len(messages) == 2
    for text in messages:
        assert "qaydi topilmadi" in text and "aloqasiz" not in text
        assert "17:00 gacha" in text and "tekshiring" in text and "CRMga yozing" in text
        assert "ilova qiling" in text and "sababini" in text and "rahbarga" in text
