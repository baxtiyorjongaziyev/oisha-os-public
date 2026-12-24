/* Oisha-OS Sales Quality Controller & Agentic Sales Chat (DOM-safe, <=400 lines) */
(function () {
  "use strict";

  var state = { days: 30, sortBy: "natija", selectedManager: "", chatHistory: [] };
  var mediaRecorder = null;
  var audioChunks = [];

  function $(sel) { return document.querySelector(sel); }
  function R() { return window.OishaSalesRender; }

  function switchMainView(viewId) {
    document.querySelectorAll(".view-pane").forEach(function (p) {
      p.classList.toggle("active", p.id === viewId);
    });
    document.querySelectorAll("[data-view-btn]").forEach(function (b) {
      b.classList.toggle("active", b.getAttribute("data-view-btn") === viewId);
    });
  }

  function updateCsvHref() {
    var link = $("#csvExportBtn");
    if (!link) return;
    link.setAttribute(
      "href",
      "/api/sales-quality/leaderboard.csv?days=" + encodeURIComponent(state.days) +
      "&sort_by=" + encodeURIComponent(state.sortBy)
    );
  }

  function loadOverviewAndCards() {
    var baseUrl = document.body.getAttribute("data-conversion-endpoint") || "/api/sales-quality/conversion-overview";
    fetch(baseUrl + "?days=" + encodeURIComponent(state.days), { credentials: "same-origin" })
      .then(function (res) {
        if (res.ok) {
          return res.json().then(function (data) {
            R().renderOverviewKpis($("#overviewApp"), data);
          });
        }
        R().renderOverviewKpis($("#overviewApp"), null);
      })
      .catch(function () {
        R().renderOverviewKpis($("#overviewApp"), null);
      });

    fetch("/api/sales-quality/manager-cards", { credentials: "same-origin" })
      .then(function (cRes) {
        if (cRes.ok) {
          return cRes.json().then(function (cData) {
            R().renderManagerCards($("#mgrCardsApp"), cData);
          });
        }
        R().renderManagerCards($("#mgrCardsApp"), null);
      })
      .catch(function () {
        R().renderManagerCards($("#mgrCardsApp"), null);
      });
  }

  function loadLeaderboard() {
    updateCsvHref();
    var url = "/api/sales-quality/leaderboard?days=" + encodeURIComponent(state.days) +
      "&sort_by=" + encodeURIComponent(state.sortBy);
    fetch(url, { credentials: "same-origin" })
      .then(function (res) {
        if (res.ok) return res.json();
        return null;
      })
      .then(function (payload) {
        R().renderLeaderboard($("#leaderboardApp"), $("#leaderboardMeta"), payload, function (mgrName) {
          state.selectedManager = mgrName;
          loadChecklist(mgrName);
        });
      })
      .catch(function () {
        R().renderLeaderboard($("#leaderboardApp"), $("#leaderboardMeta"), null, function () {});
      });
  }

  function loadChecklist(mgrName) {
    var q = "/api/sales-quality/checklist?days=" + encodeURIComponent(state.days);
    if (mgrName) q += "&manager_name=" + encodeURIComponent(mgrName);
    fetch(q, { credentials: "same-origin" })
      .then(function (res) {
        if (res.ok) return res.json();
        return null;
      })
      .then(function (data) {
        R().renderChecklist($("#checklistApp"), $("#checklistTitle"), data);
      })
      .catch(function () {
        R().renderChecklist($("#checklistApp"), $("#checklistTitle"), null);
      });
  }

  function appendChatReply(questionText, reply) {
    var stream = $("#chatStream");
    if (!stream) return;
    var el = R().el;
    stream.appendChild(el("div", "chat-user", questionText));

    var card = el("div", "chat-assistant");
    if (reply && Array.isArray(reply.actions) && reply.actions.length) {
      var details = el("details", "chat-actions");
      details.appendChild(el("summary", "", reply.actions.length + " ta amal bajarildi"));
      var ul = el("ul", "chat-actions-list");
      reply.actions.forEach(function (act) {
        ul.appendChild(el("li", "", act.label + " (" + act.records + ")"));
      });
      details.appendChild(ul);
      card.appendChild(details);
    }

    String((reply && reply.answer) || "Javob olinmadi.").split("\n").forEach(function (line) {
      var trimmed = line.trim();
      if (trimmed) card.appendChild(el("p", "chat-line", trimmed.replace(/\*\*/g, "")));
    });
    stream.appendChild(card);
    stream.scrollTop = stream.scrollHeight;
  }

  function sendChatQuestion(prefilled) {
    var input = $("#chatQuestionInput");
    var q = (prefilled || (input ? input.value : "")).trim();
    if (!q) return;
    if (input && !prefilled) input.value = "";
    var statusEl = $("#chatStatus");
    if (statusEl) statusEl.textContent = "Oisha AI bazadan tekshirmoqda...";

    fetch("/api/sales-quality/chat", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question: q, days: state.days, history: state.chatHistory })
    })
      .then(function (res) {
        return res.json().then(function (data) {
          if (!res.ok) {
            appendChatReply(q, { answer: "Xatolik: " + (data.reason || data.error || res.status), actions: [] });
          } else {
            appendChatReply(q, data);
            state.chatHistory.push({ role: "user", content: q });
            state.chatHistory.push({ role: "assistant", content: data.answer || "", focus_manager: data.focus_manager || "" });
            if (state.chatHistory.length > 8) state.chatHistory = state.chatHistory.slice(-8);
          }
        });
      })
      .catch(function (err) {
        appendChatReply(q, { answer: "Ulanish xatosi: " + err.message, actions: [] });
      })
      .finally(function () {
        if (statusEl) statusEl.textContent = "";
      });
  }

  function submitRecordedBlob(blob, statusEl) {
    var reader = new FileReader();
    reader.onloadend = function () {
      var raw = String(reader.result || "");
      var b64 = raw.indexOf(",") >= 0 ? raw.split(",")[1] : raw;
      if (statusEl) statusEl.textContent = "Ovoz tahlil qilinmoqda...";
      fetch("/api/sales-quality/chat/voice", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          audio_base64: b64,
          mime_type: blob.type || "audio/webm",
          days: state.days,
          history: state.chatHistory
        })
      })
        .then(function (res) {
          return res.json().then(function (data) {
            if (res.ok) {
              appendChatReply("🎙️ " + (data.transcript || "Ovozli savol"), data);
              if (statusEl) statusEl.textContent = "";
            } else if (statusEl) {
              statusEl.textContent = data.reason || data.error || "Ovoz aniqlanmadi";
            }
          });
        })
        .catch(function () {
          if (statusEl) statusEl.textContent = "Ovoz yuborishda xatolik.";
        });
    };
    reader.readAsDataURL(blob);
  }

  function toggleVoiceRecording() {
    var btn = $("#chatMicBtn");
    var statusEl = $("#chatStatus");
    if (mediaRecorder && mediaRecorder.state === "recording") {
      mediaRecorder.stop();
      return;
    }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      if (statusEl) statusEl.textContent = "Brauzerda mikrofon ruxsati mavjud emas.";
      return;
    }
    navigator.mediaDevices.getUserMedia({ audio: true })
      .then(function (stream) {
        audioChunks = [];
        mediaRecorder = new MediaRecorder(stream);
        if (btn) btn.classList.add("recording");
        if (statusEl) statusEl.textContent = "Yozilmoqda... Tugatish uchun mikrofonni qayta bosing.";
        mediaRecorder.ondataavailable = function (ev) { if (ev.data.size > 0) audioChunks.push(ev.data); };
        mediaRecorder.onstop = function () {
          if (btn) btn.classList.remove("recording");
          stream.getTracks().forEach(function (t) { t.stop(); });
          submitRecordedBlob(new Blob(audioChunks, { type: mediaRecorder.mimeType || "audio/webm" }), statusEl);
        };
        mediaRecorder.start();
      })
      .catch(function () {
        if (statusEl) statusEl.textContent = "Mikrofonga ruxsat berilmadi.";
      });
  }

  function refreshAll() {
    loadOverviewAndCards();
    loadLeaderboard();
    loadChecklist(state.selectedManager);
  }

  window.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("[data-view-btn]").forEach(function (btn) {
      btn.addEventListener("click", function () { switchMainView(btn.getAttribute("data-view-btn")); });
    });
    document.querySelectorAll("[data-sort-btn]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        state.sortBy = btn.getAttribute("data-sort-btn") || "natija";
        document.querySelectorAll("[data-sort-btn]").forEach(function (b) { b.classList.toggle("active", b === btn); });
        loadLeaderboard();
      });
    });
    var daysSel = $("#daysSelect");
    if (daysSel) daysSel.addEventListener("change", function () { state.days = Number(daysSel.value) || 30; refreshAll(); });
    var teamChkBtn = $("#resetTeamChecklistBtn");
    if (teamChkBtn) teamChkBtn.addEventListener("click", function () { state.selectedManager = ""; loadChecklist(""); });
    var sendBtn = $("#chatSendBtn");
    if (sendBtn) sendBtn.addEventListener("click", function () { sendChatQuestion(); });
    var input = $("#chatQuestionInput");
    if (input) input.addEventListener("keydown", function (ev) { if (ev.key === "Enter" && !ev.shiftKey) { ev.preventDefault(); sendChatQuestion(); } });
    var newChatBtn = $("#newChatBtn");
    if (newChatBtn) newChatBtn.addEventListener("click", function () { state.chatHistory = []; R().clearNode($("#chatStream")); });
    var micBtn = $("#chatMicBtn");
    if (micBtn) micBtn.addEventListener("click", function () { toggleVoiceRecording(); });
    document.querySelectorAll("[data-prompt-chip]").forEach(function (chip) {
      chip.addEventListener("click", function () { switchMainView("view-chat"); sendChatQuestion(chip.getAttribute("data-prompt-chip")); });
    });
    if (window.location.pathname.indexOf("sales-chat") !== -1 || window.location.hash === "#chat") switchMainView("view-chat");
    refreshAll();
    setInterval(refreshAll, 60 * 60 * 1000);
  });
})();
