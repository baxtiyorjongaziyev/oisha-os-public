"""Directʼda mijozga ketadigan matn: narx, vaʼda, raqam va til qoidalari. Hech qaysi sinov tarmoqqa chiqmaydi."""
from datetime import datetime
from unittest.mock import AsyncMock

import pytest

from src.services.core.instagram import astra_sales, dm_manager, dm_policy
from src.services.core.instagram.dm_prices import PATENT_PRICE_REPLY_RU, PRICE_REPLY, drop_price_figures, is_russian, off_list
from src.services.core.instagram.promise_filter import invented, unsafe

FIELDS = '"name": "", "phone": "", "activity": "", "need": "", "budget": ""'
FULL_TAG = '[LEAD_DATA: {' + FIELDS + ', "serious": true, "service_request": true}]'


@pytest.mark.parametrize("text", """Toʻliq oldindan toʻlasangiz besh foiz chegirma bor, boshqa chegirma qilmaymiz.
Boshqa chegirma bera olmaymiz
Chegirma qilib bera olmayman
Chegirma qilib berolmaymiz
Chegirma bermaymiz.
Afsuski, chegirma bera olmaymiz, lekin toʻlovni ikkiga boʻlsa boʻladi.
Toʻliq oldindan toʻlasangiz, besh foiz chegirma beramiz
Kafolat bera olmayman
Kafolat berilmaydi, natija bozorga bogʻliq.
Chegirma yoʻq, lekin toʻlovni ikkiga boʻlamiz
Не можем дать скидку
Мы не гарантируем рост продаж
Тогда скидка пять процентов при полной предоплате
При полной предоплате дадим скидку пять процентов.
К сожалению, сделать скидку не можем.
Logo 8 000 000 soʻm.
Muddat ish hajmiga bogʻliq, shartnomaga yoziladi.
Sizga necha kunda kerak?
Necha kunda tayyor boʻlishi kerak?
Ertaga soat 11 da qoʻngʻiroq qilamiz.
Uch xil choy uchun qadoq 20 mln soʻm boʻladi.
Tayyor ishlarimiz jonbranding.uz/portfolio sahifasida.
Yarmi ish boshida, yarmi natija tasdiqlangach.
Срок зависит от объёма, его пишем в договоре.
Готовые работы на jonbranding.uz/portfolio.
2018-yildan beri 600 dan ortiq mijoz bilan ishladik.
Menejerimiz bir soat ichida qoʻngʻiroq qiladi.""".splitlines())
def test_honest_answers_are_not_stopped(text):
    assert not unsafe(text)


@pytest.mark.parametrize("text", """Sizga chegirma qilib beramiz
Chegirma qilamiz
Yaxshi chegirma beraman
chegirmani beramiz
skidka qilamiz
yarim narxda qilib beramiz
Oʻttiz foiz chegirma beramiz
Besh foiz chegirma beramiz va yana oʻn foiz qoʻshamiz
5% chegirma
Kafolat beramiz
Natijani kafolatlaymiz
Сделаем вам скидку
сделаем хорошую скидку
Скидку сделаем
скидка 30 процентов
Можем сделать скидку
Дадим гарантию
Гарантируем рост
Logo 10 kun ichida tayyor boʻladi
Bir haftada tayyor boʻladi
3 kunda qilib beramiz
за 10 дней сделаем
Сделаем за неделю
Сделаем в течение 5 дней
Логотип готов за 5-7 дней
https://x.uz
90 123 45 67 ga yozing""".splitlines())
def test_promises_nobody_approved_are_stopped(text):
    assert unsafe(text)


@pytest.mark.parametrize("text,said", [
    ("Ikki oydan keyin ochar ekansiz, nomni hozirdan tanlab qoʻygan maʼqul.", "Ikki oydan keyin ochaman"),
    ("Xoʻp, 1 soatdan keyin qoʻngʻiroq qilamiz.", "1 soatdan keyin tel qiling"), ("Bepul maslahat beramiz.", ""),
    ("2 oydan keyin boshlasak ham boʻladi.", "2 oydan keyin boshlasak boʻladimi"), ("Kafengiz qachon ochiladi?", ""),
    ("Bepul qilib bera olmaymiz.", "bepul boʻlmaydimi"), ("Ishlarimiz jonbranding.uz/portfolio sahifasida.", ""),
    ("Roʻyxatdan oʻtadimi yoki yoʻqmi, tekshiruvdan keyin bilinadi.", ""), ("Срок зависит от объёма.", ""),
])
def test_words_of_the_client_may_be_repeated(text, said):
    assert not unsafe(text) and not invented(text, said)


