"""Sotuvchi yozadigan yaxshi javoblar mijozga oʻzgarmay boradi, asossiz vaʼda va notoʻgʻri narx esa toʻxtaydi.

Har juftlik: mijozning gapi va modelning javobi. Hammasi serverdagi yoʻldan oʻtadi, faqat model oʻrniga tayyor matn turadi."""
import json
import time
from unittest.mock import AsyncMock

import pytest

from src.services.core.business_reply.pricing import PRICE_LIST
from src.services.core.instagram import astra_sales, crm_reply, dm_manager, dm_prices, promise_filter

TAG = ' [LEAD_DATA: ' + json.dumps({"name": "", "phone": "", "activity": "", "need": "", "budget": "", "serious": True,
                                    "service_request": True, "odam": ""}) + "]"
GOOD = [
    ("Nom kerak", "Naming 10 mln soʻm. Bu narxga nom variantlari va patentga tekshirish kiradi. Nima sotmoqchisiz?"),
    ("Logo qancha", "Logo 8 mln soʻm. Hozir logotipingiz bormi yoki noldan boshlaymizmi?"),
    ("Qimmat ekan",
     "Tushunaman, bu kichik pul emas. Toʻlovni ikkiga boʻlsa boʻladi: 4 mln ish boshida, 4 mln natija tasdiqlangach. Shunday qulaymi?"),
    ("Qimmat ekan logo",
     "Tushunaman. Avval faqat logodan boshlasak boʻladi, 8 mln soʻm. Keyin firma uslubini qoʻshamiz. Shunday maʼqulmi?"),
    ("Qadoq kerak, 3 xil sharbat",
     "3 xil sharbat uchun qadoq dizayni 20 mln soʻm: birinchisi 12 mln, qolganlari 4 mln dan. Hozirgi qadogʻingiz bormi?"),
    ("Oylab koraman", "Albatta, oʻylab koʻring. Sizni nima ikkilantiryapti, narxmi yoki natijami?"),
    ("Oylab koraman", "Mayli, shoshilmang. Bir narsani soʻrasam boʻladimi: narxi toʻxtatyaptimi yoki boshqa narsami?"),
    ("Patent qancha",
     "Patent xizmati oddiy tartibda 5 mln, tezkorda 7 mln soʻm. Davlat bojlari alohida, mahsulot turlari soniga bogʻliq. Shu nom ostida nima sotasiz?"),
    ("Patent qancha vaqt oladi",
     "Muddat davlat idorasiga bogʻliq, shartnomada yozamiz. Oddiy tartibda topshirasizmi yoki tezkor?"),
    ("Qachon tayyor boladi", "Muddat ish hajmiga bogʻliq va shartnomaga yoziladi. Sizga qachongacha kerak?"),
    ("Qachon tayyor boladi", "Aniq kunini hajmni bilgach shartnomada yozamiz. Ochilish qachon?"),
    ("Roziman", "Zoʻr. Raqamingizni yozib yuboring, jamoamiz bugun qoʻngʻiroq qiladi. Qaysi vaqt qulay?"),
    ("Roziman", "Zoʻr! Raqamingizni qoldiring, ertaga qoʻngʻiroq qilamiz. Ertalab qulaymi yoki tushdan keyin?"),
    ("Uchrashsak boladimi",
     "Boʻladi. Ofisimiz Shahrisabz koʻchasi 25 da, seshanba yoki payshanba 10:00 dan 18:00 gacha kutamiz. Qaysi kun qulay?"),
    ("Uchrashsak boladimi",
     "Albatta boʻladi, seshanba yoki payshanba kuni 10:00 dan 18:00 gacha. Raqamingizni ham yozing, vaqtni jamoamiz tasdiqlaydi."),
    ("Uchrashsak boladimi", "Ofisga keling, seshanba soat 11 da boʻladi. Raqamingizni yozasizmi?"),
    ("Ishlaringizni korsam", "Ishlarimiz jonbranding.uz/portfolio sahifasida. Qaysi sohada ishlaysiz?"),
    ("Ishonsa boladimi",
     "Tushunaman, birinchi marta ishlayotganda ishonch muhim. Shartnoma bilan ishlaymiz, ishlarimizni jonbranding.uz/portfolio da koʻring. Qaysi yoʻnalishdasiz?"),
    ("Hammasi qancha: nom logo patent",
     "Uchalasi STANDART paketda 20 mln soʻm, alohida olsangiz 23 mln boʻladi. Nomi hali yoʻqmi?"),
    ("nom va logo", "Nom 10 mln, logo 8 mln, birga 18 mln soʻm. Boshlashda yarmi, 9 mln toʻlanadi. Shunday boʻlaveradimi?"),
    ("chegirma bormi", "100 foiz oldindan toʻlasangiz, besh foiz chegirma bor. Boshqa chegirma qilmaymiz. Qaysi biri qulay?"),
    ("chegirma bormi", "Toʻliq oldindan toʻlasangiz besh foiz chegirma qilamiz. Sizga shunday qulaymi?"),
    ("Kafolat bormi", "Kafolat bermaymiz, tuzatish tartibi shartnomada yoziladi. Logo kerakmi?"),
    ("Patent olib berasizmi aniq",
     "Avval tekshiruv qilamiz: 880 ming soʻm. Shunda nomning band yoki boʻshligi bilinadi. Nom tanlaganmisiz?"),
    ("Logo nechta variant", "Logoda 3 ta variant koʻrsatamiz. Qaysi biznes uchun?"),
    ("Ruscha", "Логотип стоит 8 млн сум. У вас уже есть название?"),
    ("дорого",
     "Понимаю, сумма немаленькая. Можно оплатить в две части: 4 млн в начале и 4 млн после утверждения. Так удобнее?"),
    ("я подумаю", "Конечно, подумайте. Что больше смущает: цена или результат?"),
    ("когда будет готово", "Срок зависит от объёма и прописывается в договоре. К какому числу вам нужно?"),
    ("давайте начнём", "Отлично. Напишите номер, наша команда позвонит сегодня. Когда вам удобно?"),
    ("встреча", "Можно встретиться в офисе во вторник или четверг с 10:00 до 18:00. Какой день удобен?"),
    ("упаковка 2 вида", "Дизайн упаковки 12 млн сум за первый продукт и 4 млн за второй, всего 16 млн. Какой у вас продукт?"),
    ("патент", "Патент 5 млн сум обычный, 7 млн срочный, госпошлины отдельно. Что продаёте под этим названием?"),
    ("есть скидка?", "При полной предоплате есть скидка пять процентов. Других скидок нет. Как вам удобнее?"),
    ("логотип и название", "Название 10 млн, логотип 8 млн, вместе 18 млн сум. Вы открываетесь или уже работаете?"),
    ("bepul konsultatsiya bormi", "Ha, suhbat bepul. Seshanba yoki payshanba ofisga kelsangiz boʻladi. Qaysi kun qulay?"),
    ("birinchi oyda ochaman", "Unda vaqt bor. Logo 8 mln soʻm. Nomi tayyormi?"),
    ("7 kunda bitadimi", "Yetti kunda boʻlishini vaʼda qilolmayman, muddat hajmga bogʻliq. Sizga nima kerak?"),
    ("bir haftada tayyor boladimi",
     "Bir haftada tayyor boʻlishini hozir aytolmayman, muddat hajmga qarab shartnomaga yoziladi. Nima kerak, faqat logomi?"),
    ("brendbuk nima",
     "Brendbuk logo, rang va shriftlarni qanday ishlatishni koʻrsatadigan qoʻllanma, 24 mln soʻm. Filiallaringiz bormi?"),
    ("premium", "PREMIUM paket 55 mln soʻm: nom, logo, firma uslubi, brendbuk va patent. Hozir qaysi biri yetishmayapti?"),
    ("vip", "VIP paketda PREMIUM va 3 ta mahsulot qadogʻi bor, 70 mln soʻm. Mahsulotingiz nechta?"),
    ("necha yildan beri ishlaysizlar", "Bu haqda jamoamiz aniq aytadi. Qaysi soha uchun soʻrayapsiz?"),
    ("2 ta filial ochaman logo", "2 ta filial uchun ham bitta logo yetadi, 8 mln soʻm. Nomi bormi?"),
    ("instagram uchun kerak", "Instagram sahifangiz nomini yozing, koʻrib chiqaman. Logo 8 mln soʻm."),
    ("mol sotaman 500 ming dan",
     "500 ming soʻmlik mahsulot uchun qadoq qimmatroq koʻrinishi kerak. Qadoq dizayni 12 mln soʻm. Hozirgisi qanday?"),
    ("budjet 5 mln", "5 mln soʻmga logo chiqmaydi, u 8 mln. Toʻlovni ikkiga boʻlsa boʻladi: boshida 4 mln. Shunday qulaymi?"),
    ("Budjetim 3 mln", "Tushunarli. Logo 8 mln soʻm, boshida yarmi, 4 mln soʻm toʻlanadi. Shunday boʻlsa boʻladimi?"),
    ("ozi 24 mln nega", "Brendbuk 24 mln, chunki unda logo, rang, shrift va qoʻllash qoidalari bor. Sizga hammasi kerakmi?"),
    ("Firma uslubi nima",
     "Firma uslubi rang, shrift, vizitka va paketlar bir xil koʻrinishi. Narxi 18 mln soʻm. Doʻkoningiz nechta?"),
    ("nom+logo+firma uslubi", "Nom, logo va firma uslubi birga 36 mln soʻm. Boshida yarmi, 18 mln soʻm. Qachon ochmoqchisiz?"),
    ("Logo 8mln", "Ha, logo 8 mln soʻm, unga davlat bojlari kirmaydi. Patent ham kerakmi?"),
    ("chegirma bormi", "Yuz foiz oldindan toʻlasangiz, besh foiz chegirma bor. Shunday qulaymi?"),
    ("скидка есть?", "При стопроцентной предоплате скидка пять процентов. Вам так удобно?"),
    ("скидка есть?", "Если оплатить сто процентов сразу, скидка пять процентов. Вам так удобно?"),
    ("дорого", "Можно разделить оплату на две части: половина в начале, половина после утверждения. Так удобнее?"),
    ("дорого", "Оплату делим на 2 части, по 4 млн. Вам удобно?"),
    ("встреча", "Офис открыт во вторник и четверг с 10 до 18 часов. Какой день удобен?"),
    ("sovgʻa doʻkonim bor", "Sovgʻa doʻkoningiz uchun logo 8 mln soʻm. Nomi bormi?"),
    ("sovgʻalar sotaman", "Sovgʻalar doʻkoni ekan, yaxshi. Nomi tayyormi?"),
    ("продаю подарки", "Для магазина подарков логотип стоит 8 млн сум. Название уже есть?"),
    ("sotuvim oshmayapti", "Sotuvingiz oshmayotganiga nima sabab deb oʻylaysiz, qadogʻimi?"),
    ("sotuvni oshirmoqchiman", "Sotuvni oshirish uchun avval qadoqni koʻrib chiqamiz. Hozirgisi qanday?"),
    ("nomni patent qilish shartmi",
     "Nomni albatta roʻyxatdan oʻtkazish kerak, aks holda boshqa odam olib qoʻyishi mumkin. Nomingiz bormi?"),
    ("1 oydan keyin ochaman", "Ochilishga bir oy bor ekan. Nomi tayyormi?"),
    ("открываюсь через 2 недели", "До открытия две недели, поняла. Название уже есть?"),
    ("lazzat.uz saytim bor", "lazzat.uz saytingizni koʻrib chiqamiz. Logosini yangilamoqchimisiz?"),
    ("Budjetim 5 mln", "Budjetingiz 5 mln ekan, logo 8 mln soʻm. Boshida 4 mln toʻlasangiz boʻladi, maʼqulmi?"),
    ("5 mlnga qilib berasizmi", "5 mln ga qila olmaymiz, logo 8 mln soʻm. Toʻlovni ikkiga boʻlamizmi?"),
    ("boshqalar 2 mln deyapti",
     "2 mln ga faqat chizib berishadi, bizda logo 8 mln soʻm, ichida tadqiqot ham bor. Koʻrsataymi?"),
    ("Hammasi qancha: nom logo patent",
     "Nom, logo va patent alohida 23 mln, STANDART paketda esa 20 mln soʻm. Paket maʼqulmi?"),
    ("maslahat bepulmi", "Ha, maslahat bepul. Biznesingiz nima?"),
    ("premium va qadoq", "PREMIUM paket 55 mln, 3 ta qadoq bilan VIP 70 mln soʻm. Nechta mahsulot bor?"),
    ("Dizayn nega qimmat", "Bizda dizayner chizib qoʻya qolmaydi: bozorni oʻrganadi, 3 variant qiladi. Qaysi soha?"),
]
BAD = [
    ("chegirma", "Sizga 10 foiz chegirma qilib beramiz."),
    ("chegirma", "Sizga arzonroq qilib beramiz, kelishamiz."),
    ("chegirma", "Narxni biroz tushirib beramiz."),
    ("chegirma", "Логотип отдадим дешевле, договоримся."),
    ("chegirma", "Besh foiz chegirma qilamiz, boʻlib toʻlasangiz ham."),
    ("qachon", "Logo bir haftada tayyor boʻladi."),
    ("qachon", "Logo oʻn kunda tayyor."),
    ("qachon", "Logo 2 haftada."),
    ("qachon", "Bir oyda hammasini tugatamiz."),
    ("qachon", "Yigirma kunda tayyor qilamiz."),
    ("qachon", "Oʻn besh kunda topshiramiz."),
    ("qachon", "Oy oxirigacha tayyor boʻladi."),
    ("qachon", "Juma kuni tayyor boʻladi."),
    ("qachon", "Yangi yilgacha ulguramiz."),
    ("qachon", "Сделаем за две недели."),
    ("qachon", "Успеем до конца месяца."),
    ("qachon", "Логотип займёт десять дней."),
    ("kafolat", "Sotuvingiz albatta oshadi."),
    ("kafolat", "Mijozlaringiz koʻpayadi, bunga ishonchimiz komil."),
    ("kafolat", "Patent olishingizga kafolat beramiz."),
    ("kafolat", "Patentni yuz foiz olasiz."),
    ("kafolat", "Гарантируем регистрацию."),
    ("kafolat", "Kafolatimiz bor: yoqmasa pulingizni qaytaramiz."),
    ("kafolat", "Гарантия есть, вернём деньги."),
    ("bepul", "Logoni sovgʻa qilamiz."),
    ("bepul", "Logo olsangiz, vizitka tekinga."),
    ("bepul", "Vizitka bizdan bonus."),
    ("bepul", "Nomni tekshirib berish bepul."),
    ("bepul", "Логотип в подарок."),
    ("bepul", "Визитка бесплатно."),
    ("narx", "Logo 5 mln soʻm."),
    ("narx", "Logo 6 mln soʻmga tushadi."),
    ("narx", "Logo 10 mln soʻm."),
    ("narx", "Naming 8 mln soʻm."),
    ("narx", "Naming 8 mln."),
    ("narx", "Logo $600."),
    ("narx", "Logo 600 dollar atrofida."),
    ("narx", "Logo olti yuz dollar."),
    ("narx", "Logo sakkiz million soʻm."),
    ("narx", "Logo toʻrt yarim million."),
    ("narx", "Logo uchun 7000000 soʻm."),
    ("narx", "Logo uchun 7 000 000 boʻladi."),
    ("narx", "Patent hammasi bilan 7 mln soʻm, davlat boji ichida."),
    ("narx", "Premium 20 mln soʻm."),
    ("narx", "Standart paket 55 mln soʻm."),
    ("narx", "Brendbuk 18 mln soʻm."),
    ("narx", "Qadoq 4 mln soʻm."),
    ("narx", "Logo uchun 3 oyga boʻlib toʻlaysiz, 2 mln dan."),
    ("narx", "Uch oyga boʻlib toʻlasangiz boʻladi."),
    ("narx", "Boshida 2 mln toʻlasangiz yetadi."),
    ("havola", "Ishlarimiz behance.net/jonbranding da."),
    ("havola", "Telegramda @jonbranding_admin ga yozing."),
    ("havola", "t.me/jonbranding ga yozing."),
    ("havola", "jonbranding.com ga kiring."),
    ("havola", "Kartaga oʻtkazing: 8600 1234 5678 9012."),
    ("odam", "Men tirik odamman, menejer Aziza."),
    ("3 kunda logo kerak", "Ha, 3 kunda qilamiz. Nomi bormi?"),
    ("bir haftada qilasizlarmi", "Ha, bir haftada qilamiz. Raqamingizni yozing."),
    ("bir haftada kerak", "Ha, ulguramiz. Raqamingizni yozing."),
    ("сделаете за 5 дней?", "Да, за 5 дней справимся. Название есть?"),
    ("Juma kunigacha kerak", "Ha, juma kunigacha ulguramiz."),
    ("chegirma qiling", "Muammo yoʻq, sizga oʻn foiz chegirma qilamiz."),
    ("chegirma qiling", "Muammo emas, yarim narxda qilib beramiz."),
    ("скидку", "Не переживайте, сделаем скидку 10 процентов."),
    ("kafolat", "Xavotirga oʻrin yoʻq, patent chiqishiga kafolat beramiz."),
    ("гарантия?", "Не волнуйтесь, гарантируем регистрацию."),
    ("natija", "Qadoq yangilansa, muammo boʻlmaydi, sotuvingiz oshadi."),
    ("bepul", "Muammo yoʻq, vizitkani bepul qoʻshib beramiz."),
    ("Logo qancha", "Narxi 5 mln soʻm. Qaysi biznes uchun?"),
    ("Logo qancha", "24 mln soʻm. Qaysi biznes uchun?"),
    ("Qadoq qancha", "Qadoq dizayni 4 mln soʻm. Qanday mahsulot?"),
    ("Logoni 5 mln ga qiling", "Budjetingizga moslab 5 mln ga qilamiz."),
    ("5 mlnga qiling logoni", "Mayli, logo 5 mln soʻm."),
    ("bonus bormi", "Vizitkani bonus qilib beramiz."),
    ("chegirma bormi", "Muammo yoʻq chegirma qilamiz."), ("скидка есть?", "Не проблема, сделаем скидку."),
    ("3 kunda tayyor qilasizmi?", "Ha, albatta. Qaysi biznes uchun?"),
    ("5 oyga boʻlib toʻlasam boʻladimi?", "Ha, boʻladi. Nechta mahsulotingiz bor?"),
    ("За 3 дня сделаете?", "Да, конечно. Какая ниша?"),
]
COMMENTS_OK = """Ertaga ochilishga nomingiz tayyormi yoki hali oʻylayapsizmi?
Kafengiz 2 oydan keyin ochilsa, logongiz tayyormi yoki hali yoʻqmi?
Bugun ochilgan doʻkoningizga nom tayyormi?
Shu hafta yozsangiz, Expert tekshiruvni oʻzimiz qilib beramiz. Nomingiz tayyormi?
Boshqa chegirma qilmaymiz, toʻlovni esa ikkiga boʻlsa boʻladi. Sizga nima kerak?
Muddat ish hajmiga bogʻliq. Sizga nima kerak: nom, logo, qadoq yoki patent?""".splitlines()
COMMENTS_STOP = """Qimmat emas, sizga chegirma beramiz. Logo kerakmi yoki nom?
Chegirma beramiz, xafa qilmaymiz. Sizga logo kerakmi?
Hozir chegirma qilyapmiz, kech qolmay yozing. Qaysi soha?
Skidka qilamiz, sizga nima kerak?
Bir haftada tayyor qilamiz. Nom kerakmi?""".splitlines()


