"use strict";

const compareButton = document.getElementById("compare-requests");
const compareStatus = document.getElementById("compare-status");
let comparingPage = 0;

function clearComparison() {
  comparingPage++;
  if (compareStatus) compareStatus.textContent = "";
  for (const label of document.querySelectorAll("[data-overlap]")) {
    label.textContent = "";
    delete label.dataset.hit;
  }
}

function overlapText(row, seller) {
  if (row === null) return "Maʼlumot hali yetarli emas. Keyinroq qayta tekshiring.";
  if (!Number.isSafeInteger(row.contacts) || row.contacts < 0 ||
      !Number.isSafeInteger(row.open) || row.open < 0) {
    throw new Error("Incomplete comparison");
  }
  if (row.contacts || row.open) {
    return "Raqam mos keldi. " + row.contacts + " ta kontakt, " + row.open + " ta ochiq bitim.";
  }
  return seller ? "Sizga biriktirilgan ochiq bitimlarda raqam topilmadi." : "CRM nusxasida raqam topilmadi.";
}

async function comparePage() {
  if (compareButton.disabled) return;
  clearComparison();
  const attempt = comparingPage;
  compareButton.disabled = true;
  compareStatus.textContent = "Raqamlar solishtirilmoqda…";
  const data = compareButton.dataset;
  const params = {reference: data.check};
  for (const key of ["before", "related", "page"]) {
    if (data[key]) params[key] = Number(data[key]);
  }
  try {
    const result = await send("callbacks/compare", params);
    if (attempt !== comparingPage) return;
    const labels = document.querySelectorAll("[data-overlap]");
    if (!result.ok || !Array.isArray(result.body.rows) || result.body.rows.length !== labels.length ||
        typeof result.body.through !== "string") {
      throw new Error("Unconfirmed comparison");
    }
    const rows = result.body.rows;
    const texts = rows.map(row => overlapText(row, !!data.page));
    labels.forEach((label, i) => {
      label.textContent = texts[i];
      if (rows[i]?.contacts || rows[i]?.open) label.dataset.hit = "yes";
    });
    compareStatus.textContent = "CRM maʼlumotlari " + result.body.through + " gacha, Toshkent vaqti bilan.";
  } catch {
    if (attempt !== comparingPage) return;
    compareStatus.textContent = "Solishtirish natijasi nomaʼlum. Sahifani yangilab, qayta tekshiring.";
  } finally {
    if (attempt === comparingPage) compareButton.disabled = false;
  }
}

if (compareButton) compareButton.addEventListener("click", comparePage);

async function send(path, payload) {
  const response = await fetch("/api/crm/parallel/" + path, {
    method: "POST",
    credentials: "same-origin",
    cache: "no-store",
    redirect: "error",
    headers: {"X-Oisha-CRM": "1", "Content-Type": "application/json"},
    body: JSON.stringify(payload),
  });
  return {ok: response.ok, status: response.status, body: await response.json()};
}

document.addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-assign],button[data-revoke],button[data-outcome]");
  if (!button || button.disabled) return;
  const row = button.closest(".handoff");
  const select = row.querySelector("select");
  const status = row.querySelector('[role="status"]');
  const reporting = button.hasAttribute("data-outcome");
  const choice = button.hasAttribute("data-revoke") ? null : select.value;
  if (choice === "") {
    status.textContent = reporting ? "Natijani tanlang." : "Sotuvchini tanlang.";
    select.focus();
    return;
  }
  button.disabled = true;
  if (compareButton) {
    clearComparison();
    compareButton.disabled = true;
  }
  if (select) select.disabled = true;
  status.textContent = "Tekshirilmoqda…";
  const version = Number(reporting ? row.dataset.revision : row.dataset.version);
  const path = reporting ? "my-callbacks/outcome" : "callbacks/" + row.dataset.id + "/assignment";
  const payload = reporting
    ? {revision: version, reference: row.dataset.reference, outcome: choice}
    : {version, stamp: row.dataset.stamp, seller: choice};
  try {
    const response = await send(path, payload);
    const result = response.body;
    if (response.status === 409 && typeof result.detail === "string") {
      status.textContent = result.detail;
      return;
    }
    const confirmed = reporting
      ? result.saved === true && [version, version + 1].includes(result.revision)
      : result.assigned === (choice !== null) && result.version === version + 1;
    if (!response.ok || !confirmed) {
      throw new Error("Unconfirmed change");
    }
    location.reload();
  } catch {
    status.textContent = "Natija tasdiqlanmadi. Qayta urinishdan oldin sahifani yangilang.";
  }
});
