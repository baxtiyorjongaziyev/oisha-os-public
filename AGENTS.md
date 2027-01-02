# Oisha-OS Agent Coordination Protocol

> Bu fayl — **xarita**, ensiklopediya emas (~100 qator). Batafsil: `docs/agents/`.
> Barcha AI agentlar (Claude, Codex, Gemini, Jules, Antigravity) ish boshlashdan oldin shu faylni
> o'qiydi. Bu faylni 150 qatordan oshirmang — tarix va tafsilot `docs/agents/` ga yoziladi.

> Ichki hujjatlar (handoff jurnali, PRD, arxiv, ichki skilllar) bu repoda yoʻq. Repo ochiq boʻlishi mumkin:
> mijoz yoki xodim telefoni, Telegram ID, karta raqami va mijoz fayllari hech qachon commit qilinmaydi.
> Tekshiruv: `python scripts/check_personal_data.py`. Xususiy sozlamalar: `docs/PUBLIC_REPO_SETUP.md`.

## Qayerda nima bor

| Mavzu | Fayl |
|---|---|
| Loyiha, stack, buyruqlar, arxitektura | `CLAUDE.md` |
| Kod standartlari (400 qator, facade, funksiya hajmi) | `docs/agents/code-standards.md` |
| Oltin tamoyillar (agent uchun mexanik qoidalar) | `docs/agents/golden-principles.md` |
| Avtonom dev loop (Ralph) | `scripts/ralph/` |
| Deploy | `DEPLOYMENT.md`, `deploy/` |
| Server sozlamalari zaxirasi va tiklash | `docs/CONFIG_BACKUP.md` |
| Xavfsizlik | `SECURITY.md`, `docs/PUBLIC_REPO_SETUP.md` |
| O'zbekcha matn, apostrof, yangi alifbo | `.agents/skills/uzbek-text/SKILL.md` |
| Cloudflare Code Mode (token tejash, kodli ijro) | `docs/agents/code-mode.md`, `.agents/skills/code-mode/SKILL.md` |

## Asosiy qoidalar

1. **Bir faylga bir vaqtda bitta agent yozadi.** Ish boshida `## Locks
` ga yoziladi, tugagach o'chiriladi.
2. **Shared fayllar** (`settings.py`, `context.py`, `boot.py`, shu `AGENTS.md`) — faqat Coordinator.
3. **Pre-flight har PR dan oldin** (pastga qarang). Qizil bo'lsa — PR yo'q.
4. **git va PR (full automation):** commit → push → PR. `main` ga to'g'ridan-to'g'ri push yo'q. AI agentlar har bir PR'ni mustaqil AI review/self-review qiladi, review izohlarini o'zi hal qiladi va CI to'liq yashil, konflikt yo'q hamda pre-flight tekshirilgan bo'lsa avtomatik `gh pr merge <pr> --squash` qiladi. Yashil PR'ni draft yoki "review kutilmoqda" holatida owner'ga qoldirish taqiqlanadi; owner tasdig'i faqat agent texnik jihatdan bajara olmaydigan tashqi autentifikatsiya (2FA/parol/huquqiy imzo) uchun so'raladi.
5. **Kod hajmi:** production fayl ≤ 400 qator, funksiya ≤ 60 qator → `docs/agents/code-standards.md`.
6. **Handoff SHART VA MAJBURIY (barcha agentlar: Claude, Codex, Gemini, Jules, Antigravity):** foydalanuvchi eslatishini kutmasdan, har bir bajarilgan ish yakunida ichki handoff jurnaliga (bu repodan tashqarida) yozing (sana/agent, bajarilgan ish, oʻzgargan fayllar, tekshiruv dalili, qolgan ish/bloker). Handoff yozilmagan ish tugallanmagan hisoblanadi.
7. **Airtable o'zgarishi** → darhol Obsidian `20-Areas/Airtable_Operatsion_Tizimi_va_Ozgarishlar.md`
   va `brain_log` ga muhrlanadi (Owner qoidasi, 2026-09-15).
