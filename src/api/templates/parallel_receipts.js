"use strict";
let receiptVersion = 0;

function receiptCoverage(missing) {
  if (missing === "hunter") return "Hunter jurnali ochilmadi. Faqat Oisha jurnalidagi Meta arizalari tekshirildi.";
  if (missing === "local") return "Oisha jurnali ochilmadi. Faqat Hunter jurnalidagi Meta arizalari tekshirildi.";
  return "Meta arizalari holatini tekshirib boʻlmadi.";
}

function showIntakeLinks(snapshot) {
  const box = $("intake-links"), summary = $("intake-link-summary"), detail = $("intake-link-detail");
  const links = snapshot.intake_links;
  box.hidden = !snapshot.can_manage || snapshot.seller_view || links === undefined;
  summary.textContent = detail.textContent = "";
  if (box.hidden) {
    box.open = false;
    return;
  }
  if (!snapshot.leads_fresh || !links) {
    summary.textContent = !snapshot.leads_fresh ? "Arizalarni solishtirish uchun nusxa yangilanishi kerak" :
      "Arizalarni tekshirib boʻlmadi";
    detail.textContent = "Bitimlar bilan bogʻlanishni hozircha tasdiqlab boʻlmaydi.";
    return;
  }
  summary.textContent = "Tasdiqlangan " + links.verified + " ta arizadan " + links.matched +
    " tasi Oishadagi bitimga mos";
  const lines = [
    "Nusxada bitimi topilmagan arizalar soni " + links.missing + ".",
    "Oʻchirilgan bitimga bogʻlangan arizalar soni " + links.deleted + ".",
    "Bitim raqami mos kelmagan yoki yaroqsiz arizalar soni " + links.invalid + ".",
    "Bir nechta arizaga bogʻlangan bitimlar soni " + links.shared_deals + "."
  ];
  if (links.shared_deals) lines.push("Bir bitimga turli manbalardan ariza kelishi mumkin.");
  if (links.deleted) lines.push("Oʻchirilgan bitimni qayta yaratish shart emas.");
  detail.textContent = lines.join(" ");
}

function resetReceiptReview(snapshot) {
  resetDeliveryReview(snapshot);
  receiptVersion++;
  const box = $("meta-receipts");
  box.hidden = !snapshot.can_manage || snapshot.seller_view ||
    (!snapshot.meta_delivery_oldest_at && !snapshot.meta_delivery_missing);
  box.open = false;
  $("check-receipts").disabled = false;
  $("receipt-result").textContent = "";
  $("receipt-list").replaceChildren();
}

