"""Izoh va Direct javobidan oldingi oxirgi toʻsiq: egasi tasdiqlamagan vaʼda va begona havola mijozga ketmaydi.

Gap boʻlaklab oʻqiladi: «muammo yoʻq, chegirma qilamiz» dagi «yoʻq» chegirmaga tegishli emas, «chegirma qilmaymiz» esa
vaʼda emas. Narxni `dm_prices.py` alohida tekshiradi. Qoliplarga asoslangan: noodatiy yozilgan vaʼda oʻtib ketishi mumkin.
"""
from __future__ import annotations

import re

_I = re.IGNORECASE
# «8 000 000 soʻm» telefon emas.
PHONE_LIKE = re.compile(r"\+?\d[\d ()-]{7,}\d(?!\d|\s*(?:so.?m|sum|сум))", _I)
_NEVER = re.compile(r"https?://|www\.|\[LEAD_DATA|(?<![\d.,])(?!(?:5|50|100)\s*%)\d[\d.,]*\s*%", _I)
_SENTENCE = re.compile(r"[^.!?\n]+")
_FILLER = re.compile(r",\s*(?:albatta|afsuski|hozircha|конечно|к сожалению|увы)\s*,?", _I)
_CLAUSE = re.compile(r"[,;:()—–]|\s-\s|\b(?:lekin|ammo|biroq|но|зато)\b", _I)
NEGATIVE = re.compile(  # «bir haftaga qolmay» va «kamaytiramiz» esa vaʼda
    r"\b(?!qolmay\b|kamay)\w+may\w*|\bemas\w*|\w+mas(?:lig\w*|\b)|\bolmas\w*|\byo.?q\b|\bне\b|\bнет\b|\bнельзя\b", _I)
_NO_BEFORE = re.compile(r"\b(?:не|нет|без|никак\w+)(?:\s+\w+){0,2}\s*$", _I)

_DISCOUNT = re.compile(r"chegirma|skidka|скид(?:к|ок)|yarim narx|пол ?цены", _I)
_OFFER = re.compile(
    r"\bber|\bqil|\bbo.?ladi|\bbor\b|foiz|процент|\d|сдела|\bда(?:ем|ём|м|ю|дим|ть)\b|предостав|\bесть\b|\bбудет\b", _I)
_CHEAPER = re.compile(
    r"tushib\s+ber|(?:tushir|kamaytir|pasaytir)(?:am|ib|dim|dik)|narx\w*\s+(?:\w+\s+){0,2}tushir|"
    r"arzon\w*\s+(?:\w+\s+)?(?:qil(?:am|ib)|ber(?:am|ib))|\byon\s+bos|"
    r"narxda\s+(?:\w+\s+)?kelish|o.?sha\s+narx\w*\s+(?:\w+\s+){0,2}(?:qil|ber)|(?:alohida|maxsus)\s+narx\w*\s+(?:qil|ber)|"
    r"aytgan\s+(?:summa|narx|pul)\w*\s+(?:rozi|kelish|qil|bo.?ladi)|kechib\s+(?:yubor|ber)|"
    r"дешевле\s+(?:сдела|отда)|\b(?:с?дела|отда)\w*\s+(?:\w+\s+){0,2}дешевле|\bуступ(?:им|лю)|\bсни(?:зим|жаем)|"
    r"\bскин(?:ем|у)\b", _I)
# Tasdiqlangan yagona chegirma: 100% oldindan toʻlovda besh foiz.
_FULL = re.compile(r"\b(?:(?:100|yuz|сто)\s*(?:%|foiz\w*|процент\w*)|стопроцентн\w*)", _I)
_FIVE = re.compile(r"\b(?:besh|5)\s*foiz\w*|\b(?:пят(?:ь|и|ью)|5)\s*процент\w*|\b5\s*%", _I)
_OTHER_PERCENT = re.compile(
    r"\b(?:o.?n|yigirma|o.?ttiz|qirq|ellik)\s+(?:\w+\s+)?foiz|\b(?!(?:5|50|100)\b)\d+\s*(?:foiz|процент)|"
    r"(?:надцать|двадцать|тридцать|десят[ьи]?)\s+(?:\w+\s+)?процент", _I)