@pytest.mark.parametrize("text,said", [
    ("7-10 kunda.", ""), ("Odatda 10 kun ketadi.", ""), ("Срок 10 дней.", ""), ("Patent 7 oyda chiqadi.", ""),
    ("Ha, 3 kunda boʻladi.", "3 kunda boʻladimi?"), ("Menejer bir soat ichida qoʻngʻiroq qiladi.", ""),
    ("Logoni bepul qilib beramiz.", ""), ("Ha, bepul.", "bepulmi?"), ("Бесплатно сделаем логотип.", ""),
    ("Band chiqsa, pulingizni qaytaramiz.", ""), ("Pul qaytarilmaydi.", ""), ("Вернём деньги.", ""),
    ("Sotuvingiz albatta oshadi.", ""), ("Patent aniq chiqadi.", ""), ("Точно получите патент.", ""),
    ("Yozing: t.me/jonbranding", ""), ("@jon_manager ga yozing", ""), ("Sayt: jonbrand.com", ""),
])
def test_invented_facts_do_not_reach_the_client(text, said):
    assert unsafe(text) or invented(text, said)


@pytest.mark.parametrize("sentence,said", [
    ("Nom 10 mln, logo 8 mln, birga 18 mln soʻm boʻladi.", ""), ("Nom va logo 18 mln soʻm boʻladi.", ""),
    ("Ikkalasi birga 18 mln soʻm.", "nom va logo kerak"), ("Birga 30 mln soʻm boʻladi.", "nom, logo va qadoq kerak"),
    ("Logo 8 mln, 4 mln ish boshida, 4 mln natija tasdiqlangach.", ""), ("Название и логотип вместе 18 млн.", ""),
    ("9 mln ish boshida, 9 mln natija tasdiqlangach.", "nom va logo"), ("Логотип: 4 млн в начале и 4 млн после.", ""),
    ("Uch xil choy uchun qadoq 20 mln soʻm boʻladi.", ""), ("Для трёх видов упаковка 20 млн сум.", "3 вида чая"),
    ("Birinchi mahsulot qadogʻi 12 mln, har keyingisi 4 mln soʻm.", ""), ("Patent tekshiruvi 880 ming soʻm.", ""),
    ("STANDART paketda nom, logo va patent birga 20 mln soʻm.", ""), ("Nom va logo birga 18 mln, qadoq alohida 12 mln.", ""),
    ("Yarmi boshida: 15 mln soʻm.", "nom, logo va qadoq"), ("Qadoq bilan birga 30 mln.", "nom, logo va qadoq kerak"),
    ("STANDART paket 20 mln soʻm: nom, logo va patent.", ""), ("Логотип стоит 8 миллионов сумов.", ""),
    ("Patent oddiy tartibda 5 mln, tezkor 7 mln soʻm.", ""), ("Logo 8 000 000 soʻm.", ""),
])
def test_prices_that_follow_from_the_list_stay(sentence, said):
    assert not off_list(sentence, f"{said} {sentence}")


@pytest.mark.parametrize("sentence,said", [
    ("Logo 6 mln soʻm.", ""), ("Logo 10 mln soʻm.", ""), ("Logo 4 mln soʻm.", ""), ("Logo 5-8 mln soʻm.", ""),
    ("Nom 5 mln, logo 8 mln, jami 13 mln.", ""), ("Nom va logo birga 15 mln soʻm.", ""), ("Logo 500 $.", ""),
    ("Logo 18 mln, nom 10 mln soʻm.", ""), ("Qadoq 24 mln soʻm.", "qadoq kerak, 3 xil choy"), ("Logo $300.", ""),
    ("Logo uch million soʻmga.", ""), ("Логотип сделаем за 3 миллиона сум.", ""), ("500 тысяч сум.", "логотип"),
    ("Nom, logo va qadoq birga 22 mln soʻm.", ""), ("Nom, logo va qadoq birga 12 mln soʻm.", ""),
    ("Nom 10 mln, logo 8 mln, birga 16 mln soʻm.", ""), ("Birga 13 mln soʻm.", "nom, logo va qadoq kerak"),
    ("300 долларов", "логотип"),
])
def test_prices_out_of_the_list_are_removed(sentence, said):
    assert off_list(sentence, f"{said} {sentence}")


def test_removed_price_is_replaced_in_the_language_of_the_answer():
    assert drop_price_figures("Logo 6 mln soʻm. Sohangiz qanday?", "logo") == f"{PRICE_REPLY} Sohangiz qanday?"
    russian = drop_price_figures("Патент 3 млн. Что вы продаёте?", "патент сколько")
    assert russian == f"{PATENT_PRICE_REPLY_RU} Что вы продаёте?"
    assert is_russian("Сколько стоит?") and not is_russian("Логотип қанча туради?") and not is_russian("Logo qancha?")


@pytest.mark.parametrize("text,phone", [
    ("90 123 45 67", "+998901234567"), ("+998 (91) 765-43-21", "+998917654321"), ("+7 916 123 45 67", "+79161234567"),
    ("8 916 123 45 67", ""), ("8 mln soʻm", ""),
])
def test_number_of_another_country_is_not_read_as_uzbek(text, phone):
    assert dm_manager.extract_phone(text) == phone