8. **Sirlar hech qayerga yozilmaydi:** token, parol, session string, API key.
9. **Umumiy skills:** Codex, Claude va Antigravity barcha takrorlanadigan ishlar uchun `.agents/skills/skill-evolution/SKILL.md` qoidasiga amal qiladi. Mos skill mavjud bo‘lsa, ish boshlashdan oldin o‘qiydi; yangi tasdiqlangan workflow paydo bo‘lsa, ish tugagach `.claude/skills/<skill>/SKILL.md` ni yangilab, `python scripts/sync_agent_skills.py` ni yuritadi (`.agents/skills` nusxa: faqat u yerga yozilgan skill sinxronlashda oʻchadi).

10. **Soxta ma'lumot taqiqlanadi (owner, 2026-10-10):** chat, Obsidian, skills, kod, jadval, hisobot va tashqi tizimlarda uydirma ma'lumotni haqiqiy fakt sifatida yozmang. Yetishmagan qiymatni taxminiy raqam yoki nol bilan to'ldirmang; `noma'lum` yoki `tekshirilmagan` deb belgilang. Faktga manba va kerak bo'lsa sanani qo'shing; taxminni aniq ajrating. Bajarilmagan ishni `bajarildi`, yuborilmagan hisobotni `topshirildi`, tasdiqlanmagan to'lovni `to'landi` demang. Xato aniqlansa, manbasi bilan ochiq tuzatish kiriting. Sintetik test ma'lumotlari aniq belgilansin va haqiqiy operatsion yozuvlarga aralashmasin.
11. **Full avtonomiya, owner'ga topshirmaslik:** AI agentlar kod yozish, review, CI tuzatish, PR merge, deploy va prod tekshiruvni to'liq o'zi bajaradi; yashil PR yoki oddiy ish uchun owner tasdig'i so'ralmaydi va hech bir vazifa "owner bajaradi/review qiladi" deb qoldirilmaydi. Faqat agent texnik jihatdan bajara olmaydigan tashqi autentifikatsiya (2FA, owner paroli/kaliti, shaxsiy rozilik talab qiladigan huquqiy imzo) yuz berganda aniq sahifa/tugmani bir marta ayting; qolgan barcha qadamlarni agent avtomatik bajaradi.
    Bu Oisha ichidagi tasdiq botlari va gate'larga ham tegishli: faqat oʻqiydigan yoki hech kimga hech narsa yubormaydigan amal uchun owner'dan tasdiq soʻralmaydi. Tasdiq faqat oʻchirish, bloklash, guruhdan chiqish, hisob xavfsizligi/maxfiylik va pul uchun qoladi.
    Egasining claude.ai Telegram ulagichi orqali yuboriladigan oddiy matnli xabarlar (`send_message`, `reply_to_message`, mijozlarga ham) va `/vazifa` buyruqlari ikkinchi tasdiqsiz ketadi, har biri haqida egaga xabarnoma boradi. 2026-12-25 dan rasm, video, ovoz, stiker, GIF va fayl ham shunday (egasi: "Ha, hammaga tasdiqsiz"). Story, rejalashtirilgan media, forward, jamoadan tashqarida tahrir, oʻchirish, bloklash va hisob sozlamalari tasdiq bilan qoladi. Oʻchirish: `TELEGRAM_MCP_OUTSIDE_TEXT_AUTO=0`, media uchun `TELEGRAM_MCP_OUTSIDE_MEDIA_AUTO=0`.
    Codex orqali egasi topshirgan oddiy xabar va javoblar uchun faqat shaxsiy SSH ulagichi jarayonida `TELEGRAM_MCP_CODEX_TEXT_AUTO=1` beriladi. Asosiy akkauntdan yuborilgan har bir xabar haqida egaga bildirishnoma keladi. Yangi ruxsat buyruqlar, formatlangan xabarlar, media va boshqa akkauntlarga tatbiq etilmaydi. Sozlama berilmasa yoki `TELEGRAM_MCP_OUTSIDE_TEXT_AUTO=0` boʻlsa, avvalgi tasdiqlash tartibi saqlanadi.

12. **O'zbekcha matn va apostrof (owner, 2026-10-29):** kodda o'zbekcha matn faqat **ikki tirnoq** ichida yoziladi. `oʻ`/`gʻ` → `ö`/`ğ` (yangi alifbo) yoki `ʻ` (U+02BB); tutuq belgisi → `ʼ` (U+02BC). ASCII `'` so'z ichida **taqiqlanadi**: `'qo'ng'iroq'` SyntaxError beradi, `"qo'ng'iroq"` esa keyingi tahrirda kodni buzadi. Identifikator, email, teg, username — ASCII, ularga tegilmaydi. Tekshiruv: `python scripts/check_uzbek_text.py --staged`; batafsil: `.agents/skills/uzbek-text/SKILL.md`.

