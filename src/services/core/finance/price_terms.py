"""Parse one explicit contract price, never extrapolate from transfers or balances."""
from __future__ import annotations

import re
from decimal import Decimal

_LABEL = re.compile(
    r"\b(?:kelishilgan (?:jami )?(?:narx[i]?|summa(?:si)?|qiymat[i]?)"
    r"|shartnoma(?:ning)? (?:umumiy )?(?:summa(?:si)?|qiymati|narxi)"
    r"|(?:jami|umumiy|toʻliq) (?:loyiha )?(?:narx[i]?|qiymati)"
    r"|loyiha(?:ning)? (?:jami|umumiy|toʻliq) (?:narxi|qiymati)"
    r"|келишилган нархи?|шартнома суммаси|жами лойиҳа нархи"
    r"|(?:сумма|стоимость) договора|согласованная цена|общая стоимость проекта"
    r"|agreed (?:price|total)|contract (?:price|total|amount)|total project (?:price|cost))\b"
)
_CAUTION = re.compile(
    r"[?%~≈±❓❔]|\b(?:avans|oldindan|toʻlov|tolov|tushum|chek|kirim|qoldiq|qarz|tarif|chegirma"
    r"|boj|soliq|qqs|byudjet|budjet|taxmin|taklif|balki|ehtimol|emas|eski|avval|misol|bekor"
    r"|аванс|скидк|остат|сч[её]т|тариф|бюджет|оплат|пример|приблиз|стар[аы]|не\b"
    r"|payment|paid|deposit|balance|budget|discount|tariff|quote|estimate|approx|maybe|old\b|not\b)"
)
_CURRENCY = r"(?:usd|dollars?|доллар(?:а|ов)?|\$|uzs|soʻ?m|с[уў]м)"
_PRICE = re.compile(
    rf"(?:(?P<before>{_CURRENCY}) *)?"
    r"(?P<number>[0-9]+(?:[ .,][0-9]+)*)"
    r"(?: *(?P<scale>mln|million|млн))?"
    rf"(?: *(?P<after>{_CURRENCY}))?"
)
_INTEGER = re.compile(r"[1-9][0-9]{0,12}|[1-9][0-9]{0,2}([ .,])[0-9]{3}(?:\1[0-9]{3}){0,3}")
_PROJECT_CODE = re.compile(r"\bprj-[0-9]+\b")
_FULL = r"(?:toʻ?liq|полностью|full)"
_VERBAL = re.compile(r"(?:mijoz bilan )?([^\n]+?) *ga kelishdik\.?")
_EXTRA_AMOUNT = re.compile(rf"\d|\$|\b{_CURRENCY}\b")


def _integer(number: str, millions: bool) -> int | None:
    if millions:
        if not re.fullmatch(r"(?:0|[1-9][0-9]{0,6})(?:[.,][0-9]{1,2})?", number):
            return None
        value = int(Decimal(number.replace(",", ".")) * 1_000_000)
        return value or None
    if _INTEGER.fullmatch(number):
        digits = re.sub(r"[ .,]", "", number)
        return int(digits) if len(digits) <= 13 else None
    return None


def _normalize(text: str) -> str:
    clean = re.sub(r"[\x27\x60‘’ʻʼ]", "ʻ", text.casefold())
    return re.sub(r"[^\S\n]+", " ", clean).strip()


def split_declaration(text: str) -> tuple[str, str] | None:
    """Retain even invalid offers so a competing declaration can veto a price."""
    clean = _normalize(text or "")
    label = _LABEL.search(clean)
    if label:
        return clean[:label.start()].strip(), clean[label.start():]
    prefix, _, last = clean.rpartition("\n")
    if _VERBAL.fullmatch(last.strip()):
        return prefix.strip(), last.strip()
    return None


def parse_total(text: str, *, direct: bool = False) -> tuple[int, str] | None:
    """Allow a bare amount only in an authorized reply to a specific total-price question."""
    if not text or len(text) > 4096:
        return None
    clean = _normalize(text)
    if _CAUTION.search(clean) or len(_PROJECT_CODE.findall(clean)) > 1:
        return None
    parts = split_declaration(clean)
    if parts:
        prefix, declaration = parts
        if direct and re.search(r"\w", prefix):
            return None
        if _EXTRA_AMOUNT.search(_PROJECT_CODE.sub("", prefix)):
            return None
        if label := _LABEL.match(declaration):
            clean = re.sub(r"^ *(?:[:=–—]|- +)?\s*", "", declaration[label.end():])
        elif verbal := _VERBAL.fullmatch(declaration):
            clean = verbal[1]
        else:
            return None
    elif not direct:
        return None
    else:
        clean = re.sub(rf"^{_FULL} *:? *", "", clean)
    clean = clean.removesuffix(".").strip()
    if direct:
        clean = re.sub(rf" +{_FULL}$", "", clean)
    match = _PRICE.fullmatch(clean)
    if not match or bool(match["before"]) == bool(match["after"]):
        return None
    amount = _integer(match["number"], bool(match["scale"]))
    if amount is None:
        return None
    unit = match["before"] or match["after"]
    currency = "USD" if unit.startswith(("usd", "dollar", "доллар", "$")) else "UZS"
    return amount, currency
