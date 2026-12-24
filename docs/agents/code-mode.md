# Cloudflare Code Mode Protokoli

Oisha-OS tizimidagi barcha AI agentlar (**Codex**, **Claude Code**, **Antigravity**) uchun koʻp qadamli API, maʼlumotlar bazasi va MCP (Model Context Protocol) vositalari bilan ishlash standarti.

---

## 1. Konseptsiya

Cloudflare tomonidan ilgari surilgan **Code Mode** tamoyili quyidagicha:
> *"Executing code is all you need for MCP and agentic tools."*

Anʼanaviy agentlarda har bir vosita (tool) alohida JSON sxemasi orqali modelga uzatiladi. Katta APIʼlar (masalan, Cloudflareʼning 2,500+ endpointi, AmoCRM, Turso, Meta Graph) butun kontekst oynasini (millionlab tokenlarni) egallaydi.

**Code Mode arxitekturasida:**
1. Agent minglab vositalar roʻyxatini kontekstda saqlamaydi.
2. Buning oʻrniga atigi ikkita asosiy qadam ishlatiladi:
   - **`search / inspect`**: Kerakli modullar, tiplar yoki endpointlarni aniqlash.
   - **`execute`**: Olingan API va maʼlumotlarni birlashtiruvchi, sikl va filtrlarga ega ixcham kod (Python yoki TypeScript) yozish va qumloqda (sandbox) ishga tushirish.
3. Kontekstga faqat **yakuniy ixcham xulosa** qaytariladi.

---

## 2. Oisha-OS dagi 3 ta qoida

### 1-qoida: Maʼlumotni manbada filtrlang (Filter at Source)
Hech qachon 50 tadan ortiq xom JSON obyektini bevosita agent kontekstiga yuklamang. Agar statistik raqam yoki saralangan natija kerak boʻlsa, filtrlash va hisoblashni skript ichida bajaring:

```python
# Masalan: faol bitimlarni sanash
leads = await amocrm.get_leads()
active_leads = [lead for lead in leads if lead.status_id in ACTIVE_STATUSES]
print(f"Jami faol: {len(active_leads)}")
```

### 2-qoida: "Search then Execute" (2 vosita andozasi)
- Birinchi bosqichda sxema yoki funksiya signaturasini qisqa koʻzdan kechiring.
- Ikkinchi bosqichda barcha kerakli amallarni bajaruvchi bitta skript yozing va ishga tushiring.

### 3-qoida: Koʻp bosqichli amallarni birlashtirish (Single-turn Execution)
Agar operatsiya ketma-ket 3+ bosqichdan iborat boʻlsa:
- Bosqichma-bosqich har safar agentga javob qaytarib, yangi navbat (turn) kutmang.
- Barcha bosqichlarni oʻz ichiga olgan xavfsiz, idempotent skript tuzing.

---

## 3. Agentlar rollari va amaliyoti

- **Codex (Implementer):**
  Katta migratsiyalar, DB tahlillari va ommaviy sinxronizatsiyalarda `python -c` yoki `scripts/` ichidagi yordamchi skriptlardan foydalanadi.
- **Claude Code (Reviewer / Dev):**
  Kodni tahlil qilishda yuzlab fayllarni oʻqimasdan, testlar, diff va xatoliklarni maqsadli buyruqlar orqali tekshiradi.
- **Antigravity (Analyst / Orchestrator):**
  Murakkab biznes hisobotlari (moliya, CRM pipeline, lidlar statistikasi) uchun bitta skript yozib, qisqa xulosani foydalanuvchiga taqdim etadi.

---

## 4. Xavfsizlik

- Lokal userbot sessiyasi Hetzner prod VPSʼga tegishli (203.0.113.20; `ALLOW_LOCAL_RUN=0`).
- `.env` yoki sirlarni kod orqali ekranga chiqarish qatʼiyan taqiqlanadi.
- Skriptlar `AGENTS.md` dagi xavfsizlik chegaralari va `.claude/hooks/guard.py` qoidalariga toʻliq mos boʻlishi shart.

---

## 5. Oisha ichida: `analyze_leads` (amoCRM MCP, 2026-12-14)

Code Mode gʻoyasining birinchi, xavfsiz qadami — "manbada filtrlash":

- `src/services/core/amocrm_mcp/analytics.py` + `tools.py` dagi `analyze_leads` vositasi
  "oxirgi N kun, sotuvchi/status/voronka/kun/hafta/oy boʻyicha" hisobotni **bitta chaqiruvda** beradi.
  Sana oynasi amoCRMʼning oʻzida (`filter[created_at|updated_at|closed_at][from/to]`) filtrlanadi,
  sahifalash va sanash serverda, modelga faqat ixcham raqamlar qaytadi.
- Avval bu savolga javob yoʻq edi: `count_leads` sana filtrini bilmaydi, `search_leads` esa 50 ta
  lid bilan cheklangan (bir sahifa ~16 000 belgi JSON, sotuvchi maydonisiz).
- Faqat oʻqiydi: `GET /api/v4/leads` (allow-list), yozuv yoʻq, model yozgan kod ishga tushmaydi.

### Keyingi bosqich (hali qilinmagan, owner qarori kerak)

Toʻliq Code Mode — model yozgan kodni yopiq qutida (sandbox) ishga tushirish:
1. **Cloudflare:** `@cloudflare/codemode` (`codeMcpServer` / `DynamicWorkerExecutor`) bilan
   alohida Worker, u Oisha MCPʼni secret bilan chaqiradi. Worker Loader binding va Cloudflare
   tarifi kerak (narxi tekshirilmagan).
2. **Claude API:** programmatic tool calling (`code_execution_20260120` + `allowed_callers`).
   Oishada hozir `ANTHROPIC_API_KEY` yoʻq (`claude_max` obuna CLI orqali, vositasiz), demak alohida
   pullik API kalit kerak boʻladi.
3. Gemini agentlari (`src/agents/core.py`) har tsiklda 20 ta vosita sxemasini (~10 450 belgi)
   qayta yuboradi, 5 tsiklgacha — bu ham keyingi optimallashtirish nomzodi.