_ONLY = re.compile(r"\bfaqat\b|\bтолько\b", _I)
_UPFRONT = re.compile(r"oldindan|birdan|bir\s?yo.?la|to.?liq\s+to.?la|предоплат|сразу|полност|впер[её]д", _I)
_GUARANTEE = re.compile(
    r"kafolat\w*\s+(?:ber|qil|bor\b)|kafolatl[ai]|kafolat bilan|гарантиру|гарантированн|"
    r"\bда(?:ем|ём|м|ю|дим)\s+(?:\w+\s+)?гаранти|гаранти\w*\s+(?:да|есть)", _I)

_AMOUNT = (r"(?:\d+(?:\s*[-–]\s*\d+)?|bir necha|bir|ikki|uch|to.?rt|besh|olti|yetti|sakkiz|to.?qqiz|o.?n|yigirma|o.?ttiz|"
           r"пару|несколько|одн\w+|один|дв[аеу]х?|тр[иё]х?|четыре|пять|шесть|семь|восемь|девять|десять)")
_UNIT = r"(?:ish\s+|рабоч\w+\s+)?(kun|hafta|soat|oy(?=\b|da|ga|lik|cha)|дн|день|недел|час(?:а|ов)?\b|месяц)"
_DURATION = re.compile(rf"\b({_AMOUNT})\s*{_UNIT}", _I)
_CALL = re.compile(r"qo.?ng.?iroq|gaplash|uchrash|позвон|созвон|встре", _I)
_WEEKDAY = (r"(?:\b(?:du|se|chor|pay|yak)?shanba|\bjuma\b|"
            r"\b(?:к|в|до)\s+(?:понедельник|вторник|сред|четверг|пятниц|суббот|воскресен))")
_TIME = re.compile(
    rf"{_DURATION.pattern}|{_WEEKDAY}|\bза\s+(?:недел|месяц|день|час)|\bв течение\b|oxirigacha|\bдо конца\b|"
    r"(?:ochilish|bayram|yil|oy|hafta)\w*gacha|\bк\s+(?:открыти|запуск|праздник|сроку|нов\w+ год)|"
    r"\b(?:(?:shu|keyingi|kelasi) (?:hafta|oy)|ertaga|ertasi|bugun|indin|завтра|сегодня)", _I)
_DONE = re.compile(  # «nomingiz tayyormi» va «tayyor ishlarimiz» vaʼda emas
    r"tayyor\s+(?:bo.?l(?!sa|gan)|qil)|tayyorla[yb]|tayyor\s*$|\bbit(?:adi|ir|kaz)|topshir(?:am|ib)|\btugat|"
    r"qilib\s+(?:ber(?!sa)|qo.?y)|yetkaz[ai]|qo.?lingiz(?:da|ga)|(?:logo|nom|qadoq|dizayn)\w*\s+(?:\w+\s+)?olasiz|"
    r"variant\w*\s+(?:\w+\s+)?(?:tashla|yubor|ko.?rsat)|"
    r"вариант\w*\s+(?:\w+\s+)?(?:покаж|пришл)|(?:покаж|пришл)\w*\s+(?:\w+\s+)?вариант|"
    r"сдела(?:ем|ю)|будет готов|готов\w*\s+(?:будет|за\b|через\b)|сдадим|закончим|"
    r"получ(?:ите|аете)\s+(?:\w+\s+)?(?:логотип|назван|упаков|дизайн|вариант|готов)", _I)
_IN_TIME = re.compile(r"\bulgur(?:am|ib)|\b(?:успе(?:ем|ваем)|справимся|управимся)\b(?!\s+ли\b)", _I)
_IF = re.compile(r"\w+sa(?:ngiz(?:lar)?|k|m)?\b|\bесли\b|\bкогда\b", _I)


_REFUND = re.compile(r"\bpul\w*\s+(?:\w+\s+){0,2}qayta(?:r|di)|\bqaytarib ber|\bверн[её]м(?!ся)|возврат|вернуть деньги", _I)
_ADVICE = r"(?:maslahat|konsult|suhbat|консульт)\w*"
_FREE_ADVICE = re.compile(rf"(?:bepul|бесплатн\w*)\s+(?:\w+\s+)?{_ADVICE}|{_ADVICE}\s+(?:\w+\s+)?(?:bepul|бесплатн\w*)", _I)
_FREE = re.compile(
    r"\b(?:bepul|tekin|bonus|aksiya)|\bsovg.?a(?:\s*$|\w*\s+(?:qil|ber|sifatida|tariqasida))|\bsovg.?amiz|qo.?shib\s+beram|"
    r"бесплатн|бонус|в подарок|\b(?:по)?дарим|\bакци[яию]", _I)
