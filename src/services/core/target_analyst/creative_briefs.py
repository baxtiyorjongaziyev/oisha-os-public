"""Stage 4: Generate new ad creative briefs (TZ) from Meta insights + call objections."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, List, Sequence


@dataclass(frozen=True)
class CreativeInput:
    """Input signal combining winning/fatigued ad performance and call objections."""

    ad_name: str
    won_deals: int = 0
    ctr: float = 0.0
    objections: tuple[str, ...] = ()


@dataclass(frozen=True)
class CreativeBrief:
    """Structured creative brief / script (TZ) for marketing & video production."""

    title: str
    hook: str
    body: str
    cta: str
    target_objection: str


_OBJECTION_HOOKS = {
    "narx": "Reklama arzon lid emas, haqiqiy sotuv olib kelishi kerak — byudjetingiz qayerga ketayotganini bilasizmi?",
    "muddat": "Bitta loyihani oylab kutish shart emas: birinchi natijani necha kunda koʻrish mumkin?",
    "kafolat": "Natija boʻlmasa-chi? Jon Brandingʻda har bir bosqich raqam va shartnoma bilan oʻlchanadi.",
}


def _pick_hook(objection: str, ad_name: str) -> str:
    low = (objection or "").lower()
    for key, hook in _OBJECTION_HOOKS.items():
        if key in low:
            return hook
    return f"«{ad_name}» yoʻnalishida mijozlar eng koʻp soʻraydigan savolga 30 soniyada aniq javob."


def build_creative_briefs(inputs: Iterable[CreativeInput], *, limit: int = 5) -> List[CreativeBrief]:
    """Build actionable creative briefs from top ads and real call objections."""
    ranked = sorted(inputs, key=lambda x: (x.won_deals, x.ctr), reverse=True)
    briefs: List[CreativeBrief] = []
    for item in ranked:
        if len(briefs) >= limit:
            break
        objs = item.objections or ("umumiy eʼtiroz",)
        for obj in objs:
            if len(briefs) >= limit:
                break
            briefs.append(
                CreativeBrief(
                    title=f"{item.ad_name} — «{obj}» eʼtiroziga yangi kreativ",
                    hook=_pick_hook(obj, item.ad_name),
                    body=(
                        f"Asos: «{item.ad_name}» (sotuv={item.won_deals}, CTR={item.ctr:.2f}%). "
                        f"Mijoz qoʻngʻiroqlarida uchragan «{obj}» savolini birinchi 5 soniyada yoping va real keys koʻrsating."
                    ),
                    cta="Izohlarda «+» qoldiring yoki bepul auditga yoziling.",
                    target_objection=obj,
                )
            )
    return briefs


def format_creative_briefs_pack(briefs: Sequence[CreativeBrief]) -> str:
    """Format generated creative briefs into a clean Telegram message."""
    if not briefs:
        return "✍️ Kopirayter TZ: yangi kreativ tayyorlash uchun signal topilmadi."
    lines = ["✍️ Kopirayter Agent — Yangi kreativ TZ paketi:"]
    for idx, b in enumerate(briefs, start=1):
        lines.append(
            f"{idx}. {b.title}\n"
            f"   Hook: {b.hook}\n"
            f"   Asosiy qism: {b.body}\n"
            f"   CTA: {b.cta}"
        )
    return "\n".join(lines)