document.getElementById("check-receipts").onclick = async () => {
  const version = ++receiptVersion;
  const result = $("receipt-result"), list = $("receipt-list");
  $("check-receipts").disabled = true;
  list.replaceChildren();
  result.textContent = "Arizalar tekshirilmoqda.";
  try {
    const review = await request("/meta-receipts");
    if (version !== receiptVersion) return;
    const reasons = {
      ambiguous: "Telefon bir nechta kontakt yoki bitimda. Mijozni aniqlang",
      event_seen: "Ariza raqami Oisha nusxasida uchradi. Qayta yubormang",
      note_seen: "Ariza raqami bitim izohida uchradi. Bu qabul tasdigʻi emas",
      archive_review: "Arxivda CRM tasdigʻi yetishmaydi. Qayta yubormang",
      claimed: "Arizani qabul qilishga urinish qayd etilgan. Natija nomaʼlum",
      phone_conflict: "Anketada turli telefon raqamlari bor. Toʻgʻri raqamni aniqlang",
      invalid_phone: "Anketadagi telefon raqamini tekshiring. Bitimga avtomatik bogʻlanmadi",
      missing_phone: "Arizada yaroqli telefon raqami topilmagan. Asl arizani tekshiring",
      no_channel: "Yaroqli aloqa maʼlumoti topilmagan", failed: "CRMga yozilgani tasdiqlanmadi",
      pending: "Tasdiq kutilmoqda", conflict: "Bir arizada turli bitimlar qayd etilgan"
    };
    const notes = [];
    if (review.missing) notes.push(receiptCoverage(review.missing));
    if (!review.fresh) notes.push("Nusxa eskirgan yoki tekshiruv tugamagan. Natijalar dastlabki.");
    if (review.more) notes.push("Eng eski 50 ta qayd koʻrsatilgan.");
    if (review.items.length || review.missing || !review.fresh) {
      notes.push("Asl arizani tekshirmasdan qayta yubormang.");
    } else {
      notes.push("Tasdiqlanmagan ariza qolmadi.");
    }
    result.textContent = notes.join(" ");
    for (const item of review.items) {
      const noted = Number.isSafeInteger(item.note_deals) && item.note_deals > 0;
      const match = item.deals > 0 ? item.deals+" ta bitim topildi. Qayta yubormang." :
        noted ? item.note_deals+" ta bitim izohida ariza raqami bor. Qayta yubormang." :
        item.deals === 0 && review.fresh ? "Bitimlarning Meta maydonida bu ariza raqami topilmadi." :
        "Bitim borligini aniqlab boʻlmadi.";
      const date = item.reason === "claimed" ? "Oxirgi urinish "+time(item.updated_at) :
        ["missing_phone", "phone_conflict", "invalid_phone"].includes(item.reason) ? "Telefon tekshiruvi "+time(item.observed_at) :
        item.first_seen == null ? "Oxirgi qayd "+time(item.updated_at) : time(item.first_seen);
      list.append(el("li", "#"+item.receipt+" - "+date+" - "+reasons[item.reason]+". "+match));
    }
  } catch {
    if (version === receiptVersion) result.textContent = "Arizalarni tekshirib boʻlmadi.";
  } finally {
    if (version === receiptVersion) $("check-receipts").disabled = false;
  }
};

let deliveryVersion = 0;
const deliveryLabels = {
  missing_key: "Bitim bor, Meta maydonida ariza raqami topilmagan",
  other_key: "Bitimning Meta maydonida boshqa ariza raqami bor",
  other_deal: "Ariza raqami boshqa bitimda topilgan",
  multiple: "Ariza raqami bir nechta bitimda topilgan",
  missing: "Jurnaldagi bitim nusxada topilmagan",
  deleted: "Bitim oʻchirilgan deb belgilangan",
  unconfirmed: "CRM tasdigʻi yoʻq",
  invalid: "Jurnal yozuvi toʻliq yoki yaroqli emas",
  conflict: "Jurnallardagi tasdiqlar mos kelmagan",
  awaiting_sync: "Oxirgi tekshiruvdan keyin yangilangan",
};

function resetDeliveryReview(snapshot) {
  deliveryVersion++;
  const box = $("meta-deliveries"), check = $("check-deliveries");
  box.hidden = !(snapshot.can_manage && snapshot.can_review_deliveries && !snapshot.seller_view);
  if (box.hidden) box.open = false;
  check.disabled = box.hidden || !snapshot.leads_fresh;
  $("delivery-counts").replaceChildren();
  $("delivery-channels").replaceChildren();
  $("delivery-groups").replaceChildren();
  $("delivery-notes").textContent = "";
  $("delivery-status").textContent = !box.hidden && check.disabled ?
    "Solishtirish uchun bitimlar nusxasi yangilanishi kerak." : "";
}

function validDeliveryTotals(values) {
  const keys = ["matched", ...Object.keys(deliveryLabels)];
  return values && Number.isSafeInteger(values.covered_until) && values.covered_until > 0 &&
    ["total", "shared_targets", ...keys].every(key => Number.isSafeInteger(values[key]) && values[key] >= 0) &&
    values.shared_targets * 2 <= values.total &&
    keys.reduce((sum, key) => sum + values[key], 0) === values.total;
}

