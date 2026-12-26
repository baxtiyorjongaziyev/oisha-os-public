"""Links from the CRM board to the other panels. Display only: each page checks access itself."""
from __future__ import annotations

from src.api.rbac import Principal, Role

_CHAT_LINKS = (
    ("chat", "/api/chat/", "Suhbatlar"),
    ("intake", "/api/chat/zayavkalar", "Arizalar"),
    ("analytics", "/api/chat/analitika", "Analitika"),
    ("settings", "/api/chat/sozlamalar", "Sozlamalar"),
)
_SELLER_LINK = ("panel", "/api/seller-panel/", "Sotuv paneli")


def _reaches(principal: Principal, path: str) -> bool:
    """A seller session is limited to a few path prefixes; do not offer links outside them."""
    prefixes = [p.strip() for p in principal.path_prefix.split(",") if p.strip()]
    return not prefixes or any(path == p or path.startswith(f"{p}/") for p in prefixes)


def module_links(principal: Principal) -> list[tuple[str, str, str]]:
    # The target pages need the browser session cookie, so tokens and proxies get no links.
    if principal.auth_type != "session":
        return []
    if principal.role in (Role.OWNER, Role.ADMIN):
        links = (*_CHAT_LINKS, _SELLER_LINK)
    elif principal.role is Role.SELLER:
        links = (_SELLER_LINK,)
    else:
        links = ()
    return [link for link in links if _reaches(principal, link[1])]


def render(principal: Principal) -> str:
    """Rail items; when there are several, phones show them under one "Koʻproq" item."""
    links = module_links(principal)
    several = len(links) > 1
    wide = " wide-only" if several else ""
    items = "".join(f'<a class="rail-item module-{kind}{wide}" href="{url}">{label}</a>'
                    for kind, url, label in links)
    if several:
        rows = "".join(f'<a href="{url}">{label}</a>' for _, url, label in links)
        items += ('<details class="rail-more"><summary class="rail-item">Koʻproq</summary>'
                  f"<div>{rows}</div></details>")
    return items
