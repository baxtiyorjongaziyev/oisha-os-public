# AGENT_EXPERIENCE

Faqat tekshirilgan faktlar. Har yozuv `✅ Ishladi`, `❌ Ishlamadi`, `➡️ Qoida` ko'rinishida.

## 2027-01-01 — To'liq test va deploy zanjiri

- ❌ Ishlamadi: `SKIP_LIVE=1 python -m pytest -q` lokal Windows'da 828 test fayli bilan 10 daqiqada tugamadi (timeout).
- ✅ Ishladi: PR CI `pull-request-tests` 12 185 testni ~5–7 daqiqada yugurtiradi; lokal tekshiruv uchun o'zgargan modul testlarini (`tests/test_owner_panel*.py`) yugurtirish yetarli, to'liq ishonch CI dan olinadi.
- ❌ Ishlamadi: `main` CI yil chegarasida (2027-01-01) `test_create_income_airtable_record_tranzaksiyalar` da yiqildi — sabab bizning PR emas, `main` dagi 2027 P&L oylari xatosi.
- ✅ Ishladi: `main` dagi qizil testni alohida PR (#145) tuzatib merge qilgach, PR branchga `origin/main` merge qilinib push qilindi va CI yashil bo'ldi.
- ✅ Ishladi: `oisha-os-public` merge bo'lgach deploy `oisha-control` reposidagi `deploy-public-code.yml` orqali ketadi; bu workflow har 15 daqiqada cron bilan ishlaydi, qo'lda `gh workflow run deploy-public-code.yml --ref main` bilan ham ishga tushiriladi. U `hetzner-deploy.yml` ni yangi yashil public commit uchun ko'taradi.
- ➡️ Qoida: public repo merge qilingach, `oisha-control` da `Deploy public code` run muvaffaqiyatli tugaganini va `hetzner-deploy.yml` run aynan yangi commit sha bilan `success` bo'lganini tekshiring; cron kutmasdan workflow_dispatch qiling.
- ➡️ Qoida: lokal `.codex/` kabi agent sozlamalarini commit qilmang; `.git/info/exclude` ga qo'shib yashiring. `.codex/config.toml` kabi tracked faylga API kalit yozilgan bo'lsa, darhol HEAD ga qaytaring va egasiga kalitni almashtirishni ayting.
