# Server sozlamalarining shifrlangan zaxirasi

`oisha-db-backup.timer` har kecha 03:30 da (Toshkent) baza nusxasidan keyin server sozlamalari faylini ham
shifrlab, Google Drive'dagi "Oisha baza zaxirasi" papkasiga yuklaydi: `oisha-config-YYYY-MM-DD.p7m`.
Oxirgi 30 ta nusxa saqlanadi. Xato boʻlsa, egasiga Telegram xabari keladi.

- Shifrlash: `deploy/keys/config-backup-cert.pem` (ochiq sertifikat, maxfiy emas).
- Ochish: yopiq kalit faqat egasida. U serverga, repoga yoki Google Drive'ga qoʻyilmaydi.
  Kalit yoʻqolsa, eski nusxalarni hech kim ocha olmaydi.

## Tiklash

Drive'dan kerakli `.p7m` faylni oling va yopiq kalit bor kompyuterda ishga tushiring:

```bash
openssl cms -decrypt -binary -inform DER -in oisha-config-YYYY-MM-DD.p7m -inkey oisha-tiklash-kaliti.pem -out tiklangan.env
```

Natijani serverdagi `/home/deploy/oisha-os/.env` ga `600` huquqi bilan qoʻying, soʻng lokal nusxani oʻchiring.

## Kalitni almashtirish

Yangi juftlik yarating va faqat sertifikatni repoga qoʻying. Eski kalitni eski nusxalar tugaguncha (30 kun) saqlang.

```bash
openssl req -x509 -newkey rsa:3072 -sha256 -nodes -days 3650 -subj "/CN=oisha-config-backup" -keyout oisha-tiklash-kaliti.pem -out config-backup-cert.pem
```