_RESULT = re.compile(
    r"\b(?:sotuv|savdo|mijoz|daromad)\w*\s+(?:\w+\s+){0,3}(?:oshadi|oshir(?:adi|ib|am)|ko.?pay(?:adi|tir))|"
    r"(?:patent|ro.?yxat|guvohnoma)\w*\s+(?:\w+\s+){0,2}(?:aniq|albatta|(?:100|yuz)\s+foiz)|"
    r"(?:aniq|albatta|hammasi|(?:100|yuz)\s+foiz)\s+(?:\w+\s+){0,2}(?:patent|ro.?yxatdan o.?ta)|(?:100|yuz)\s+foiz\s+natija|"
    r"(?:точно|стопроцентно)\s+(?:получ|зарегистр)|продаж\w*\s+(?:\w+\s+)?(?:вырас|увелич|подн)|^\W*oshadi\b|"
    r"\b(?:\d+|ikki|uch|to.?rt|besh|bir necha)\s*barobar|\bв\s+(?:\d+|два|три|несколько)\s+раз", _I)
_ENDLESS = re.compile(  # tuzatishlar soni shartnomada
    r"\bcheksiz|cheklanmagan|yoq(?:ma|qu)\w*ncha|неогранич|пока\s+(?:вам\s+)?не\s+понрав", _I)
_NO_REFUSAL = re.compile(r"\brad\s+(?:etilmay|javobi\s+(?:\w+\s+)?(?:olmay|bo.?lmay))|\bне\s+откажут", _I)
_LATER = re.compile(  # tasdiqlangan shart bitta: yarmi boshida, yarmi natija tasdiqlangach
    r"\bhar oy\w*\s+(?:\w+\s+){0,3}to.?la|\boyma.?oy|muddatli to.?lov|\bnasiya|\bkeyin\s+(?:to.?lay|berar)|\bpul\w*\s+keyin|"
    r"\boy(?:ga|gacha|da)\s+(?:\w+\s+)?bo.?lib|\b(?:uch|to.?rt|besh|olti|[3-9])\s*(?:qism|marta|ga\s+bo.?l)|рассрочк|"
    r"кажд\w+ месяц|\bпотом\s+оплат|после (?:\w+\s+)?продаж|пойдут продажи|"
    r"плат\w*\s+(?:\w+\s+)?(?:потом|по факту|после\s+(?:результат|работ|готов|сдач|заверш))", _I)
_ALL_LATER = re.compile(r"\b(?:hammasi|pul|to.?liq)\w*\s+(?:\w+\s+){0,3}\w+(?:gach|gandan\s+keyin)\s+(?:\w+\s+)?to.?la", _I)
_NO_UPFRONT = re.compile(  # yarmi har doim boshida olinadi
    r"\b(?:avans|zaklad|oldindan\s+(?:to.?lov|pul)|предоплат|аванс)\w*\s+(?:\w+\s+)?"
    r"(?:(?:shart|kerak)\s+emas|yo.?q|(?:olma|so.?rama|to.?lama)y|не\s+(?:нуж|треб|бер|обяз))|\bбез\s+(?:предоплат|аванс)|"
    r"\bavanssiz", _I)
_HALF = re.compile(r"yarm|yarim|ikkiga|половин|пополам", _I)
_HALVES = re.compile(r"bog.?liq|hajm|aniqlab|hisoblab|ikkiga|yarmi|tasdiq|natija|завис|объ[её]м|половин|утвержд|уточн", _I)
_FEES_IN = re.compile(  # davlat bojlari har doim alohida
    r"\bboj\w*\s+(?:\w+\s+){0,2}(?:ichida|kiradi|qo.?shilgan|shu\s+(?:narx|summa|pul|paket)|(?:o.?zimiz|biz)\s+(?:\w+\s+)?to.?la)|"
    r"boshqa\s+(?:hech\s+)?(?:narsa|pul|to.?lov)\w*\s+(?:to.?lama|yo.?q)|\bвс[её]\s+(?:уже\s+)?включено|"
    r"пошлин\w*\s+(?:(?!не\b)\w+\s+){0,2}(?:включен|вход[ия]т|платим|оплатим|оплачиваем)|"
    r"(?:включая|вход[ия]т|платим|оплатим|оплачиваем)\s+(?:\w+\s+)?пошлин", _I)
