"""Mijozga faqat egasi tasdiqlagan roʻyxatdagi narx boradi (egasi, 2026-12-21: "Roʻyxatdan aytsin").

Roʻyxatda yoʻq summa yoki dollardagi narx bor gap olib tashlanadi. Roʻyxatdan hisoblab chiqariladigan summa qoladi:
bir nechta xizmatning yigʻindisi, necha xil mahsulotga qadoq, toʻlovning yarmi, oldindan toʻliq toʻlovdagi besh foiz.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from itertools import combinations, product
from typing import List, Optional

from .dm_policy import _LEAD_DATA_RE
from .promise_filter import NEGATIVE, number

PRICE_REPLY = "Narx mahsulot va xizmat turiga qarab belgilanadi."
# Patent: davlat bojlari mahsulot/xizmat turlari (klasslar) soniga bogʻliq (egasi, 2026-12-11).
PATENT_PRICE_REPLY = (
    "Aniq narxni hisoblash uchun bir nechta maʼlumot kerak. "
    "Jami xarajat davlat bojlari, mahsulot yoki xizmat toifalari soni va "
    "ariza topshirish tartibiga qarab belgilanadi."
)
PRICE_REPLY_RU = "Цена зависит от продукта и вида услуги."
PATENT_PRICE_REPLY_RU = (
    "Чтобы посчитать точно, нужно уточнить несколько деталей. Общая сумма зависит от государственных пошлин, "
    "числа классов товаров или услуг и порядка подачи заявки."
)
_PATENT_RE = re.compile(r"patent|tovar belgi|\bboj|патент|товарн|пошлин", re.IGNORECASE)
# Raqam ichidagi nuqta/vergul (9.8 mln, 1,5 mln) gapni boʻlmaydi.
SENTENCE_RE = re.compile(r"(?:[^.!?\n]|(?<=\d)[.,](?=\d))+[.!?]*\s*")

_UNITS = r"mlrd|mln|million|млн|миллион\w*|ming|тыс\w*|\$|usd|dollar|доллар\w*|so.?m|sum|сум"
_NUMBER_WORDS = (
    r"bir|ikki|uch|to.?rt|besh|olti|yetti|sakkiz|to.?qqiz|o.?n|yigirma|o.?ttiz|qirq|ellik|oltmish|yetmish|sakson|"
    r"to.?qson|yuz|один|два|две|три|четыре|пять|шесть|семь|восемь|девять|десять|\w+надцать|двадцать|тридцать|сорок|"
    r"\w+десят|сто"
)
_CURRENCY = re.compile(r"у\.\s?е\.?", re.IGNORECASE)
_NEW = r"(?<!\d)(?<!\d[.,])"  # son boshidan oʻqiladi: ming xonali raqam filtrni sekinlashtirmasin
_RANGE_RE = re.compile(rf"{_NEW}(\d[\d.,]*)\s?[-–—]\s?(\d[\d.,]*)\s?({_UNITS})", re.IGNORECASE)
_TWO_UNITS = re.compile(  # 1 mln 320 ming
    rf"{_NEW}(\d+)\s*(?:mln|million|млн|миллион\w*)\s+(\d{{1,3}})\s*(?:ming|тыс\w*)", re.IGNORECASE)
_COUNTED = (  # «100 ming dona» pul emas
    r"\w*\.?\s+(?:dona|ta\b|nusxa|obunachi|mijoz|kishi|odam|litr|kilo|kg|tonna|шт|экз|подписч|клиент|человек|бутыл|литр|тонн)")
AMOUNT_RE = re.compile(
    rf"{_NEW}(?P<num>\d[\d.,]*(?: \d{{3}}){{0,4}})\s?(?P<unit>{_UNITS})(?!{_COUNTED})|\$\s?\d|"
    rf"\b(?:{_NUMBER_WORDS})\s+(?:yarim\s+)?(?:mln|million|ming|миллион|тысяч|dollar|доллар|evro|евро)",
    re.IGNORECASE,
)
_SEPARATOR = re.compile(r"[,;:]\s")
_TOGETHER = re.compile(r"birga|jami|hammasi|ikkala|ikkov|uchala|uchov|umumiy|вместе|итого|всего|\bоба\b|общ", re.IGNORECASE)
_APART = re.compile(r"alohida|отдельно|yoki|или", re.IGNORECASE)
_CLAUSE = re.compile(r"[^.,!?;:\n]+\??|\?")  # «?» bilan tugagani savol
_PARTS = re.compile(
    r"boshida|avval|yarmi|yarim|ikkiga|bo.?lib|qolgan|tasdiqla|boshlash|boshlanish|в начале|сначала|половин|част|остал|после|"
    r"для начала|для старта|чтобы начать", re.IGNORECASE)
_PREPAID = re.compile(  # tasdiqlangan yagona chegirma: 100% oldindan toʻlovda besh foiz
    r"oldindan|birdan|bir\s?yo.?la|birato.?la|(?:to.?liq|hammasini)\s+to.?la|besh foiz|предоплат|сразу|полност|впер[её]д|"
    r"пять процент", re.IGNORECASE)
_ONE = (r"\b(\d{1,3}|bir|ikki|uch|to.?rt|besh|olti|yetti|sakkiz|to.?qqiz|o.?n|"
        r"дв[ае]|три|четыре|пять|шесть|семь|восемь|девять|десять)")
_KINDS = re.compile(rf"{_ONE}\s*(?:ta\b|xil|tur\b|sku|mahsulot|вид|вкус|сорт|sort|товар|продукт|позиц)", re.IGNORECASE)
_CLASSES = re.compile(rf"{_ONE}\s*(?:ta\s+)?(?:klass|sinf|toifa|класс)", re.IGNORECASE)
_EXTRA = re.compile(r"\bhar\b|qo.?shimcha|keyingi|qolgan|\byana\b|кажд|дополн|следующ|остальн|втор|\bещ[её]\b", re.IGNORECASE)
# Mijoz aytgan summa narx qilib emas, gap mavzusi qilib olingan: «budjetingiz 5 mln ekan», «boshqalar 2 mln deyapti».
_THEIRS = re.compile(
    r"budj|byudj|бюдж|boshqa|raqobat|deya|dedi|degan|qiladigan|aytgan|aytya|ish(?:adi|yapti)|so.?mlik|topiladi|друг|конкурент|"
    r"предлага|говор|найд", re.IGNORECASE)
_WE_DO = re.compile(r"\bqil(?:am|ib)|\bber(?:am|a ol)|сдела|отда", re.IGNORECASE)
_IT_COSTS = re.compile(r"\bbo.?ladi|tushadi|будет", re.IGNORECASE)
_UNLISTED = re.compile(  # roʻyxatda yoʻq ishlar
    r"\b(?:sayt|smm|target|reklama|video|reel|foto|banner|vizitka|menyu|interyer|сайт|лендинг|смм|таргет|реклам|видео|фото|баннер|"
    r"меню)",
    re.IGNORECASE)
_PACKAGE = re.compile(r"paket|пакет", re.IGNORECASE)
_BETWEEN = re.compile(  # «nom, logo va yangi qadoq»
    r"[\wʻʼ'-]{0,40}\s{0,9}(?:,|\+|va|hamda|bilan|yoki|ham|и|с|плюс|или)\s{0,9}(?:\w{1,40}\s{1,9})?", re.IGNORECASE)
_MLN, _MING = 1_000_000, 1_000


@dataclass(frozen=True)
class _Service:
    """prices: oʻz narxi, extra: har qoʻshimchasi, apart: paket ichidagilar alohida olinsa. PRICE_LIST bilan bir xil."""
    name: re.Pattern
    prices: frozenset
    extra: frozenset = frozenset()
    apart: frozenset = frozenset()


def _service(pattern: str, *prices: int, extra: tuple = (), apart: tuple = ()) -> _Service:
    return _Service(re.compile(pattern, re.IGNORECASE), frozenset(prices), frozenset(extra), frozenset(apart))


_PACKING = _service(r"qado[qg]|packag|upakov|упаков|этикет|\bsku\b", 12 * _MLN, extra=(4 * _MLN,))
_CHECK = _service(r"tekshir|klass|провер|класс", 880 * _MING, extra=(440 * _MING,))
_SERVICES = (
    _service(r"\blogo|логотип|\bлого", 8 * _MLN),
    _service(r"naming|neyming|\bnom\b|\bnom(?:ni|i)\s+(?:top|tanla|o.?yla)|нейминг|назван", 10 * _MLN),
    _service(r"firma uslub|visual identity|vizual|фирменн", 18 * _MLN),
    _service(r"brend ?buk|brand ?book|брендбук", 24 * _MLN),
    _PACKING,
    _service(r"patent(?!\w*\s+tekshir)|tovar belgi|tezlashtirilgan|tezkor|oddiy tartib|(?<!проверка )(?<!проверку )патент|"
             r"товарн\w+ знак|ускорен", 5 * _MLN, 7 * _MLN),
    _CHECK,
)
_PACKAGES = (
    _service(r"standart|стандарт", 20 * _MLN, apart=(23 * _MLN, 25 * _MLN)),
    _service(r"premium|премиум", 55 * _MLN, apart=(65 * _MLN, 67 * _MLN)),
    _service(r"\bvip\b", 70 * _MLN, apart=(85 * _MLN, 87 * _MLN)),
)


def is_russian(text: str) -> bool:
    """Kirill yozuvidagi oʻzbekcha (ў, қ, ғ, ҳ) ruscha emas."""
    cyrillic, latin = re.findall(r"[а-яё]", text or "", re.I), re.findall(r"[a-z]", text or "", re.I)
    return len(cyrillic) > len(latin) and not re.search(r"[ўқғҳ]", text, re.I)


def price_reply_for(text: str, russian: bool = False) -> str:
    """Roʻyxatdan tashqari narx olib tashlanganda: patent boʻlsa davlat bojlari ham tilga olinadi."""
    if _PATENT_RE.search(text or ""):
        return PATENT_PRICE_REPLY_RU if russian else PATENT_PRICE_REPLY
    return PRICE_REPLY_RU if russian else PRICE_REPLY


def _factor(unit: str) -> Optional[int]:
    unit = unit.lower()
    for names, factor in ((("mlrd",), 1_000_000_000), (("mln", "million", "млн", "миллион"), 1_000_000),
                          (("ming", "тыс"), 1_000), (("so", "sum", "сум"), 1)):
        if unit.startswith(names):
            return factor
    return None  # dollar


def amounts(text: str) -> List[Optional[int]]:
    """Matndagi pul summalari soʻmda. None: dollarda yoki soʻz bilan yozilgan, bunga hech qachon ruxsat yoʻq."""
    return [value for value, _, _ in _split(text)]


def _split(text: str) -> List[tuple]:
    """Har summa, undan oldingi (avvalgi summagacha) va keyingi (vergulgacha) gap boʻlagi."""
    text, out, last = _RANGE_RE.sub(r"\1 \3 \2 \3", _CURRENCY.sub("usd", text or "")), [], 0
    text = _TWO_UNITS.sub(lambda found: f"{int(found[1]) + int(found[2]) / 1000:g} mln", text)
    for match in AMOUNT_RE.finditer(text):
        before, last = text[last:match.start()], match.end()
        after = _SEPARATOR.split(AMOUNT_RE.split(text[last:], maxsplit=1)[0])[0]
        factor, raw = _factor(match["unit"] or ""), (match["num"] or "").replace(" ", "")
        raw = raw.replace(",", ".") if raw.count(",") == 1 and len(raw.split(",")[1]) != 3 else raw.replace(",", "")
        if raw.count(".") > 1 or (raw.count(".") == 1 and len(raw.split(".")[1]) == 3 and factor == 1):
            raw = raw.replace(".", "")
        try:
            out.append((None if factor is None else int(round(float(raw) * factor)), before, after))
        except ValueError:
            out.append((None, before, after))
    return out


class _Talk:
    """Javob va suhbatdan bilinadigan narsa: qaysi xizmatlar, nechta mahsulot, oldindan toʻliq toʻlovmi."""

    def __init__(self, context: str, said: str) -> None:
        self.text, self.said = context, set(amounts(said))
        # Oxirgi oltitasi yetadi: yuzlab son yozilgan suhbatda yigʻindilar soni millionlab boʻlib, dastur qotib qoladi
        self.kinds = [count for word in _KINDS.findall(context) if (count := number(word))][-6:]
        self.classes = [count for word in _CLASSES.findall(context) if (count := number(word))][-6:]
        self.prepaid = bool(_PREPAID.search(context))
        self.services = self.named(context)
        self.packages = self.named(context, _PACKAGES)

    def named(self, text: str, known: tuple = _SERVICES) -> List[_Service]:
        return [service for service in known if service.name.search(text)]

    def count(self, service: _Service) -> list:
        return self.kinds if service is _PACKING else self.classes if service is _CHECK else []

    def prices(self, service: _Service) -> set:
        """Qadoqda necha xil mahsulot, tekshiruvda nechta klass boʻlsa, narx shunga qarab."""
        return set(service.prices) | {min(service.prices) + price * (count - 1)
                                      for price in service.extra for count in self.count(service)}

    def added(self, service: _Service) -> set:
        """Bitta qoʻshimchasi va hamma qoʻshimchasi birga."""
        return {price * times for price in service.extra for times in (1, *(count - 1 for count in self.count(service)))}

    def totals(self, services: List[_Service], every: bool = False) -> set:
        """Ikki va undan koʻp xizmatning yigʻindisi. every: aytilganlarning hammasi birga."""
        sizes = range(len(services) if every else 2, len(services) + 1)
        return {sum(prices) for size in sizes for chosen in combinations(services, size)
                for prices in product(*map(self.prices, chosen))}


def off_list(sentence: str, context: str = "", said: str = "") -> bool:
    """Gapdagi summa roʻyxatdan chiqmaydi, dollarda yoki gapdagi xizmatga tegishli emas.

    context: suhbatning oxiri va javobning hammasi, narx qaysi xizmatniki ekani shundan bilinadi. said: suhbatning oʻzi."""
    found = _split(sentence)
    if not found:  # suhbat faqat narx bor gap uchun qayta oʻqiladi
        return False
    talk, fine, doubtful = _Talk(f"{context} {sentence}", said), [], []
    for amount, before, after in found:
        if amount is None:
            return True
        known = amount in _allowed(talk, before, after, sentence) or _client_said(talk, amount, before, after, sentence)
        (fine if known else doubtful).append(amount)
    parts = fine[:8]  # yigʻindilar soni har summada ikki baravar oshadi, cheklanmasa butun dastur qotib qoladi
    sums = {sum(some) for size in range(2, len(parts) + 1) for some in combinations(parts, size)} if doubtful else set()
    return any(amount not in sums for amount in doubtful)  # «15 mln: nom 10 mln, patent 5 mln»


def _allowed(talk: _Talk, before: str, after: str, sentence: str) -> set:
    """Shu summa oʻrnida turishi mumkin boʻlgan hamma narx."""
    head = _SEPARATOR.split(before)[-1]
    here = _group(talk, before) if talk.named(head) else talk.named(after)
    if not here and _UNLISTED.search(f"{head} {after}"):
        return set()
    packages = talk.named(sentence, _PACKAGES) or (_PACKAGES if _PACKAGE.search(sentence) else [] if here else talk.packages)
    allowed = {price for package in packages
               for price in package.prices | (package.apart if _APART.search(sentence) else frozenset())}
    near = here or talk.named(before) or talk.named(sentence) or talk.services or ([] if packages else _SERVICES)
    together = _TOGETHER.search(before + after)
    if talk.named(head, _PACKAGES) and not talk.named(head):  # «PREMIUM 55 mln, ichida nom, logo…»
        near = []
    elif len(here) > 1 and not _APART.search(before):
        allowed |= talk.totals(here, every=True)  # «Nom va logo 18 mln soʻm»
    elif here or len(talk.services) < 2 or not together or talk.kinds:
        allowed |= {price for service in near for price in talk.prices(service)}
    if near and (not here or together and len(here) == 1):
        allowed |= talk.totals(talk.services)  # xizmatlar oldingi gaplarda aytilgan
    if _EXTRA.search(sentence):  # «har qoʻshimcha mahsulot 4 mln»
        allowed |= {price for service in near for price in talk.added(service)}
    if talk.prepaid:
        allowed |= {price * 95 // 100 for price in allowed}
    return allowed | {price // 2 for price in allowed} if _PARTS.search(sentence) else allowed


def _group(talk: _Talk, before: str) -> List[_Service]:
    """Summaga eng yaqin xizmat va unga «va», vergul bilan ulanganlari. «Nom bor boʻlsa logo» da faqat logo."""
    places = sorted(((found.start(), found.end(), service) for service in _SERVICES for found in service.name.finditer(before)),
                    key=lambda place: place[:2])
    group, start = [], None
    for left, right, service in reversed(places):
        if start is not None and not _BETWEEN.fullmatch(before[right:start]):
            break
        group, start = [*group, service] if service not in group else group, left
    return group


def _client_said(talk: _Talk, amount: int, before: str, after: str, sentence: str) -> bool:
    """Mijozning oʻz summasi: rad etilyapti, boshqalarning narxi yoki budjeti. «Mayli, logo 5 mln» bunga kirmaydi."""
    if amount not in talk.said:
        return False
    clause = f"{_SEPARATOR.split(before)[-1]} {amount} {after}"
    if NEGATIVE.search(clause):
        return True
    named = talk.named(sentence)
    covers = bool(named) and sum(min(service.prices) for service in named) <= amount  # «10 mln ga logo sigʻadi»
    if _WE_DO.search(clause):
        return False
    return covers or bool(_THEIRS.search(clause)) and not _IT_COSTS.search(clause)


def split_tag(reply: str) -> tuple[str, str]:
    tag = _LEAD_DATA_RE.search(reply or "")
    return _LEAD_DATA_RE.sub("", reply or "").strip(), f"\n{tag.group(0)}" if tag else ""


def _without_question(clause: re.Match) -> str:
    return " " if clause[0].endswith("?") and not AMOUNT_RE.search(clause[0]) else clause[0]


def drop_price_figures(reply: str, user_text: str = "") -> str:
    """Roʻyxatda yoʻq yoki dollardagi narx bor gaplarni olib tashlaydi, oʻrniga umumiy javob yozadi."""
    body, tag = split_tag(reply)
    body, user_text = _CURRENCY.sub("usd", body), user_text[-3000:]  # suhbat har gapda qayta oʻqiladi, uzuni hisobni choʻzadi
    # «Logongiz bormi?» degan savol boshqa xizmat narxini oʻzgartirmaydi
    context = user_text + " " + _CLAUSE.sub(_without_question, body)
    kept = [sentence for sentence in SENTENCE_RE.findall(body) if not off_list(sentence, context, user_text)]
    if len(kept) == len(SENTENCE_RE.findall(body)):
        return reply
    russian, text = is_russian(body), "".join(kept).strip()
    if "qarab belgilanadi" not in text and "зависит от" not in text:
        text = f"{price_reply_for(context, russian)} {text}".strip()
    return text + tag
