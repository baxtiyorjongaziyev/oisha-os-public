"""Menejer javobi: "bu kirimni kim yopgan?" savoliga reply -> Airtable."""
import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.handlers import income_seller_reply as h
from src.services.core.finance import income_supervisor as sup
from tests.test_income_supervisor import TEAM

GROUP = -1009000001001


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setattr(sup, "_ASKS_STATE_PATH", tmp_path / "asks.json")
    monkeypatch.setattr(sup, "_ASKS", {"recX": {"chat": GROUP, "msgs": [555], "at": 0, "reminded": False}})
    monkeypatch.setattr(sup, "_ASKS_LOADED", True)

    async def fake_team(force=False):
        return TEAM

    monkeypatch.setattr(sup.team_directory, "load_team", fake_team)


class Msg:
    def __init__(self, text, username="SigmonJonbranding", reply_id=555, chat=GROUP, is_bot=False):
        self.text = text
        self.caption = None
        self.chat = SimpleNamespace(id=chat)
        self.reply_to_message = SimpleNamespace(message_id=reply_id)
        self.from_user = SimpleNamespace(id=7, username=username, first_name="Sigmon", is_bot=is_bot)
        self.replies = []

    async def reply(self, text, **kw):
        self.replies.append(text)


def _run(msg, at=None):
    at = at or MagicMock(update_project_fields=MagicMock(return_value=True))
    return asyncio.run(h.handle_answer(msg, is_admin=lambda uid: False, airtable_sync=at)), at


def test_self_answer_records_sender():
    msg = Msg("men")
    res, at = _run(msg)
    assert res == "recorded"
    at.update_project_fields.assert_called_once_with("recX", {"Sotuvchi": ["recDbMupPcviBctAd"]})
    assert "Sigmon Sigmayeva" in msg.replies[0] and "recX" not in sup._ASKS


def test_name_answer_records_named_seller():
    msg = Msg("Omeganzerin yopgan")
    res, at = _run(msg)
    assert res == "recorded"
    at.update_project_fields.assert_called_once_with("recX", {"Sotuvchi": ["recndwD6R8Wk3CNtY"]})
    assert "Omeganzerin Omegayodova" in msg.replies[0]


def test_handle_answer_records_handle():
    res, at = _run(Msg("@teta_yordamchi"))
    assert res == "recorded"
    at.update_project_fields.assert_called_once_with("recX", {"Sotuvchi": ["rec8fmSHRpZi5Rx9N"]})


def test_two_names_are_not_guessed():
    msg = Msg("Sigmona yoki Omeganzerin")
    res, at = _run(msg)
    assert res == "unclear" and not at.update_project_fields.called
    assert "aniq tushunmadim" in msg.replies[0]


def test_unknown_name_is_not_guessed():
    res, at = _run(Msg("Gammagul"))
    assert res == "unclear" and not at.update_project_fields.called


def test_outsider_and_other_messages_are_ignored():
    assert _run(Msg("men", username="random_person"))[0] == "not_team"
    assert _run(Msg("men", reply_id=999))[0] == "ignored"
    assert _run(Msg("men", chat=-100123))[0] == "ignored"
    assert _run(Msg("men", is_bot=True))[0] == "ignored"


def test_failed_write_keeps_question_open():
    at = MagicMock(update_project_fields=MagicMock(return_value=False))
    res, _ = _run(Msg("men"), at)
    assert res == "write_failed" and "recX" in sup._ASKS


def test_self_word_with_any_apostrophe():
    for word in ("oʻzim", "o‘zim", "o'zim"):
        assert h.resolve_answer(word, "SigmonJonbranding", TEAM) == "recDbMupPcviBctAd"
