"""«Oisha javobi» maydoni bir marta ochiladi. Tarmoqqa chiqilmaydi."""
from unittest.mock import MagicMock

import pytest

from scripts.prod import instagram_crm_setup as setup
from src.services.core.instagram import crm_deal


def answer(status, body=None):
    return MagicMock(status_code=status, json=lambda: body or {})


def fields(*names, more=False):
    rows = [{"id": number, "name": name, "type": "textarea"} for number, name in enumerate(names, 70)]
    return answer(200, {"_embedded": {"custom_fields": rows}, "_links": {"next": {}} if more else {}})


@pytest.fixture
def net(monkeypatch):
    calls = MagicMock()
    calls.post.return_value = fields(setup.NAME)
    monkeypatch.setattr(setup, "requests", calls)
    return calls


def test_name_matches_the_reply_route():
    assert setup.NAME == crm_deal.NAME
    for name in ("oisha  Javobi ", "Oisha javobi 2", None):
        assert bool(setup._named({"_embedded": {"items": [{"name": name}]}}, "items")) == crm_deal._ours(name)


def test_field_is_created_when_no_page_has_it(net, capsys):
    net.get.side_effect = [fields("Sotuvchi", more=True), fields("Manba"), answer(204)]
    assert setup.run("https://x", "kalit") == 0
    assert net.post.call_args[1]["json"] == [{"name": "Oisha javobi", "type": "textarea"}]
    out = capsys.readouterr().out
    assert "{{lead.cf.70}} created" in out and "kalit" not in out


def test_existing_field_is_kept_and_the_bot_is_shown(net, capsys):
    bots = answer(200, {"_embedded": {"items": [{"id": 9, "name": "Oisha javobi", "settings": {"active": True}}]}})
    net.get.side_effect = [fields("Sotuvchi", "Oisha javobi"), bots]
    assert setup.run("https://x", "kalit") == 0
    net.post.assert_not_called()
    assert "already there" in (out := capsys.readouterr().out) and "id=9 active=True" in out


def test_nothing_is_created_when_the_list_is_not_read(net):
    net.get.side_effect = [answer(401)]
    assert setup.run("https://x", "kalit") == 1
    net.post.assert_not_called()