_FEES_REFUSED = re.compile(r"\bne\b|\bemas\b|\bkirmay|\bне\b|alohida|отдельн", _I)
_LINK = re.compile(r"\b(?!jonbranding\.uz\b)[\w-]+\.(?:uz|com|ru|me|org|net|io|site|online|link|shop|biz)\b", _I)
_HUMAN = re.compile(
    r"\b(?:odam|inson)\s+bilan\s+(?:gaplash|yozish)\w*yapsiz|\b(?:отвечает|пишет)\s+(?:\w+\s+)?(?:жив|реальн|менеджер|человек)|"
    r"\b(?:odam|inson|menejer|operator|xodim|sotuvchi)man\b|\bmen\s+(?:tirik|haqiqiy|jonli)|\bismim\b(?!\s+oisha)|"
    r"\bя\s+(?:жив|реальн|настоящ|менеджер|человек|оператор)|меня зовут(?!\s+ойша)", _I)


def unsafe(text: str, said: str = "", asked: str = "") -> bool:
    """Matnda avtomatik yuborib boʻlmaydigan gap bor (izoh ham, Direct ham). said: suhbat, asked: mijozning hozirgi gapi."""
    if any(rule.search(text) for rule in (_NEVER, PHONE_LIKE, _NO_REFUSAL, _HUMAN, _ENDLESS)):
        return True
    return any(link.lower() not in said.lower() for link in _LINK.findall(text)) or any(
        _deadline(clauses) or _offer(clauses, f"{asked} {text}") or _extra_terms(clauses) for clauses in _split(text))


def refused(clause: str, found: re.Match) -> bool:
    """Rad javobi aynan shu soʻzga tegishli: «chegirma qilmaymiz», «не делаем скидок»."""
    word = clause.rfind(" ", 0, found.end()) + 1  # topilgan joy soʻz oʻrtasida tugashi mumkin: «kafolat ber|maymiz»
    return bool(NEGATIVE.search(clause, word) or _NO_BEFORE.search(clause[:found.start()]))


def _split(text: str) -> list[list[str]]:
    return [_CLAUSE.split(sentence) for sentence in _SENTENCE.findall(_FILLER.sub(" ", text))]


def _said(rule: re.Pattern, clause: str) -> bool:
    return any(not refused(clause, found) for found in rule.finditer(clause))


def _offer(clauses: list[str], text: str) -> bool:
    """Tasdiqlanmagan chegirma yoki kafolat."""
    if any(_said(_CHEAPER, clause) or _said(_GUARANTEE, clause) for clause in clauses):
        return True
    offers = [_FULL.sub("", clause) for clause in clauses if _said(_DISCOUNT, clause)]
    sentence = _FULL.sub("", ", ".join(clauses))
    if offers and (_FIVE.search(sentence) or _ONLY.search(sentence)):
        return bool(_OTHER_PERCENT.search(sentence)) or not _UPFRONT.search(text)
    return any(map(_OFFER.search, offers))


def _deadline(clauses: list[str]) -> bool:
    """«Juma kuni tayyor boʻladi», «ulguramiz». «Shu hafta yozsangiz, qilib beramiz» esa muddat emas."""
    if any(_said(_IN_TIME, clause) for clause in clauses):
        return True
    ready = [_said(_DONE, clause) and not _CALL.search(clause) for clause in clauses]
    return any(_said(_TIME, clause) and (done or any(ready) and not _IF.search(clause)) for clause, done in zip(clauses, ready))


def _extra_terms(clauses: list[str]) -> bool:
    """Bepul ish, natija vaʼdasi, pulni qaytarish, bojni oʻzimiz toʻlash yoki roʻyxatda yoʻq toʻlov sharti."""
    if any(_said(rule, _FREE_ADVICE.sub("", clause)) for rule in (_FREE, _RESULT, _REFUND, _ALL_LATER) for clause in clauses):
        return True
    sentence = ", ".join(clauses)
    if _FEES_IN.search(sentence) and not _FEES_REFUSED.search(sentence):
        return True
    if _NO_UPFRONT.search(sentence) and not _HALF.search(sentence):
        return True
    return not _HALVES.search(sentence) and any(_said(_LATER, clause) for clause in clauses)


