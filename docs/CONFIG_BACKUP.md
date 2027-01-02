# Server sozlamalarining shifrlangan zaxirasi

`oisha-db-backup.timer` har kecha 03:30 da (Toshkent) baza nusxasidan keyin server sozlamalari faylini ham
shifrlab, Google Drive'dagi "Oisha baza zaxirasi" papkasiga yuklaydi: `oisha-config-YYYY-MM-DD.p7m`.
Maxfiy papka (`/home/deploy/.secrets/oisha-private`) va uning yonidagi `claude_oauth.env`, `capi-ingest.conf` ham
bitta faylda xuddi shunday boradi: `oisha-private-YYYY-MM-DD.p7m`.
Har turdan oxirgi 30 ta nusxa saqlanadi. Xato boʻlsa, egasiga Telegram xabari keladi.

- Shifrlash: `deploy/keys/config-backup-cert.pem` (ochiq sertifikat, maxfiy emas).
- Ochish: yopiq kalit faqat egasida. U serverga, repoga yoki Google Drive'ga qoʻyilmaydi.
  Kalit yoʻqolsa, eski nusxalarni hech kim ocha olmaydi.

## Tiklash

Drive'dan kerakli `.p7m` faylni oling va yopiq kalit bor kompyuterda ishga tushiring:

```bash
umask 077
openssl cms -decrypt -binary -inform DER -in oisha-config-YYYY-MM-DD.p7m -inkey oisha-tiklash-kaliti.pem -out tiklangan.env
```

Natijani serverdagi `/home/deploy/oisha-os/.env` ga `600` huquqi bilan qoʻying, soʻng lokal nusxani oʻchiring.

Maxfiy papka nusxasi ichida `tar.gz` bor:

```bash
umask 077
openssl cms -decrypt -binary -inform DER -in oisha-private-YYYY-MM-DD.p7m -inkey oisha-tiklash-kaliti.pem -out private.tar.gz
mkdir -p tiklangan && tar -xzf private.tar.gz -C tiklangan
```

`tiklangan` ichidagilarni serverdagi `/home/deploy/.secrets` ga (papka `700`, fayllar `600`, egasi `deploy`) qoʻying,
soʻng lokal nusxalarni oʻchiring.

## Kalitni almashtirish

Buyruq repo ildizida ishlaydi: yopiq kalit repodan tashqariga, sertifikat esa kerakli joyga yoziladi.
Eski kalitni Drive'da (savati bilan) u bilan shifrlangan bitta ham nusxa qolmaguncha saqlang.

```bash
umask 077
mkdir -p ~/oisha-tiklash-kaliti-yangi
openssl req -x509 -newkey rsa:3072 -sha256 -nodes -days 3650 -subj "/CN=oisha-config-backup" -keyout ~/oisha-tiklash-kaliti-yangi/oisha-tiklash-kaliti.pem -out deploy/keys/config-backup-cert.pem
```
