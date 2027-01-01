# Server sozlamalarining shifrlangan zaxirasi

`oisha-db-backup.timer` — mavjud yagona tungi zaxira yoʻli, Toshkent vaqti bilan 03:30.
Yangi parallel zaxira tizimi ochilmaydi. Baza nusxasidan keyin server sozlamalari va maxfiy
fayllar Google Driveʼdagi "Oisha baza zaxirasi" papkasiga yuboriladi.

## Qamrov va format

| Nusxa | Manba | Arxivdagi yoʻl |
|---|---|---|
| `oisha-config-YYYY-MM-DD.p7m` | Loyiha ildizidagi `.env` | Tiklashda `settings.env` |
| `oisha-private-YYYY-MM-DD.p7m` | `/home/deploy/.secrets/*.conf`, `*.env` | Ildizdagi fayl nomi, jumladan `claude_oauth.env` |
| Shu maxfiy nusxa | `/home/deploy/.secrets/oisha-private/` | `oisha-private/` va barcha ichki yoʻllar |

Yashirin fayllar va boʻsh ichki papkalar ham kiradi. Boshqa ildiz fayllari kirmaydi.
Symlink, hardlink, maxsus fayl va symlink orqali kelgan ota papka nusxani xato bilan toʻxtatadi.
Chegara: 2048 ta yozuv va 64 MiB fayl mazmuni. Oʻqishdan oldin/keyin inode, hajm, vaqt va
papka tarkibi tekshiriladi; oʻzgarish aniqlansa, hech narsa yuklanmaydi.
`DEPLOYMENT.md` dagi `/etc` yoki loyiha `data/` fayllari bu maxfiy arxiv qamroviga kirmaydi.

Yangi `.p7m` fayl — `oisha-backup-v1` JSON konteyner: CMS ciphertext base64 shaklida,
fayl nomi, versiya va Ed25519 imzo. U bevosita `openssl cms` kirishi emas.
CMS AES-256 shifrlashi va mavjud ochiq `deploy/keys/config-backup-cert.pem` saqlanadi.
Shifrlanmagan arxiv faqat xotirada yigʻiladi va xotirada qayta ochib tekshiriladi.

## Alohida ishonch va ishga tushirish shartlari

- Ochadigan yopiq kalit faqat egasida. Uni soʻramang, oʻqimang, repo, server yoki Driveʼga
  koʻchirmang. Kalit yoʻqolsa, eski nusxalarni ochish imkoni yoʻq.
- Imzolash uchun **alohida** Ed25519 kalit kerak: `OISHA_BACKUP_SIGNING_KEY_FILE`.
  U server hisobiga tegishli, oddiy fayl va `600` huquqli boʻlishi kerak. Tiklash kalitini
  imzolashga ishlatmang. Imzo kalitini arxivga kiradigan manbalar ichiga joylamang.
- Imzoning ochiq tekshirish kalitini egasining oflayn kompyuteriga Driveʼdan mustaqil ishonchli
  kanal bilan oldindan mahkamlang. Arxiv ichidan yoki oʻsha Drive papkasidan olingan kalitga
  ishonmang. Bu himoya Drive yozish ruxsati bor tomonning soxta nusxasini rad etadi;
  server va imzolash kaliti buzilishidan himoya bermaydi.
- Barcha `.secrets` yozuvchilari (deploy, rotatsiya, qoʻlda yangilash) bir xil
  `/home/deploy/oisha-backups/db/.private-snapshot.lock` uchun eksklyuziv `flock` olishi kerak.
  Qulf butun koʻp-faylli yangilanish davomida ushlanadi. Zaxira shu qulfni umumiy rejimda oladi.
  Qulf papkasi `700`, qulf fayli `600` va egasi bir xil server hisobi boʻlishi kerak.
  Qulf papkasi barcha jarayonlarda bir xil `OISHA_DB_BACKUP_DIR` orqali belgilanadi.
  Barcha yozuvchilar moslashtirilgandan keyingina `OISHA_BACKUP_WRITERS_LOCKED=1` beriladi.
  Metadata tekshiruvi kuzatilgan oʻzgarishni ushlaydi, ammo muvofiqlashmagan yozuvchini
  toʻliq tranzaksiyaga aylantirmaydi.
- Imzo sozlanmasa, ikkala shifrlangan nusxa; yozuvchi qulfi tasdiqlanmasa, maxfiy nusxa
  yuklanmaydi. Baza nusxasi va ikkinchi ish mustaqil bajariladi, xato xabari saqlanadi.
- Ushbu patch kalit, muhit yoki production sozlamalarini oʻzi oʻzgartirmaydi.
  Hozirgi sozlamaga shunchaki qoʻllash shifrlangan nusxalarni yuqoridagi shartlar bajarilguncha
  toʻxtatadi. Ishga tushirish alohida rejalashtiriladi.

## Saqlash va parallel ish

