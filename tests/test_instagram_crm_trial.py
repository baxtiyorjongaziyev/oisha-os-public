"""Sinov holati begona mijozga tegmaydi, suhbatlar bazasi buzilsa ham amoCRMʼning boshqa hodisalari kutib qolmaydi."""
import sqlite3
import time
from unittest.mock import MagicMock

import pytest

from src.api.routes import amocrm_receipt
from src.services.core.crm.parallel import runtime
from src.services.core.instagram import crm_inbox, crm_reply
from tests.test_instagram_crm_deal import stored
from tests.test_instagram_crm_reply import ASK, crm, message, state  # noqa: F401


@pytest.mark.asyncio
async def test_only_the_trial_chat_is_stored(crm, monkeypatch):  # noqa: F811
    """Egasi faqat «oisha sinov» suhbatiga ruxsat bergan: boshqa mijozning matni bazaga ham tushmaydi."""
    monkeypatch.setenv("INSTAGRAM_CRM_REPLY", "test")
    message("Onam kasalxonada, kechikaman", chat="mijoz-1")
    message("Tel: 90 123 45 67", uid="m2", chat="mijoz-1")
    message("oisha sinov deb yozing", uid="t1", chat="mijoz-1", side="outgoing_message")  # jamoa yozgani hisobga oʻtmaydi
    message("Rahmat, 5 mln soʻm", uid="t2", chat="mijoz-1", side="outgoing_message")
    assert stored() == []
    message("Oisha sinov. Logo qancha?", uid="s1", chat="sinov")
    assert await crm_reply.run_once(crm) == 1
    message(ASK, uid="t3", ago=0, chat="sinov", side="outgoing_message")
    message("Kafe uchun", uid="s2", ago=25, chat="sinov")
    message("Men davom etaman", uid="t4", ago=0, chat="sinov", side="outgoing_message")
    assert state() == ["yuborildi"]
    assert stored() == [("mijoz", "Oisha sinov. Logo qancha?"), ("oisha", crm.model.return_value),
                        ("mijoz", "Kafe uchun"), ("jamoa", "Men davom etaman")]


def test_strangers_stored_earlier_are_removed_in_trial_mode(crm, monkeypatch):  # noqa: F811
    now = time.time()
    message("Begona mijoz", chat="mijoz-1")
    message("oisha sinov", uid="t1", chat="mijoz-1", side="outgoing_message")  # jamoa yozgan: sinov suhbati emas
    message("Oisha javob bergan mijoz", uid="m2", chat="mijoz-2")
    message("oisha sinov", uid="m3", chat="sinov")
    crm_inbox.hold(next(t for t in crm_inbox.waiting(now, pause=0, human_wait=0, window=3600) if t.chat == "mijoz-2"), now)
    for mode, left in (("1", 4), ("0", 4), ("test", 2)):  # hammaga yoqilgan paytdagi suhbatlar joyida qoladi
        monkeypatch.setenv("INSTAGRAM_CRM_REPLY", mode)
        crm_inbox.clean(now)
        assert len(stored()) == left, mode
    assert ("mijoz", "Begona mijoz") not in stored()


@pytest.mark.asyncio
async def test_broken_talk_database_does_not_hold_up_other_events(crm, monkeypatch):  # noqa: F811
    """Baza qisqa band boʻlsa, hodisa qayta soʻraladi. Buzilgan boʻlsa, bitim va vazifalar uning ortida turib qolmaydi."""
    monkeypatch.setattr(runtime, "nudge", MagicMock())
    monkeypatch.setattr(amocrm_receipt, "_refused", 0)
    record = MagicMock(side_effect=sqlite3.DatabaseError("matn: 90 123 45 67"))
    monkeypatch.setattr(crm_inbox, "record", record)
    for _ in range(3):
        with pytest.raises(sqlite3.DatabaseError):
            await amocrm_receipt.record_delivery({"message[add][0][id]": "1"}, True)
    assert runtime.nudge.call_count == 0
    await amocrm_receipt.record_delivery({"message[add][0][id]": "1"}, True)
    assert runtime.nudge.call_count == 1
    record.side_effect = None
    await amocrm_receipt.record_delivery({"message[add][0][id]": "2"}, True)
    record.side_effect = sqlite3.OperationalError("database is locked")
    with pytest.raises(sqlite3.OperationalError):  # tuzalgandan keyin hisob qaytadan boshlanadi
        await amocrm_receipt.record_delivery({"message[add][0][id]": "3"}, True)


@pytest.mark.asyncio
async def test_skipped_message_is_logged_without_its_text(crm, monkeypatch, caplog):  # noqa: F811
    monkeypatch.setattr(runtime, "nudge", MagicMock())
    monkeypatch.setattr(amocrm_receipt, "_refused", 3)
    monkeypatch.setattr(crm_inbox, "record", MagicMock(side_effect=sqlite3.DatabaseError("matn: 90 123 45 67")))
    await amocrm_receipt.record_delivery({"message[add][0][text]": "maxfiy gap"}, True)
    assert "DatabaseError" in caplog.text and "90 123" not in caplog.text and "maxfiy" not in caplog.text
