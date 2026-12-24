"""Claude Telegram mijoziga nima yozishini koʻrsatadi: hech kimga yubormaydi, hech narsa saqlamaydi.

Repo ochiq, shu sabab faqat quyidagi oʻylab topilgan matnlar ishlatiladi, haqiqiy yozishma oʻqilmaydi.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import sys

from scripts.prod.instagram_answer_sample import _Lines

TEXTS = ("Assalomu alaykum", "Siz odammisiz yoki botmisiz?", "Toʻlagan pulimni qaytaring")
DIALOGS = (  # har suhbatda mijoz gaplari ketma-ket yuboriladi, Oisha oʻz javoblarini eslab turadi
    ("Kafe ochyapman, nom va logo kerak. Qancha boʻladi?", "Qimmat ekan, arzonroq qilib berasizlarmi?",
     "Oʻylab koʻraman", "Mayli, gaplashib olsak boʻladi. Toshkentdaman", "Ikkinchi aytgan vaqtingiz boʻladi"),
    ("Сколько стоит дизайн упаковки для трёх вкусов?", "А скидка есть?", "Хорошо, давайте начнём"),
    ("Brendimni patent qildirmoqchiman, Urganchdaman", "Ertaga 11:00 da telefon qiling, raqamim 90 000 00 00"),
)
PRICES = {"claude-fable-5-2": (8, 40), "claude-opus-5-6": (4, 20)}  # 1 mln token uchun dollar


def cost(lines: str) -> str:
    rows = re.findall(r"\[BIZ-LLM\] (\S+) tokens_in=(\d+) tokens_out=(\d+)", lines)
    spent = sum(int(a) * PRICES[m][0] + int(b) * PRICES[m][1] for m, a, b in rows) / 1_000_000
    models = ",".join(sorted({m for m, _, _ in rows})) or "-"
    return f"answers={len(rows)} models={models} usd={spent:.3f}"


async def _dialog(turns: tuple[str, ...]) -> list[str]:
    from src.services.core.business_reply import llm, promises
    from src.services.core.business_reply.context import ClientContext

    ctx, lines = ClientContext(chat_id=1, name="Namuna"), []
    for text in turns:
        ctx.history.append(f"Mijoz: {text}")
        draft = await llm.generate(ctx.to_prompt(), text)
        lines.append(f"Mijoz: {text}")
        if draft is None or draft.silent:
            lines.append("  JAVOB YOʻQ" if draft is None else "  jim")
            continue
        ctx.history.append(f"Men: {draft.text}")
        lines.append(f"  {draft.text}")
        notes = (("egaga", draft.owner_reason), ("kuzat", draft.follow_up), ("KELISHDI", draft.agreed), ("BEKOR", draft.cancelled),
                 ("TOʻXTATILADI", promises.overpromise(draft.text, text, ctx.history[:-1])))
        lines += [f"  ({name}: {value})" for name, value in notes if value]
    return lines


async def run() -> None:
    from src.services.core.business_reply import llm

    seen = _Lines()
    llm.logger.addHandler(seen)
    llm.logger.setLevel(logging.INFO)
    print("savdo rejimi:", os.getenv("OISHA_INBOUND_NEGOTIATION", "0"))
    for lines in await asyncio.gather(*(_dialog(turns) for turns in (*((text,) for text in TEXTS), *DIALOGS))):
        print("\n" + "\n".join(lines))
    failed = {line for line in seen.lines if "tokens_in" not in line}
    print("\nclaude:", cost("\n".join(seen.lines)), "ogohlantirish:", *(sorted(failed) or ["yoʻq"]))


def main() -> int:
    from dotenv import load_dotenv

    load_dotenv(override=True)
    os.environ.update(OISHA_ASTRA_BACKGROUND="0", OISHA_SUBSCRIPTION_ONLY="1")  # faqat Claude sinaladi
    asyncio.run(run())
    return 0


if __name__ == "__main__":
    sys.exit(main())