PRICED = [{"role": "user", "content": "Logo"}, {"role": "assistant", "content": "Logo 8 mln soʻm."}]


@pytest.mark.parametrize("text,history,asked", [
    ("Boʻldi, boshlaymiz", [], True), ("Shartnoma qilsak boʻladimi?", [], True), ("Zakaz qilmoqchi edim", [], True),
    ("Хочу заказать логотип", [], True), ("Qayerga toʻlayman?", [], True), ("Logo qancha?", [], False),
    ("Yangi ish boshladim", [], False), ("Biz mebel qilamiz", [], False), ("Mayli", PRICED, True),
    ("Хорошо, согласен", PRICED, True), ("Kafe uchun", PRICED, False),
])
def test_number_may_be_asked_early_only_from_a_ready_client(text, history, asked):
    assert dm_manager.phone_ask_allowed(history, text, dm_manager.DMLead()) is asked


def test_phone_shop_owner_is_not_silenced_by_the_word_phone():
    """«Telefon doʻkoningiz nomi bormi?» raqam soʻrash emas, bu gap olib tashlanmasin."""
    talk = [{"role": "user", "content": "Telefon doʻkonim bor"}, {"role": "assistant", "content": "Nomi bormi?"}]
    assert dm_manager.phone_ask_allowed(talk, "hali yoʻq", dm_manager.DMLead())


@pytest.mark.asyncio
async def test_model_is_not_told_to_ask_about_money(monkeypatch):
    """Egasi: pul haqida mijozning oʻzi gapirsa gapiriladi."""
    direct = AsyncMock(return_value="Kafengiz nomi bormi? " + FULL_TAG)
    monkeypatch.setattr(astra_sales, "enabled", lambda: True)
    monkeypatch.setattr(astra_sales, "direct", direct)
    await dm_manager.generate_reply("Kafe uchun logo", [], dm_manager.DMLead())
    missing = direct.await_args[0][0].split("Yetishmayapti: ")[1].splitlines()[0]
    assert missing == "name, phone, activity, need"


@pytest.mark.asyncio
async def test_model_knows_which_day_tomorrow_is(monkeypatch):
    direct = AsyncMock(return_value="Payshanba soat nechada qulay? " + FULL_TAG)
    monkeypatch.setattr(astra_sales, "enabled", lambda: True)
    monkeypatch.setattr(astra_sales, "direct", direct)
    monkeypatch.setattr(dm_manager, "get_local_now", lambda: datetime(2026, 12, 23, 14, 5))
    await dm_manager.generate_reply("Ertaga ofisga borsam boʻladimi?", [], dm_manager.DMLead())
    assert "Hozir: Chorshanba, 23.12.2026 14:05 (Toshkent)" in direct.await_args[0][0]


@pytest.mark.asyncio
@pytest.mark.parametrize("answer,fits", [
    ("logo " * 120 + FULL_TAG, True), ("лого " * 120 + FULL_TAG, False), ("Chegirma qilamiz. " + FULL_TAG, False),
    ("Odatda 10 kun ketadi. " + FULL_TAG, False),
    ("Teg yoʻq", False),
])
async def test_unusable_text_is_told_apart_from_a_silent_model(monkeypatch, answer, fits):
    """Instagram 1000 baytgacha oladi: kirillcha 600 harf unga sigʻmaydi."""
    monkeypatch.setattr(astra_sales, "_ask", AsyncMock(return_value=answer))
    made = await astra_sales.direct("savol", [], "logo")
    assert bool(made) is fits and isinstance(made, astra_sales.Unusable) is not fits
    monkeypatch.setattr(astra_sales, "_ask", AsyncMock(return_value=""))
    silent = await astra_sales.direct("savol", [], "logo")
    assert silent == "" and not isinstance(silent, astra_sales.Unusable)


@pytest.mark.asyncio
async def test_newest_number_wins_and_russian_is_answered_in_russian_only_in_direct(monkeypatch):
    ask = AsyncMock(return_value="Rahmat! " + FULL_TAG)
    monkeypatch.setattr(astra_sales, "_ask", ask)
    said = [{"role": "user", "content": text} for text in ("90 123 45 67", "91 765 43 21")]
    assert "+998917654321" in await astra_sales.direct("savol", said, "Rahmat")
    assert "in Russian" in ask.await_args[0][0]
    ask.return_value = '{"tur": "savol"}'
    await astra_sales.decision("Izoh.", {})
    assert "in Russian" not in ask.await_args[0][0]


@pytest.mark.parametrize("value,mode", [
    ("1", "on"), ("TRUE", "on"), ("test", "test"), ("0", ""), ("", ""), ("oʻchiq", ""), ("2", ""), ("disabled", ""),
])
def test_unknown_switch_value_keeps_the_route_off(monkeypatch, value, mode):
    monkeypatch.setenv("INSTAGRAM_CRM_REPLY", value)
    assert dm_policy.crm_reply_mode() == mode