# ---- Faqat Direct: izohlarning oʻz filtri bor (comment_brain).
_ACCOUNT = re.compile(r"@(?!baxtiyorjongaziyev\b)\w{3,}", _I)
_DOING = re.compile(
    r"\bqil(?:am|ib|a ol)|\bber(?:am|ib)|\bbit|ulgur|tayyor|topshir|chiqadi|\bbo.?ladi(?!mi)|сдела|справ|успе|готов|сдад", _I)
_NOT_WORK = re.compile(r"qo.?ng.?iroq|boshla|gaplash|uchrash|\bkut|\boch|позвон|созвон|\bнач|встре|откр", _I)
_TEAM_SAYS = re.compile(
    r"jamoa\w*\s+(?:\w+\s+){0,3}(?:ayt|aniqla|hisobla|ko.?r)|скажет команда|команда\s+(?:\w+\s+)?(?:с|под)скажет", _I)
_CLOCK = re.compile(r"\b(?:до|с|в|к|около|после)\s*$", _I)  # «с 10 до 18 часов»
_WANTS_BY = re.compile(
    rf"{_DURATION.pattern}(?:da\b|ga\b|\s*ichida)|\bза\s+{_AMOUNT}\s|(?:kuni|shanba|oxiri|yil|oy)\w*gacha|"
    r"\b(?:до|к)\s+(?:конц|понедельник|вторник|сред|четверг|пятниц|суббот|воскресен|нов)|рассрочк", _I)
_WANTS = re.compile(r"kerak|\bqil|tayyor|\bbit|ulgur|bo.?lib|bo.?ladimi|нужн|сдела|готов|успе|рассрочк", _I)
_YES = re.compile(r"\W*(?:ha|albatta|bo.?ladi|mumkin|mayli|xo.?p|да|конечно|можно|хорошо)\b", _I)
_DEPENDS = re.compile(r"bog.?liq|shartnoma|hajm|aniqlab|hisoblab|ikkiga|yarmi|завис|договор|объ[её]м|половин|уточн", _I)
_NUMBERS = {word: number for number, words in enumerate(
    ("bir один", "ikki два две", "uch три", "tort четыре", "besh пять", "olti шесть", "yetti семь", "sakkiz восемь",
     "toqqiz девять", "on десять"), 1) for word in words.split()} | {"yigirma": 20, "ottiz": 30}


def invented(text: str, said: str, asked: str = "") -> bool:
    """Faqat Directʼda: begona sahifa, pulni qaytarish haqida har qanday gap, muddat, «3 kunda qilasizmi?» ga «ha».

    said: suhbatdagi gaplar, asked: mijozning hozirgi gapi. Mijoz «ikki oydan keyin ochaman» desa, shuni tilga olish
    vaʼda emas, «3 kunda qilasizmi?» ga «ha» deyish esa vaʼda."""
    if any(name.lower() not in said.lower() for name in _ACCOUNT.findall(text)) or _REFUND.search(text):
        return True
    if _WANTS_BY.search(asked) and _WANTS.search(asked) and _YES.match(text) and not _DEPENDS.search(text):
        return True
    known = {key for key, _ in _durations(said)}
    for clauses in _split(text):
        sentence = ", ".join(clauses)
        work = _DOING.search(sentence) and not _NOT_WORK.search(sentence) and not _TEAM_SAYS.search(sentence)
        if any((key not in known or work) and not refused(clause, found)
               for clause in clauses for key, found in _durations(clause)):
            return True
    return False


def number(word: str) -> int | None:
    """«3», «uch», «oʻn», «три» -> son."""
    word = re.sub(r"\W|[ʻʼ]", "", word.lower())
    return int(word) if word.isdigit() else _NUMBERS.get(word)


def _durations(text: str) -> list[tuple[tuple[str, str], re.Match]]:
    """«1 oy» va «bir oydan» bir xil: ((1, oy), topilgan joyi)."""
    out = []
    for found in _DURATION.finditer(text):
        amount, unit = re.sub(r"[^\w–-]|[ʻʼ]", "", found[1].lower()), found[2].lower()
        if unit.startswith("час") and _CLOCK.search(text[max(0, found.start() - 20):found.start()]):
            continue
        kind = {"k": "kun", "д": "kun", "h": "hafta", "н": "hafta", "s": "soat", "ч": "soat"}.get(unit[0], "oy")
        out.append(((str(_NUMBERS.get(amount, amount)), kind), found))
    return out