Shifrlangan ikkala tur uchun avtomatik oʻchirish va shu kunning eski nusxasini almashtirish
**toʻxtatilgan**. Haqiqiy tiklash tekshiruvisiz `30` nusxa limiti qoʻllanmaydi.
SHA-256 faqat yuklangan baytlarni tekshiradi; bu egadagi kalit bilan tiklash isboti emas.
Eski nusxalar va Drive savati oʻzgartirilmaydi. Joy sarfi kuzatilishi kerak.
Faqat yangi nusxa oflayn alohida katalogga muvaffaqiyatli tiklangandan keyin saqlash siyosati
alohida oʻzgartirilishi mumkin; bu patch avtomatik tozalashni qayta yoqmaydi.
Baza nusxalarining avvalgi saqlash siyosati davom etadi.

Drive papkasini topish, shu kunning nusxasini tekshirish va yuklash bitta hostdagi
`.drive-upload.lock` bilan ketma-ket bajariladi. Aynan bir faylni qayta yuborish SHA-256 bilan
aniqlanadi. Shu nomdagi boshqa ciphertext boʻlsa, eski fayl saqlanadi va xato qaytadi.
CMS tasodifiy shifrlaydi: qayta hosil qilingan shu kunning arxivi aynan qayta yuborish hisoblanmaydi.
Har snapshot yangi generation ID oladi; bir kunda bir nechta avlod saqlanishi mumkin.
Qulf turli hostlar yoki turli qulf papkalari oʻrtasida ishlamaydi: yozuvchi faqat bitta server.

## Yangi nusxani oflayn tiklash

Egadagi yopiq tiklash kaliti turgan oflayn kompyuterda, alohida tiklash ish katalogidan
(repo modulini `PYTHONPATH` orqali mavjud qiling). Barcha kirish/chiqish yoʻllari shu
katalog ichida boʻlishi shart; ota katalogga chiqish va symlink rad etiladi:

```bash
umask 077
python -m scripts.backup_restore \
  --input oisha-private-YYYY-MM-DD.p7m \
  --verify-key ./backup-signing-public.pem \
  --decrypt-key ./oisha-tiklash-kaliti.pem \
  --output ./yangi-izolyatsiyalangan-tiklash
```

Sozlamalar nusxasi uchun `--input` ga `oisha-config-YYYY-MM-DD.p7m` beriladi.
Imzo, versiya va fayl nomi **ochishdan oldin** tekshiriladi. Keyin CMS ochiladi;
maxfiy arxivdagi barcha yoʻllar, turlar, takrorlar va hajmlar **yozishdan oldin** tekshiriladi.
Chiqish katalogi yangi boʻlishi shart; mavjud katalog va fayllar ustidan yozilmaydi.
Papka huquqi `700`, fayl huquqi `600`. CLI sir yoki OpenSSL xatosidagi mazmunni chiqarmaydi.
Disk xatosida yangi chiqish katalogi qisman qolishi mumkin; uni muvaffaqiyatli tiklash deb hisoblamang.

Tiklangan `oisha-private/` tarkibi `.secrets/oisha-private/` ga, ildizdagi `.conf`/`.env`
fayllari `.secrets/` ga mos keladi. `settings.env` loyiha `.env` fayliga mos keladi.
Bu vosita serverga koʻchirmaydi va xizmatni qayta ishga tushirmaydi.
Fayllar roʻyxati va kalitlarni amalda oʻqish mumkinligi alohida tekshiriladi; nusxa sanasi
va ishonchli katalogdagi kutilgan nom ham tekshiriladi. Imzo oʻzi nusxaning eng yangiligini isbotlamaydi.

## Oldingi nusxalar va kalit almashinuvi

Eski `.p7m` — imzosiz CMS DER. Yangi vosita uni avtomatik ishonchli deb qabul qilmaydi.
Oldingi nusxalarni oʻchirmang yoki imzolab qayta ishonchli deb belgilamang. Zaruratda faqat
oldindan mustaqil saqlangan ishonchli checksum/manba orqali tekshirilgan eski nusxa bilan,
alohida izolyatsiyalangan muhitda eski tiklash tartibi ishlatiladi.

Tiklash kaliti yoki sertifikatni almashtirish bu patch vazifasiga kirmaydi. Eski yopiq
kalitni u bilan shifrlangan nusxalar (Drive savati ham) bor ekan saqlang. Imzolash kaliti
almashsa ham oldingi ochiq tekshirish kalitlarini tegishli nusxalar uchun oflayn saqlang.

## CI review aniqliklari

Har yangi yuklash nomi sanadan keyin tasodifiy 32 belgili generation ID oladi. Shu sabab
bir kun ichidagi keyingi snapshot ham saqlanadi; eski in-flight nusxa yangi avlodni
toʻxtatmaydi. Aynan bir nomli mavjud fayllar orasida bittasi farq qilsa ham upload xato
bilan tugaydi. Sana eski nomlar uchun ham qoʻllanadi; ishonchli inventarsiz avtomatik
eng yangi avlod tanlanmaydi. Arxiv yoʻli UTF-8 da 512 baytdan va 16 qismdan oshmaydi;
backslash/colon nomlar snapshot vaqtida rad etiladi. Bu chegaralar tar overheadini ham
cheklaydi. 2048 limit sunʼiy ildizga emas, arxivdagi haqiqiy yozuvlarga tegishli.