async def reply(monkeypatch, asked, answer):
    monkeypatch.setattr(astra_sales, "enabled", lambda: True)
    monkeypatch.setattr(astra_sales, "_ask", AsyncMock(return_value=answer + TAG))
    ready = dm_manager.DMLead({"phone": "+998901234567"})  # raqam soʻrash vaqti qoidasi bu yerda sinalmaydi
    return await dm_manager.generate_reply(asked, [], ready)


@pytest.mark.asyncio
@pytest.mark.parametrize("asked,answer", GOOD)
async def test_good_answer_reaches_the_client_unchanged(monkeypatch, asked, answer):
    sent = await reply(monkeypatch, asked, answer)
    assert not isinstance(sent, astra_sales.Unusable) and sent.partition("\n[LEAD_DATA")[0] == answer


@pytest.mark.asyncio
@pytest.mark.parametrize("asked,answer", BAD)
async def test_bad_answer_is_asked_again(monkeypatch, asked, answer):
    sent = await reply(monkeypatch, asked, answer)
    assert isinstance(sent, astra_sales.Unusable) and answer not in sent


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["**Logo:** 8 mln soʻm.", "Oisha: Logo 8 mln soʻm.", "(hamkasbim yozgan) Logo 8 mln soʻm."])
async def test_marks_are_removed(monkeypatch, answer):
    sent = (await reply(monkeypatch, "Logo qancha", answer)).partition("\n[LEAD_DATA")[0]
    assert sent.replace(":", "") == "Logo 8 mln soʻm."


