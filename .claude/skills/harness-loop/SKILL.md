---
name: harness-loop
description: Oisha-OS da har bir kod ishi (feature, fix, refactor) uchun majburiy sikl — reja, branch, gate'lar, PR, CI va review loop, merge, merge'dan keyingi tekshiruv. Kod yozish, PR ochish, push qilish yoki merge qilishdan oldin ishlating.
---

# Harness Loop (Oisha-OS)

> Maqsad: ish hech qachon "yarim" qolmasin va hech qachon yoʻqolmasin.
> Har bir bosqichning **gate**i bor: gate oʻtmaguncha keyingisiga oʻtilmaydi.
> Sabab boʻlgan hodisa: 2026-11-19, PR #1099 merge boʻlgandan keyin push qilingan
> commit `main` ga tushmay qoldi (keyin PR #1101 bilan qoʻlda tiklandi).

## Sikl

```
0 Sync → 1 Reja → 2 Branch → 3 Bajarish → 4 Gate → 5 PR → 6 CI/Review loop → 7 Merge → 8 Post-merge → 9 Handoff
                              ↑______________ gate qizil ______________|
```

### 0. Sync
- `git fetch origin main`; `AGENTS.md` dagi `## Locks` va `docs/agents/handoff-log.md` oxirini va `.agents/LESSONS.md` ni oʻqing.
- **Gate:** kerakli fayllar boshqa agent qulfida emas.

### 1. Reja
- Ishni 3–7 ta tekshiriladigan qadamga boʻling; har biri uchun "tayyor" mezonini yozing.
- **Gate:** har bir qadamning tekshiruvi aniq (test nomi, buyruq yoki URL).

### 2. Branch
- Har doim **yangi** branch, `origin/main` dan: `git switch -c feat/<nom> origin/main`.
- **Gate:** branchda ochiq PR yoki merge boʻlgan PR yoʻq.

### 3. Bajarish
- Kichik commitlar, `feat(scope): …` / `fix(scope): …`. Fayl ≤ 400 qator, funksiya ≤ 60.
- Har bir yangi xatti-harakat uchun test (avval qizil, keyin yashil).

### 4. Gate (har push dan oldin)
```bash
SKIP_LIVE=1 python -m pytest -q --tb=short
bandit -r src/ -ll
ruff check --select F821,F822,ASYNC210,ASYNC221 --per-file-ignores "src/config.py:F822" src/
python scripts/check_uzbek_text.py --base origin/main
```
- **Gate:** hammasi yashil (`AGENTS.md` 3-qoida). `main` dan meros qizil test boʻlsa — avval uni
  alohida PR da tuzating (yoki shu PR da, sababini PR body da yozib); qizil holatda PR ochilmaydi.

### 5. PR
- `.github/pull_request_template.md` boʻyicha; "Tekshiruv" da faqat haqiqatan bajarilganini belgilang.
- Draft faqat ish hali tugamaganda ishlatiladi; tayyor va gate yashil boʻlishi bilan AI agent `gh pr ready <pr>` qiladi.
- **Gate:** PR body da tekshirilmagan narsa "TEKSHIRILMAGAN" deb yozilgan va PR draftda qolib ketmagan.

### 6. AI self-review / CI loop
- Yiqilgan check → log oʻqing (`gh run view <id> --log-failed`) → sabab sizdanmi yoki `main` danmi aniqlang.
- Har PR'da AI self-review majburiy: diffni xavfsizlik, regressiya, test qamrovi va dataloss boʻyicha tekshiring; topilgan muammoni tuzatib, tegishli tekshiruvni qayta yugurtiring.
- Review sharhi (avtomatik botlar ham) → tuzating → thread ga bir qatorli javob → resolve.
- **Har push dan oldin PR holatini tekshiring:**
  ```bash
  gh pr view --json state -q .state   # MERGED yoki CLOSED bo'lsa — PUSH QILMANG
  ```
  `MERGED` boʻlsa: `git switch -c feat/<nom>-followup origin/main && git cherry-pick <sha>` va yangi PR.
- **Gate:** barcha check yashil, ochiq review thread yoʻq, AI self-review natijasi PR body yoki izohida qayd etilgan. Owner review kutilmaydi.

### 7. Merge
- AI agent o'zi merge qiladi: oxirgi commit CI dan oʻtgan, konflikt yoʻq va pre-flight yashil bo'lsa `gh pr merge <pr> --squash` yoki avtomatik merge ishlatiladi.
- Merge dan oldin branchga push davom etmayotganiga ishonch hosil qiling (agent hali ishlayotgan boʻlsa — kuting).
- **Gate:** PR draft/review kutilmoqda holatida qoldirilmaydi; merge natijasi `MERGED` bo'lishi tekshiriladi.

### 8. Post-merge
- `main` dagi CI va deploy (`hetzner-deploy.yml`, `/readyz`) natijasini tekshiring; deploy avtomatik boshlanmasa, agent workflow'ni o'zi ishga tushiradi va natijani tasdiqlaydi.
- Merge boʻlgan branchga keyin commit tushsa, `gh workflow run followup-pr.yml --ref <branch>` ni ishga tushiring: u
  `followup/<branch>-<sha>` PR ochadi (konflikt boʻlsa eski PR ga izoh qoldiradi). Uni agent oʻzi review→merge→deploy qiladi.
- **Gate:** ish `main` da va prod da (yoki "deploy qilinmagan" deb ochiq yozilgan).

### 9. Handoff
- `docs/agents/handoff-log.md` oxiriga: nima qilindi, fayllar, dalil, qolgan ish.
- Xato sababi topilgan boʻlsa — `python scripts/harness/lessons.py add` bilan dalilini yozing; takrorlanadigan jarayon boʻlsa — tegishli skillni yangilang (`skill-evolution`).

## Avtomatlashtirilgan qismlar

| Nima | Qayerda |
|---|---|
| Merge dan keyingi commitlar uchun follow-up PR | `.github/workflows/followup-pr.yml` → `scripts/followup_pr.py` |
| Oʻzbekcha matn guard | `hetzner-deploy.yml` (PR), `uzbek-text-guard.yml` (haftada bir) |
| CI testlar, bandit | `test.yml` |
| Deploy + `/readyz` | `hetzner-deploy.yml` |

**Eslatma:** `GITHUB_TOKEN` bilan ochilgan PR CI ni ishga tushirmaydi. Follow-up PR larda CI ham
ishlashi uchun repo secretlarida `AUTOMATION_PAT` (fine-grained, faqat shu repo: contents +
pull requests write) bo'lishi kerak; agent mavjud ruxsat bilan tekshiradi va sozlaydi, sir qiymatlari logga chiqarilmaydi.
