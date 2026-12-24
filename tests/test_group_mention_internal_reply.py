"""Tests for group_mention reply_to_text forwarding and internal_reply_shadow fallback."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from src.schedulers.group_mention import (
    DIRECT_CALL_FALLBACK,
    _internal_reply_fallback,
    register_group_mention_handler,
)


class _FakeDispatcher:
    def __init__(self) -> None:
        self.handlers = []

    def message(self, *_filters):
        def decorator(fn):
            self.handlers.append(fn)
            return fn

        return decorator


def _make_message(
    *,
    text: str,
    reply_text: str = "",
    reply_from_bot: bool = True,
    bot_id: int = 999,
):
    replies: list[str] = []

    async def _reply(txt: str, **_kw):
        replies.append(txt)

    async def _me():
        return SimpleNamespace(username="jonairobot", id=bot_id)

    reply_msg = None
    if reply_text:
        reply_msg = SimpleNamespace(
            from_user=SimpleNamespace(id=bot_id if reply_from_bot else 777),
            text=reply_text,
            caption="",
        )

    msg = SimpleNamespace(
        from_user=SimpleNamespace(id=100000001, is_bot=False, username="owner", first_name="Baxtiyor"),
        chat=SimpleNamespace(id=-1009000001001, title="JonBranding Team"),
        message_id=420,
        text=text,
        caption="",
        reply_to_message=reply_msg,
        bot=SimpleNamespace(me=_me),
        reply=_reply,
    )
    return msg, replies


def test_group_mention_forwards_reply_context_and_uses_attendance_fallback(monkeypatch):
    seen_contexts: list[dict] = []
    escalated: list[object] = []

    class _EmptyController:
        async def get_response(self, *, user_id, user_name, message, context):
            seen_contexts.append(dict(context))
            return ""

    import src.services.core.telegram.internal_reply_shadow as shadow

    monkeypatch.setattr(shadow, "escalate_to_harness", lambda d: escalated.append(d) or {"sent": False})

    dp = _FakeDispatcher()
    register_group_mention_handler(dp, msg_controller=_EmptyController())
    handler = dp.handlers[0]

    msg, replies = _make_message(
        text="Oʻzi bu qiz online ishlaydi",
        reply_text="📋 Davomat — 2026-12-16\n▫️ Alfinabonu Dizayner — kelmagan",
        reply_from_bot=True,
    )
    asyncio.run(handler(msg))

    assert len(seen_contexts) == 1
    assert "Davomat" in seen_contexts[0].get("reply_to_text", "")
    assert len(replies) == 1
    assert "Masofaviy jadvalni tekshirish kerak" in replies[0]
    assert len(escalated) == 1


def test_group_mention_returns_controller_answer_without_escalation(monkeypatch):
    escalated: list[object] = []

    class _AnsweringController:
        async def get_response(self, *, user_id, user_name, message, context):
            return "Tushundim, masofaviy jadvalni tekshirib qoʻyaman."

    import src.services.core.telegram.internal_reply_shadow as shadow

    monkeypatch.setattr(shadow, "escalate_to_harness", lambda d: escalated.append(d) or {"sent": False})

    dp = _FakeDispatcher()
    register_group_mention_handler(dp, msg_controller=_AnsweringController())
    handler = dp.handlers[0]

    msg, replies = _make_message(
        text="Oʻzi bu qiz online ishlaydi",
        reply_text="Davomat — 2026-12-16",
        reply_from_bot=True,
    )
    asyncio.run(handler(msg))

    assert replies == ["Tushundim, masofaviy jadvalni tekshirib qoʻyaman."]
    assert escalated == []


def test_fallback_returns_default_for_non_bot_reply():
    out = asyncio.run(
        _internal_reply_fallback(
            chat_id=-1009000001001,
            message_id=10,
            user_id=100000001,
            bot_id=999,
            text="Salom Oisha",
            reply_to_text="",
            replied_to_bot=False,
        )
    )
    assert out == DIRECT_CALL_FALLBACK