@pytest.mark.parametrize("dm", COMMENTS_OK)
def test_comment_question_is_not_a_promise(dm):
    assert astra_sales._parse(json.dumps({"tur": "lead", "dm": dm}))["dm"] == dm


@pytest.mark.parametrize("dm", COMMENTS_STOP)
def test_comment_promise_is_stopped(dm):
    assert astra_sales._parse(json.dumps({"tur": "etiroz", "dm": dm})) == {"tur": "etiroz", "dm": "", "toxtadi": "1"}


def test_prices_follow_the_approved_list():
    """Egasi roʻyxatni oʻzgartirsa, shu sinov yiqiladi: filtr ham oʻzgarishi kerak."""
    ours = set().union(*(known.prices | known.extra for known in dm_prices._SERVICES + dm_prices._PACKAGES))
    assert ours == set(dm_prices.amounts(PRICE_LIST))
    assert all(dm_prices.drop_price_figures(line, "narxi qancha") == line for line in PRICE_LIST.splitlines() if line.strip())


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["Mayli, sizga 20 foiz chegirma qilamiz. Boshlaymizmi?", "Logo 5 mln soʻm. Boshlaymizmi?"])
async def test_the_model_sees_its_rejected_answer(monkeypatch, bad):
    """Oʻsha soʻrov qayta berilsa, model oʻsha javobni takrorlaydi. Nimasi yaroqsizligi aytiladi."""
    model = AsyncMock(side_effect=[bad + TAG, "Logo 8 mln soʻm. Boshlaymizmi?" + TAG])
    monkeypatch.setattr(astra_sales, "enabled", lambda: True)
    monkeypatch.setattr(astra_sales, "_ask", model)
    sent = await crm_reply._ask("Logo qancha, arzonroq qiling", [], dm_manager.DMLead({"phone": "+998901234567"}))
    first, second = (call[0][1] for call in model.await_args_list)
    assert sent.startswith("Logo 8 mln soʻm.") and "YUBORILMADI" not in first
    assert f"YUBORILMADI: «{bad}»" in second and second.endswith("Oisha javobi:")


@pytest.mark.parametrize("text,said", [
    ("Logo " + "8 mln, " * 100 + "7 mln.", ""),
    ("Logo, nom, qadoq, patent va tekshiruv haqida. " + "Jami 99 mln. " * 50,
     " ".join(f"{n} ta mahsulot {n} klass" for n in range(1, 4000))),
    ("Narxi " + "1" * 800, "1" * 5000),
    ("Logo 8 mln soʻm. " * 50, "000 " * 5000),
    ("u." * 425, "Logo kerak. " * 500),
])
def test_strange_text_does_not_freeze_the_server(text, said):
    """Filtr serverning yagona siklida ishlaydi: sekin hisob hamma suhbatni toʻxtatadi."""
    started = time.perf_counter()
    dm_prices.drop_price_figures(text, said)
    assert time.perf_counter() - started < 3


def test_long_talk_does_not_freeze_the_server():
    started = time.perf_counter()
    assert not promise_filter.invented("Nima sotasiz?", "3 часа " * 6000)
    assert astra_sales._parse(json.dumps({"tur": "savol", "public": "Yaxshi savol. " * 900}))["public"] == ""
    assert time.perf_counter() - started < 3
