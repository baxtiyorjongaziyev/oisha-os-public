"""Owner PM requests must stay in the owner's direct chat."""

import re

from src.services.core.dispatcher.handlers_codex import _owner_dm

REQUEST = re.compile(r"(?:/pm(?:@jonairobot)?(?:\s+|$)|pm\s*[,:\-]\s*)(.*)", re.I | re.S)


def register_pm_handlers(dispatcher, owner_id):
    async def _request(message):
        return _owner_dm(message, owner_id) and bool(REQUEST.fullmatch((message.text or "").strip()))

    @dispatcher.message(_request)
    async def owner_pm(message):
        from src.services.core.owner_pm import run

        match = REQUEST.fullmatch(message.text.strip())
        result = await run(match[1].strip())
        await message.answer(
            result.raw["text"], parse_mode="HTML", disable_web_page_preview=True, protect_content=True,
        )
