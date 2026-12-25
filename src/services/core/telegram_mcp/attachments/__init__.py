"""Telegram ulagichining media vositalari: yuborish, oʻqish, joylashuv, stiker, hikoya.

``register()`` ularni ``telegram_mcp`` serveriga qoʻshadi va shu nomdagi eski
vositalarni almashtiradi. Eskilari serverda papka (MCP Roots) sozlanmagani uchun
ishlamas, lekin xatoni oddiy matn qilib qaytargani uchun amal "bajarildi" boʻlib
koʻrinardi. Bu yerdagi har bir xato istisno boʻlib chiqadi.
"""
from __future__ import annotations

from typing import Any


def register() -> list[str]:
    from telegram_mcp.runtime import ToolAnnotations, mcp

    from . import extras, read, send
    from .sources import media_root, prune

    media_root()
    prune()
    names: list[str] = []
    for module in (send, extras, read):
        for spec in module.TOOLS:
            _install(mcp, ToolAnnotations, spec)
            names.append(spec.name)
    return names


def _install(server: Any, annotations: Any, spec: Any) -> None:
    if server._tool_manager.get_tool(spec.name) is not None:
        server.remove_tool(spec.name)
    server.add_tool(
        spec.handler,
        name=spec.name,
        title=spec.title,
        annotations=annotations(
            title=spec.title, readOnlyHint=spec.read, destructiveHint=spec.destructive, openWorldHint=True,
        ),
        structured_output=False,
    )
