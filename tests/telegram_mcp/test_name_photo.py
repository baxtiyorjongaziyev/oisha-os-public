"""`tekshiruv_photo`: faqat bitta guruhdagi rasm, diskka yozilmaydi."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.services.core.name_checks.tekshiruv_group import TEKSHIRUV_GROUP_ID
from src.services.core.telegram_mcp import name_photo, policy


def client(msg, data=b"img"):
    return SimpleNamespace(get_messages=AsyncMock(return_value=msg), download_media=AsyncMock(return_value=data))


def photo(**kw):
    base = {"photo": object(), "web_preview": None, "sticker": None, "file": SimpleNamespace(size=10, mime_type="image/jpeg")}
    return SimpleNamespace(**{**base, **kw})


def test_group_and_policy():
    assert name_photo.GROUP_ID == TEKSHIRUV_GROUP_ID
    assert policy.classify_tool("tekshiruv_photo", {"readOnlyHint": True}).automatic


async def test_photo_is_downloaded_in_memory():
    c = client(photo())
    assert await name_photo.fetch(c, "group", 4) == (b"img", "image/jpeg")
    c.get_messages.assert_awaited_once_with("group", ids=4)
    assert c.download_media.await_args.kwargs == {"file": bytes}


@pytest.mark.parametrize("msg", [
    None, photo(photo=None, file=None), photo(web_preview=object()),
    photo(photo=None, file=SimpleNamespace(size=10, mime_type="audio/ogg")),
    photo(file=SimpleNamespace(size=name_photo.MAX_BYTES + 1, mime_type="image/jpeg")),
])
async def test_other_messages_are_refused(msg):
    c = client(msg)
    with pytest.raises(ValueError):
        await name_photo.fetch(c, "group", 4)
    c.download_media.assert_not_awaited()


async def test_tool_registers_on_a_real_server(monkeypatch):
    """2026-12-24: qaytish turi topilmay, Telegram ulagichi ishga tushmay qolgan edi."""
    import sys

    from mcp.server.fastmcp import FastMCP
    from mcp.types import ToolAnnotations

    c, server = client(photo()), FastMCP("test")
    runtime = SimpleNamespace(
        ToolAnnotations=ToolAnnotations, mcp=server, get_client=lambda: c, resolve_entity=AsyncMock(return_value="group"))
    monkeypatch.setitem(sys.modules, "telegram_mcp", SimpleNamespace(runtime=runtime))
    monkeypatch.setitem(sys.modules, "telegram_mcp.runtime", runtime)
    name_photo.register()
    (tool,) = await server.list_tools()
    assert tool.name == "tekshiruv_photo" and tool.annotations.readOnlyHint
    result = await server.call_tool("tekshiruv_photo", {"message_id": 4})
    blocks = result[0] if isinstance(result, tuple) else result
    assert blocks[0].type == "image" and blocks[0].mimeType == "image/jpeg"
    runtime.resolve_entity.assert_awaited_once_with(name_photo.GROUP_ID, c)
