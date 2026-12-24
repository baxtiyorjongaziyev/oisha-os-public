"""Erkin gap va guruh kirish/chiqishidan xodim oʻzgarishini aniqlash (egasi, 2026-12-14)."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from src.services.core.crm import staff_intent as si
from src.services.core.crm import staff_lifecycle as lc
from src.services.core.dispatcher import handlers_staff as hs


def _llm(payload: dict):
    calls: list[str] = []

    async def fake(system: str, prompt: str) -> str:
        calls.append(prompt)
        return "Javob: " + json.dumps(payload, ensure_ascii=False)

    fake.calls = calls
    return fake


async def test_free_text_hire_extracts_name_title_and_handle():
    llm = _llm({"action": "hire", "name": "Aziza Karimova", "title": "sotuv menejeri"})
    cmd = await si.extract_staff_intent("Aziza Karimova bugundan bizda ishlaydi, sotuvda. @aziza_jb", llm=llm)
    assert (cmd.kind, cmd.name, cmd.title, cmd.tg_username) == ("hire", "Aziza Karimova", "sotuv menejeri",
                                                                 "@aziza_jb")


async def test_free_text_fire():
    llm = _llm({"action": "fire", "name": "Jasur"})
    cmd = await si.extract_staff_intent("Jasur bilan xayrlashdik, endi bizda ishlamaydi", llm=llm)
    assert (cmd.kind, cmd.name) == ("fire", "Jasur")


async def test_hallucinated_name_is_rejected():
    llm = _llm({"action": "fire", "name": "Sigmona"})
    assert await si.extract_staff_intent("Bitta sotuvchi ishdan ketdi", llm=llm) is None


async def test_no_hint_words_means_no_llm_call():
    llm = _llm({"action": "hire", "name": "Salom"})
    assert await si.extract_staff_intent("Salom, bugungi hisobotni yubor", llm=llm) is None
    assert llm.calls == []


async def test_llm_none_or_garbage_returns_none():
    assert await si.extract_staff_intent("Tetamura bugun ishga keldi", llm=_llm({"action": "none"})) is None

    async def broken(system, prompt):
        raise RuntimeError("down")

    assert await si.extract_staff_intent("Aziza ishga olindi deb eshitdim", llm=broken) is None


class Msg:
    def __init__(self, text: str = "", **kw) -> None:
        self.text = text
        self.from_user = SimpleNamespace(id=1)
        self.chat = SimpleNamespace(id=kw.get("chat_id", 1), title=kw.get("title", ""))
        self.new_chat_members = kw.get("joined")
        self.left_chat_member = kw.get("left")
        self.sent: list[tuple] = []
        self.edited: list[str] = []
        self.bot = SimpleNamespace(send_message=self._bot_send)

    async def answer(self, text, **kw):
        self.sent.append((text, kw.get("reply_markup")))

    async def edit_text(self, text, **kw):
        self.edited.append(text)

    async def _bot_send(self, chat_id, text, **kw):
        self.sent.append((text, kw.get("reply_markup"), chat_id))


class Cb:
    def __init__(self, data: str, message: Msg) -> None:
        self.data, self.message, self.from_user = data, message, message.from_user
        self.alerts: list[str] = []

    async def answer(self, text: str = "", **kw):
        self.alerts.append(text)


async def test_inferred_hire_asks_before_applying(monkeypatch):
    applied: list[lc.StaffCommand] = []

    async def fake_hire(cmd, **kw):
        applied.append(cmd)
        return lc.StaffResult(True, ["qoʻshildi"])

    monkeypatch.setattr(hs.lifecycle, "apply_hire", fake_hire)
    msg = Msg("Aziza bugundan ishlaydi")
    cmd = lc.StaffCommand("hire", "Aziza Karimova", title="dizayner")
    await hs.handle_staff_message(msg, answer_buttons=lambda t: t, cmd=cmd, inferred=True)
    text, token = msg.sent[0]
    assert text.startswith("Tushundim: Aziza Karimova, lavozimi dizayner") and not applied
    await hs.handle_staff_decision(Cb(f"staff:yes:{token}", msg))
    assert applied == [cmd] and msg.edited[-1] == "qoʻshildi"


async def test_group_join_asks_owner_with_roles_and_applies_choice(monkeypatch):
    applied: list[lc.StaffCommand] = []

    async def fake_hire(cmd, **kw):
        applied.append(cmd)
        return lc.StaffResult(True, ["ok"])

    monkeypatch.setattr(hs.lifecycle, "apply_hire", fake_hire)
    hs._asked.clear()
    user = SimpleNamespace(id=555000111, is_bot=False, full_name="Aziza  Karimova", username="aziza_jb")
    msg = Msg(chat_id=-100, title="Sotuv Bolim", joined=[user, SimpleNamespace(id=9, is_bot=True)])
    await hs.handle_member_joined(msg, owner_id=100000001, role_buttons=lambda t: t)
    assert len(msg.sent) == 1
    text, token, chat_id = msg.sent[0]
    assert chat_id == 100000001 and "«Aziza Karimova» @aziza_jb «Sotuv Bolim»" in text
    await hs.handle_staff_decision(Cb(f"staff:role:seller:{token}", msg))
    assert applied[0].title == "Sotuv menejeri" and applied[0].tg_user_id == 555000111

    await hs.handle_member_joined(msg, owner_id=100000001, role_buttons=lambda t: t)
    assert len(msg.sent) == 1  # 24 soat ichida qayta soʻralmaydi


async def test_group_join_of_existing_staff_is_silent():
    hs._asked.clear()
    sigmona = SimpleNamespace(id=7100000002, is_bot=False, full_name="Sigmona", username="SigmonJonbranding")
    msg = Msg(chat_id=-100, joined=[sigmona])
    await hs.handle_member_joined(msg, owner_id=100000001, role_buttons=lambda t: t)
    assert msg.sent == []


async def test_staff_leaving_group_asks_fire_then_applies(monkeypatch):
    fired: list[str] = []

    async def fake_fire(member, **kw):
        fired.append(member.slug)
        return lc.StaffResult(True, ["ketdi"], member)

    monkeypatch.setattr(hs.lifecycle, "apply_fire", fake_fire)
    hs._asked.clear()
    msg = Msg(chat_id=-100, title="Loyihalar", left=SimpleNamespace(id=7100000004))
    await hs.handle_member_left(msg, owner_id=100000001, answer_buttons=lambda t: t)
    text, token, _ = msg.sent[0]
    assert text.startswith("Kappanboy Gaziyev «Loyihalar» guruhidan chiqdi. Ishdan ketdimi?")
    await hs.handle_staff_decision(Cb(f"staff:no:{token}", msg))
    assert fired == []
    hs._asked.clear()
    await hs.handle_member_left(msg, owner_id=100000001, answer_buttons=lambda t: t)
    token = msg.sent[-1][1]
    await hs.handle_staff_decision(Cb(f"staff:yes:{token}", msg))
    assert fired == ["kappanboy"]


async def test_non_staff_or_owner_leaving_is_ignored():
    hs._asked.clear()
    for uid in (123456789, 100000001):
        msg = Msg(chat_id=-100, left=SimpleNamespace(id=uid))
        await hs.handle_member_left(msg, owner_id=100000001, answer_buttons=lambda t: t)
        assert msg.sent == []


async def test_intent_filter_returns_command_for_aiogram():
    llm = _llm({"action": "fire", "name": "Kappanboy"})
    result = await hs.staff_intent_filter(Msg("Kappanboy endi bizda ishlamaydi"), llm=llm)
    assert result["staff_cmd"].name == "Kappanboy"
    assert await hs.staff_intent_filter(Msg("salom"), llm=llm) is False


async def test_name_must_match_whole_words():
    llm = _llm({"action": "fire", "name": "Kappanboy"})
    assert await si.extract_staff_intent("Kappanboybek endi bizda ishlamaydi", llm=llm) is None


async def test_salary_number_is_not_taken_as_telegram_id():
    llm = _llm({"action": "hire", "name": "Aziza Karimova", "title": "dizayner"})
    cmd = await si.extract_staff_intent("Aziza Karimova bugundan bizda ishlaydi, oyligi 5000000 soʻm", llm=llm)
    assert cmd.tg_user_id is None
    cmd = await si.extract_staff_intent("Aziza Karimova bugundan bizda ishlaydi, id 555000111", llm=llm)
    assert cmd.tg_user_id == 555000111


async def test_failed_owner_notification_is_retried_on_next_event():
    hs._asked.clear()
    user = SimpleNamespace(id=444000111, is_bot=False, full_name="Olim", username=None)
    msg = Msg(chat_id=-100, joined=[user])
    attempts: list[int] = []

    async def broken_send(chat_id, text, **kw):
        attempts.append(chat_id)
        raise RuntimeError("tarmoq")

    msg.bot = SimpleNamespace(send_message=broken_send)
    with pytest.raises(RuntimeError):
        await hs.handle_member_joined(msg, owner_id=100000001, role_buttons=lambda t: t)
    msg.bot = SimpleNamespace(send_message=msg._bot_send)
    await hs.handle_member_joined(msg, owner_id=100000001, role_buttons=lambda t: t)
    assert len(attempts) == 1 and len(msg.sent) == 1