13. **Code Mode (kontekstni asrash — Cloudflare pattern):** koʻp bosqichli API/MCP operatsiyalarida yoki katta maʼlumotlarni tahlil qilishda barcha agentlar (Claude, Codex, Antigravity) xom JSON bilan kontekstni toʻldirmasdan, ixcham skript yozib (`execute`) lokal filtrlaydi va faqat yakuniy natijani oladi. Batafsil: `docs/agents/code-mode.md` va `.agents/skills/code-mode/SKILL.md`.
14. **24/7 Online Full Automation (hech narsa lokalda qolmasin):** lokalda qolib ketgan kod — ishlamayotgan kod. Har bir yakunlangan oʻzgarish `commit → push → PR → AI review/CI yashil → avtomatik merge → Hetzner VPS deploy → /readyz tekshiruvi` zanjiridan oʻtib, online 24/7 ishlashi shart; faqat lokalda qoldirib "tayyor" deyish taqiqlanadi.
15. **Graphify (kod bazasi xaritasi — token tejash):** arxitektura, chaqiruv zanjiri yoki fayllar bogʻliqligini qidirishda `graphify-out/graph.json` mavjud boʻlsa, barcha agentlar (Claude, Codex, Antigravity) koʻp fayl oʻqishdan oldin `graphify query "<savol>" --budget 1500` yoki `graphify path "<A>" "<B>"` orqali kerakli tugunlarni topadi. Kod oʻzgarganda `graphify update .` (`0` LLM token; `.graphifyignore` faqat kod fayllarini qamrab oladi) bilan yangilanadi.
16. **Egasi nomidan yozish (owner, 2026-12-24):** egasi nomidan yoziladigan har qanday matnda (Telegram, vazifa, izoh, qoralama) 🙏 va shunga oʻxshash ibodat yoki diniy belgilar ishlatilmaydi. "Iltimos" soʻzi ham yozilmaydi: "qoʻl ostimdagilardan iltimos qilmayman, man buyuraman, ular bajarishadi. Agar bajarishmasa, nimaga bajarmasligini aytishi kerak". Xodimga topshiriq aniq buyruq shaklida beriladi: nima qilinadi, qachongacha, qanday tekshiriladi, bajarilmasa sababi yoziladi. Haqorat va qoʻpollik emas, qisqa va aniq gap. Vazifa berish tartibi: `docs/jonbranding-vazifa-reglamenti.md`, `.agents/skills/jonbranding-delegation/SKILL.md`.

## Dalil va tekshiruv (owner, 2026-10-10)

- Muhim fakt va raqam uchun tekshirilgan manba, davr, birlik va tekshiruv sanasini saqlang. Havola, hujjat raqami, iqtibos yoki tool natijasini uydirmang; ochilmagan manbani o'qilgan demang.
- `Manbadan tekshirilgan`, `owner aytgan`, `hisoblangan`, `taxmin` va `noma'lum`ni ajrating. Owner aytgan ma'lumotni hujjatdan tasdiqlangan deb ko'rsatmang.
- Eski chat, xotira, Obsidian yoki boshqa AI javobi joriy holat isboti emas. O'zgaruvchan holatni vakolatli manbadan qayta tekshiring; kirish bo'lmasa, sana va cheklovni ayting.
- Manbalar zid bo'lsa, farqni yozing va asl hujjat bilan yarashtiring. Hal qilinmagan muhim tafovutga tayangan hisobot yoki to'lovni yubormang; mustaqil ishlarni davom ettiring.
- Muhim moliyaviy hisobni kalkulyator yoki kod bilan hisoblang; kiruvchi qiymatlar, formula, davr, valyuta va yaxlitlashni qayd qiling. Jami va tarkibni alohida solishtiring. To'g'ri arifmetika manbaning to'g'riligini isbotlamaydi.
- Har tashqi amaldan keyin holatni qayta o'qing. Bosilgan tugma, yuborish urinishlari yoki tayyor fayl muvaffaqiyat isboti emas; qabul raqami, yakuniy status yoki amaldagi natija kerak. Natija noaniq bo'lsa, takroriy yuborishdan oldin mavjud yozuvni tekshiring.
- Yakuniy javobda bajarilgan, qisman va ochiq ishlarni dalilga mos ayting. Tekshiruv qamrovini oshirib ko'rsatmang; qisman tekshiruvdan 'barcha muammo hal' xulosasini chiqarmang.
- Xato topilsa, oldingi da'voni aniq tuzating va undan kelib chiqqan qayd, hisob yoki skillni tekshiring. Xatoni yangi tasdiqlanmagan da'vo bilan almashtirmang.
- Qoidaning faylga yozilishi boshqa agentlar uni o'qigani yoki galutsinatsiya butunlay yo'qolgani isboti emas. Boshqa agent fikri mustaqil birlamchi dalil hisoblanmaydi.

