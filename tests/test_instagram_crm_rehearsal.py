"""Direct yoʻlini haqiqiy amoCRM maʼlumotida mashq qilish: hech narsa yuborilmaydi va oʻzgarmaydi."""
import asyncio
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests

from scripts.prod import instagram_crm_rehearsal as rehearsal
from src.services.core.chat_manager import store
from src.services.core.crm.amocrm_pipeline_config import SALES_UNSORTED_STATUS_ID
from src.services.core.instagram import crm_deal
from tests.test_instagram_crm_reply import CONTACT, LEAD, crm, deal  # noqa: F401


@pytest.fixture
def waiting(crm, monkeypatch):  # noqa: F811
    """Uchta suhbat: oddiy, «Tinch qoʻyilsin» belgili va yopilgan."""
    monkeypatch.setenv("INSTAGRAM_CRM_REPLY", "test")
    crm.lead["status_id"] = SALES_UNSORTED_STATUS_ID
    crm.deals[78] = deal(78)
    crm.deals[78]["_embedded"]["tags"] = [{"name": crm_deal.QUIET_TAG}]
    crm.deals[79] = deal(79, status_id=143)
    original = crm.get

    async def get(path, params=None):  # har bir odamning bitta bitimi bor
        if path.startswith("/api/v4/contacts/"):
            return {"_embedded": {"leads": []}}
        return await original(path, params)

    crm.get = get
    return crm


@pytest.mark.asyncio
async def test_rehearsal_counts_how_far_each_waiting_chat_gets(waiting, tmp_path):
    line = await rehearsal.rehearse(waiting, tmp_path)
    assert line == "ready=yes waiting=3 tried=3 NoDeal=1 Person=1 ok=1"
    assert (waiting.runs, waiting.accepted, waiting.field) == ([], [], "")
    assert not any(str(number) in line for number in (LEAD, CONTACT, 78, 79))


@pytest.mark.asyncio
async def test_only_a_few_chats_are_tried(waiting, tmp_path, monkeypatch):
    monkeypatch.setattr(rehearsal, "_TRY", 1)
    assert await rehearsal.rehearse(waiting, tmp_path) == "ready=yes waiting=3 tried=1 ok=1"


@pytest.mark.asyncio
async def test_missing_bot_and_missing_request_are_visible(waiting, tmp_path, monkeypatch):
    waiting.names["items"] = "Boshqa"
    waiting.deals = {LEAD: waiting.lead}

    async def nothing(*_):
        return ""

    monkeypatch.setattr(crm_deal, "request_of", nothing)
    assert await rehearsal.rehearse(waiting, tmp_path) == "ready=bot found=0 waiting=1 tried=1 no_request=1"


@pytest.mark.asyncio
async def test_broken_privacy_list_is_visible(waiting, tmp_path):
    """Roʻyxat buzuq boʻlsa, hamma shaxsiy hisoblanadi va Oisha jim turadi: buni sinov suhbatidan oldin bilish kerak."""
    (tmp_path / "shaxsiy.json").write_text("{buzuq", encoding="utf-8")
    assert "not_stored=3" in await rehearsal.rehearse(waiting, tmp_path)


@pytest.mark.asyncio
async def test_rehearsal_never_writes_into_the_real_database(waiting, tmp_path, monkeypatch):
    """Mashq gapi haqiqiy bazaga tushsa, ishlab turgan Oisha shu mijozlarga javob yuborardi."""
    real = tmp_path / "haqiqiy" / "chat.db"
    monkeypatch.setenv("OISHA_CHAT_DB_PATH", str(real))
    with pytest.raises(RuntimeError):
        await rehearsal.rehearse(waiting, tmp_path)
    assert not real.exists()


def test_main_rehearses_in_a_temporary_database(monkeypatch, capsys):
    for name in ("OISHA_CHAT_DB_PATH", "INSTAGRAM_CRM_REPLY"):
        monkeypatch.setenv(name, "asl")  # main oʻzgartiradi, sinovdan keyin joyiga qaytadi
    monkeypatch.setattr("dotenv.load_dotenv", lambda **_: True)

    async def rehearse(_crm, folder):
        return f"own={store._db_path().parent == Path(folder)} exists={Path(folder).is_dir()}"

    monkeypatch.setattr(rehearsal, "rehearse", rehearse)
    assert rehearsal.main() == 0
    assert capsys.readouterr().out == "crm_rehearsal: own=True exists=True\n"


def test_reader_never_writes_and_never_renews_the_key(monkeypatch):
    get = MagicMock()
    monkeypatch.setattr(requests, "get", get)
    reader = rehearsal.Reader("https://x", "kalit")
    asyncio.run(reader._request_with_auth(requests.get, "https://x/a", timeout=30))
    get.assert_called_once_with("https://x/a", headers={"Authorization": "Bearer kalit"}, timeout=30)
    for send in (requests.post, requests.patch, requests.delete):
        with pytest.raises(PermissionError):
            asyncio.run(reader._request_with_auth(send, "https://x/a"))
    assert reader.refresh_token() is False