function renderDeliveryChannels(totals) {
  const c = totals.channels, list = $("delivery-channels");
  const buckets = ["both", "telegram_only", "sheets_only", "neither", "unknown"];
  const counters = [...buckets, "at_limit", "history_paused", "retry_unknown", "matched_gaps"];
  const gaps = c && c.sheets_only + c.telegram_only + c.neither;
  if (!c || !Number.isSafeInteger(c.retry_limit) || c.retry_limit <= 0 ||
      !counters.every(k => Number.isSafeInteger(c[k]) && c[k] >= 0 && c[k] <= totals.total) ||
      buckets.reduce((sum, key) => sum + c[key], 0) !== totals.total ||
      c.at_limit + c.retry_unknown + c.history_paused > gaps || c.history_paused > c.sheets_only ||
      c.matched_gaps > Math.min(gaps, totals.matched) ||
      totals.matched - c.matched_gaps > c.both + c.unknown) {
    list.append(el("li", "Telegram va Google Sheets tasdiqlarini tekshirib boʻlmadi."));
    return;
  }
  const lines = [];
  if (c.sheets_only) lines.push(c.sheets_only + " ta arizada Google Sheets tasdigʻi bor, Telegram tasdigʻi yoʻq.");
  if (c.telegram_only) lines.push(c.telegram_only + " ta arizada Telegram tasdigʻi bor, Google Sheets tasdigʻi yoʻq.");
  if (c.neither) lines.push(c.neither + " ta arizada ikkala kanal tasdigʻi ham yoʻq.");
  if (gaps) {
    lines.push("Tasdigʻi yetishmagan " + gaps + " ta arizadan " + c.matched_gaps +
      " tasida CRM bitimi va Meta ariza raqami mos.");
    if (c.history_paused) lines.push(c.history_paused +
      " ta eski ariza boʻyicha Telegram xabarlarini qayta yuborish ataylab toʻxtatilgan. Qayta yubormang.");
    if (c.at_limit) lines.push(c.at_limit + " ta arizada qayta urinish hisoblagichi chegaraga yetgan.");
    if (c.retry_unknown) lines.push(c.retry_unknown + " ta arizada urinishlar soni nomaʼlum.");
    const a = c.oldest_update, b = c.latest_update;
    if (Number.isSafeInteger(a) && Number.isSafeInteger(b) && a > 0 && a <= b && b <= 8640000000000) {
      lines.push("Shu qaydlar yangilangan vaqt " + time(a) + (a === b ? "" : " – " + time(b)) + ".");
    }
  }
  if (c.unknown) lines.push(c.unknown + " ta arizada kanal holati nomaʼlum.");
  lines.push("Telegram va Google Sheets tasdigʻi birga qayd etilgan arizalar soni " + c.both + ".");
  if (gaps || c.unknown) lines.push("Tasdiq yoʻqligi xabar yetmaganini anglatmaydi. Avval asl manbani tekshiring.");
  for (const line of lines) list.append(el("li", line));
}

function renderDeliveryGroups(n) {
  if (!n.multiple) return;
  const g = n.groups, list = $("delivery-groups");
  const stages = ["all_closed", "one_open", "many_open", "unknown_stage"];
  const contacts = ["common", "no_common", "unknown_links"];
  const sum = keys => keys.reduce((total, key) => total + g[key], 0);
  const keys = [...stages, ...contacts, "outside", "other_only_open"];
  if (!g || !keys.every(k => Number.isSafeInteger(g[k]) && g[k] >= 0 && g[k] <= n.multiple) ||
      sum(stages) !== n.multiple || sum(contacts) !== n.multiple || g.other_only_open > g.one_open ||
      g.other_only_open + g.outside > n.multiple) {
    list.append(el("li", "Bir nechta bitimda uchragan arizalarni guruhlab boʻlmadi."));
    return;
  }
  const lines = [
    "Bir nechta bitim izohida uchragan " + n.multiple + " ta arizadan " +
      g.many_open + " tasida kamida ikkita ochiq bitim bor. Bitta ochiq bitim borlari " +
      g.one_open + " ta, hammasi yopiq boʻlganlari " + g.all_closed + " ta.",
    "Barcha bitimlarida kamida bitta umumiy kontakt bor arizalar " + g.common +
      " ta. Umumiy kontakt topilmaganlari " + g.no_common + " ta.",
  ];
  if (g.other_only_open) lines.push(g.other_only_open + " ta arizada jurnaldagi bitim yopiq, boshqa bitim ochiq.");
  if (g.outside) lines.push(g.outside + " ta ariza raqami faqat jurnaldan tashqari bitimlar izohida uchradi.");
  if (g.unknown_stage) lines.push(g.unknown_stage + " ta arizada bitim bosqichi aniqlanmadi.");
  if (g.unknown_links) lines.push(g.unknown_links + " ta arizada kontaktlarni toʻliq tekshirib boʻlmadi.");
  lines.push("Har bir ariza alohida sanaldi. Bitimlarni birlashtirishdan oldin mijozni tekshiring.");
  for (const line of lines) list.append(el("li", line));
}

