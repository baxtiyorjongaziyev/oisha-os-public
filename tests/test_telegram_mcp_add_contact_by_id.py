"""Upstream telegram-mcp add_contact by user ID (pinned commit), checked in Oisha CI.

The fork repo has no CI of its own, so its tests are mirrored here against the
installed package.
"""

import os

os.environ.setdefault("TELEGRAM_API_ID", "12345")
os.environ.setdefault("TELEGRAM_API_HASH", "dummy_hash")
os.environ.setdefault("TELEGRAM_SESSION_NAME", "test_session")

from types import SimpleNamespace  # noqa: E402

import pytest  # noqa: E402
from telethon.tl import functions  # noqa: E402
from telethon.tl.types import InputPeerUser, InputUser  # noqa: E402

contacts = pytest.importorskip("telegram_mcp.tools.contacts")


class FakeMessage:
    def __init__(self, sender_id, access_hash=999):
        self.sender_id = sender_id
        self._hash = access_hash

    async def get_input_sender(self):
        return InputPeerUser(user_id=self.sender_id, access_hash=self._hash)


class FakeClient:
    def __init__(self, message=None, cached=None):
        self.requests = []
        self.message = message
        self.cached = cached
        self.fetched = []

    async def __call__(self, request):
        self.requests.append(request)
        return SimpleNamespace(updates=[object()])

    async def get_messages(self, chat, ids):
        self.fetched.append((chat, ids))
        return self.message

    async def get_input_entity(self, peer):
        if self.cached is None:
            raise ValueError("Could not find the input entity")
        return self.cached


def _setup(monkeypatch, client):
    async def fake_connected(cl=None):
        return None

    async def fake_resolve(chat_id, cl):
        return SimpleNamespace(id=chat_id)

    monkeypatch.setattr(contacts, "get_client", lambda account=None: client)
    monkeypatch.setattr(contacts, "ensure_connected", fake_connected)
    monkeypatch.setattr(contacts, "resolve_entity", fake_resolve)


@pytest.mark.asyncio
async def test_adds_user_from_their_group_message(monkeypatch):
    client = FakeClient(message=FakeMessage(87158949))
    _setup(monkeypatch, client)

    result = await contacts.add_contact(
        user_id=87158949, chat_id=-1009000001024, message_id=290, first_name="Anvar"
    )

    assert "added successfully" in result and "87158949" in result
    assert client.fetched == [(SimpleNamespace(id=-1009000001024), 290)]
    request = client.requests[0]
    assert isinstance(request, functions.contacts.AddContactRequest)
    assert request.id == InputUser(user_id=87158949, access_hash=999)
    assert request.phone == "" and request.first_name == "Anvar"


@pytest.mark.asyncio
async def test_refuses_when_message_sender_is_someone_else(monkeypatch):
    client = FakeClient(message=FakeMessage(180615574))
    _setup(monkeypatch, client)

    result = await contacts.add_contact(
        user_id=87158949, chat_id=-1009000001024, message_id=175, first_name="X"
    )

    assert result.startswith("Error:") and "180615574" in result
    assert client.requests == []


@pytest.mark.asyncio
async def test_missing_message_is_an_error(monkeypatch):
    client = FakeClient(message=None)
    _setup(monkeypatch, client)

    result = await contacts.add_contact(user_id=1, chat_id=-100, message_id=5)

    assert result.startswith("Error:") and client.requests == []


@pytest.mark.asyncio
async def test_known_user_without_message(monkeypatch):
    client = FakeClient(cached=InputPeerUser(user_id=42, access_hash=7))
    _setup(monkeypatch, client)

    result = await contacts.add_contact(user_id="42", first_name="Known")

    assert "added successfully" in result
    assert client.requests[0].id == InputUser(user_id=42, access_hash=7)


@pytest.mark.asyncio
async def test_unknown_user_without_message_asks_for_message(monkeypatch):
    client = FakeClient()
    _setup(monkeypatch, client)

    result = await contacts.add_contact(user_id=42)

    assert result.startswith("Error:") and "message_id" in result and client.requests == []


@pytest.mark.asyncio
async def test_bad_arguments(monkeypatch):
    client = FakeClient(message=FakeMessage(1))
    _setup(monkeypatch, client)

    assert (await contacts.add_contact(user_id="abc")).startswith("Error:")
    assert "together" in await contacts.add_contact(user_id=1, chat_id=-100)
    assert "user_id" in await contacts.add_contact()
    assert client.requests == []
