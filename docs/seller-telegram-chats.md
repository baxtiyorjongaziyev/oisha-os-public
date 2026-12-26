# Oʻz Telegramingizni CRMʼga ulash (sotuvchi uchun)

Mijoz bilan Telegramdagi yozishmangiz bitim kartasida chiqadi. Oisha maslahat beradi, lekin sizning
nomingizdan hech narsa yozmaydi.

**Bilib qoʻying:** ulangan mijoz suhbatini rahbar ham koʻradi. Bitim boshqa sotuvchiga oʻtsa, uning suhbatini oʻsha sotuvchi ham koʻradi.

## Ulash

1. Telegramda **Sozlamalar** ichidan **Chat Automation** boʻlimini oching (baʼzi versiyalarda u Telegram Business ichida).
2. Rahbar bergan bot nomini yozing. Premium kerak emas. Boshqa bot ulangan boʻlsa, uning oʻrniga shu bot turadi.
3. Suhbatlardan **faqat tanlanganlar** variantini oling va mijozlarni qoʻshing. Oila, doʻst va shaxsiy suhbatlarni qoʻshmang.
4. Botga xabarlarga javob berish va boshqa ruxsatlarni **bermang**: ular kerak emas.

## Kartada

- Mijoz bitimga aniq bogʻlangan boʻlsa, yangi xabarlari oʻzi chiqadi. Ulashdan oldingi xabarlar chiqmaydi.
- Chiqmasa, bitim kartasida **Telegramimdagi suhbatni ulash** tugmasini bosib, mijozni tanlang.
- **Oishadan maslahat** tugmasi tahlil, keyingi qadam va tayyor javobni beradi. Javobni oʻqing, toʻgʻrilang va oʻz Telegramingizdan yuboring.
- Adashib ulagan boʻlsangiz, **Bu mijoz emas** tugmasini bosing: saqlangan xabarlari oʻchadi.

## Uzish

Oʻsha **Chat Automation** boʻlimida botni olib tashlang. Shu zahoti yangi xabar kelmay qoʻyadi.

## Shaxsiy suhbat adashib qoʻshilsa

Bitimga ulanmagan suhbatning matni saqlanmaydi. Faqat ismi va vaqti bir kun vaqtincha turadi va uni faqat
siz koʻrasiz. Jamoadoshlar, guruhlar va botlar umuman olinmaydi.

---

# Rahbar uchun

- Yoqish: `OISHA_SELLER_CHATS=1`. Standart holatda oʻchiq: egasidan boshqa har qanday ulanish rad etiladi.
- Faqat jamoa roʻyxatidagi va `OISHA_CRM_SELLER_ENUM_MAP_JSON` da bor sotuvchi qabul qilinadi. Roʻyxatdan chiqqan odamning xabari shu zahoti olinmay qoʻyadi.
- Xabarlar 90 kun saqlanadi (`KEEP_DAYS`). Mijoz oʻchirgan xabarning matni bizda ham oʻchadi.
- Avtomatik bogʻlash faqat amoCRMʼdagi mavjud aniq bogʻlanish boʻyicha ishlaydi. Shubha boʻlsa, sotuvchi qoʻlda ulaydi.
- Kartadan javob yozish alohida yoqiladi: `OISHA_CRM_CHAT_REPLY` (`0` oʻchiq, `owner` faqat egasi, `1` hamma). U faqat egasining Telegram kanalidagi suhbatlarga tegishli.