function deliveryNotes(totals) {
  const n = totals.notes, keys = ["same", "multiple", "elsewhere", "absent"];
  const unknown = "Izohlarni solishtirib boʻlmadi.";
  if (!n || !Number.isSafeInteger(n.covered_until) || n.covered_until <= 0 ||
      ![...keys, "same_without_key"].every(k => Number.isSafeInteger(n[k]) && n[k] >= 0)) return unknown;
  const count = keys.reduce((sum, k) => sum + n[k], 0);
  const known = totals.matched + totals.missing_key + totals.other_key;
  if (count < known || count > known + totals.multiple + totals.other_deal ||
      n.same_without_key > Math.min(n.same, count - totals.matched - totals.other_key)) return unknown;
  if (!count) return "Izohi tekshiriladigan bitim topilmadi.";
  renderDeliveryGroups(n);
  return "Nusxada bitimi topilgan " + count + " ta arizaning raqami izohlarda tekshirildi (" +
    time(n.covered_until) + " gacha). Faqat jurnaldagi bitim izohida " + n.same +
    " ta. Shundan " + n.same_without_key + " tasida Meta maydoni boʻsh. Bir nechta bitim izohida " +
    n.multiple + " ta, faqat boshqa bitim izohida " + n.elsewhere + " ta. Standart izohda topilmagani " +
    n.absent + " ta. Izohning oʻzi mijoz birligini tasdiqlamaydi.";
}

document.getElementById("check-deliveries").onclick = async () => {
  const check = $("check-deliveries"), result = $("delivery-status"), list = $("delivery-counts");
  if (check.disabled || $("meta-deliveries").hidden) return;
  const version = ++deliveryVersion;
  check.disabled = true;
  list.replaceChildren();
  $("delivery-notes").textContent = "";
  $("delivery-groups").replaceChildren();
  $("delivery-channels").replaceChildren();
  result.textContent = "Bitimlar va arizalar solishtirilmoqda.";
  try {
    const totals = await request("/meta-deliveries");
    if (version !== deliveryVersion) return;
    if (!validDeliveryTotals(totals)) throw new Error("Incomplete comparison");
    result.textContent = "Jurnaldagi " + totals.total + " ta arizadan " + totals.matched +
      " tasida bitim raqami va Meta maydonidagi ariza raqami mos. Nusxa " + time(totals.covered_until) +
      " gacha tekshirilgan. Bitta bitimga bir nechta ariza kelishi mumkin. Tafovut boʻlsa, qayta yuborishdan oldin asl arizani tekshiring.";
    $("delivery-notes").textContent = deliveryNotes(totals);
    renderDeliveryChannels(totals);
    for (const [key,label] of Object.entries(deliveryLabels)) {
      if (totals[key]) list.append(el("li", label + " · " + totals[key]));
    }
    if (totals.shared_targets) list.append(el("li", "Bir nechta ariza bogʻlangan bitimlar · " + totals.shared_targets));
  } catch (error) {
    if (version !== deliveryVersion) return;
    if ([401,403].includes(error.status)) return resetDeliveryReview({});
    result.textContent = "Jurnalni solishtirib boʻlmadi. Nusxa yangilangach yana tekshiring.";
  } finally {
    if (version === deliveryVersion) check.disabled = false;
  }
};