## Xavfli zonalar (hook bilan bloklangan — `.claude/hooks/guard.py`)

- ⚠️ **Userbot sessiyasi Hetzner VPS'ga tegishli.** Lokal `src/main.py` / userbot ishga tushirish →
  prod sessiya `AuthKeyDuplicatedError` bilan o'ladi. `ALLOW_LOCAL_RUN=0`.
- `.env`, session fayllar, sirlarni o'qish/yozish taqiqlanadi.
- **Zaxira (2027-01-01):** `oisha-db-backup.timer` har kecha 03:30 da baza, server sozlamalari va `oisha-private` nusxasini
  Google Driveʼga yuboradi (oxirgi ikkitasi shifrlangan). Yangi zaxira yoʻli ochmang, shuni kengaytiring.
  Ochadigan yopiq kalit faqat egasida: uni soʻramang, oʻqimang, repo, server yoki Driveʼga koʻchirmang.
  Tiklash va kalit almashtirish: `docs/CONFIG_BACKUP.md`.
- `git push --force`, `main` ga push, `git reset --hard`, `rm -rf` — bloklangan.
- Telegram MCP portlari (8765/8766) public qilinmaydi; mutatsiyalar faqat owner tasdig'i bilan.
- `src/services/debug/` production'da import qilinmaydi.

## Dead Files (tegmang)

`src/services/debug/`, `src/legacy/`, `src/agents/` ichki qismlari (refactor scope'dan tashqari).

## Roles

| Agent | Scope | Owner |
|-------|-------|-------|
| **Coordinator** | AGENTS.md, settings.py, context.py, boot.py, PR merge | @user, AI Coordinator (Antigravity/Codex/Claude) |
| **Parser** | main.py → handlers/, commands/, schedulers/ | — |
| **Hisobchi** | finance engine / handlers / schema | — |
| **Security** | tests/, bandit issues, exception handling | — |
| **Migration** | global variable → app_ctx.* | — |
| **Database** | database.py, migrations, SQL optimization | — |
| **API Server** | api_server.py, endpoints, auth | — |
| **Integration** | AmoCRM, Airtable, Telegram integrations | — |
| **Documentation** | README, API docs, inline docs | — |
| **Performance** | profiling, caching, optimization | — |
| **Code Quality** | dead code, naming, type hints | — |

## Locks

> Faqat **faol** qulflar. Boʻshatilgan qulf oʻchiriladi (tarix → handoff-log).

(Hozircha faol qulf yoʻq.)

## Pre-flight Checklist (har bir PR dan oldin)

```powershell
$env:SKIP_LIVE=1; python -m pytest -q --tb=short
bandit -r src/ -ll
python scripts/check_uzbek_text.py --staged
```

`check_uzbek_text.py` mavjud qarzni `config/uzbek_text_baseline.txt` da qulflaydi
(`--all --baseline`); yangi xato qo'shilsa qizil. Batafsil: `.agents/skills/uzbek-text/SKILL.md`.

## Branch & Commit

- Branch: `feat/<short-description>` yoki `fix/<short-description>`
- Commit: `feat(scope): message` / `fix(scope): message` / `refactor(scope): message`
- Avtonom loop commitlari oxirida `[ralph]` bo'ladi.

## VS Code: uch agent

Ish boshida `AGENTS.md` ni o'qing. Bir checkoutda bitta implementer yozadi; reviewer va analyst shu fayllarga yozmaydi.
