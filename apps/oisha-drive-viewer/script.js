(function (factory) {
  if (typeof define === "function" && define.amd) define(["jquery"], factory);
  else if (typeof module === "object") module.exports = factory();
})(function () {
  "use strict";
  const mark = "oisha-drive-view";
  const idFrom = url => {
    const match = /^https:\/\/drive\.google\.com\/file\/d\/([\w-]{16,128})\/view(?:[?#][^\s]*)?$/.exec(url);
    return match && match[1];
  };
  function element(tag, label, style) {
    const node = document.createElement(tag);
    node.textContent = label;
    node.style.cssText = style;
    if (tag === "button") node.type = "button";
    return node;
  }
  function Viewer() {
    let observer, timer, modal, active, currentUrl;
    const btn = "font:600 13px/20px Arial,sans-serif;cursor:pointer;padding:5px 12px;border:0;border-radius:7px;color:#fff;background:#155c55;white-space:nowrap;";
    function close() {
      if (modal) {
        modal.remove();
        modal = null;
        active = null;
      }
    }
    function links() {
      return Array.from(document.querySelectorAll('a[href^="https://drive.google.com/file/d/"]'))
        .filter(a => !a.closest("dialog") && idFrom(a.href) && a.getClientRects().length);
    }
    function show(anchor) {
      const id = idFrom(anchor.href);
      if (!id || !anchor.isConnected) return;
      close();
      active = anchor;
      currentUrl = location.href;
      const list = links();
      const n = list.indexOf(anchor);
      const note = anchor.closest(".feed-note__body") || anchor.parentElement;
      const type = /Google Drive\s*\|\s*([a-z0-9]{2,8})\s*\|/i.exec(note.innerText);
      const label = (type ? type[1].toUpperCase() : "Fayl") + (n >= 0 ? "  ·  " + (n + 1) + " / " + list.length : "");
      const box = element("dialog", "", "position:fixed;inset:0;margin:auto;padding:0;border:0;border-radius:14px;width:min(1060px,94vw);height:88vh;max-height:94vh;background:#17222e;color:white;box-shadow:0 20px 90px #0008;overflow:hidden;font:14px Arial,sans-serif");
      modal = box;
      box.setAttribute("aria-label", "Drive fayllari");
      const bar = element("div", "", "display:flex;align-items:center;gap:8px;background:#fff;color:#142f35;padding:12px;flex-wrap:wrap");
      bar.append(element("strong", label, "margin-right:auto;font:600 15px Arial,sans-serif"));
      function action(title, fn) {
        const button = element("button", title, btn);
        button.addEventListener("click", fn);
        bar.append(button);
      }
      if (n > 0) action("← Oldingi", () => show(list[n - 1]));
      if (n >= 0 && n + 1 < list.length) action("Keyingi →", () => show(list[n + 1]));
      const base = "https://drive.google.com/file/d/" + id;
      const open = element("a", "Drive’da ochish ↗", btn + "background:#eaf3f2;color:#11514a;text-decoration:none");
      open.href = base + "/view";
      open.target = "_blank";
      open.rel = "noopener noreferrer";
      bar.append(open);
      action("Yopish ×", close);
      const frame = element("iframe", "", "border:0;width:100%;flex:1;min-height:0;display:block;background:#202124");
      frame.title = "Google Drive — " + label;
      frame.referrerPolicy = "no-referrer";
      frame.allowFullscreen = true;
      frame.src = base + "/preview";
      const foot = element("div", "Fayl ochilmasa, Drive’da ruxsat berilgan hisobni tanlang.", "padding:9px 14px;color:#e2e8ed;font:13px Arial,sans-serif");
      const inner = element("div", "", "display:flex;flex-direction:column;height:100%");
      inner.append(bar, frame, foot);
      box.append(inner);
      box.addEventListener("cancel", close);
      document.body.append(box);
      box.showModal();
    }
    function scan() {
      if (active && (!active.isConnected || currentUrl !== location.href)) close();
      document.querySelectorAll("." + mark).forEach(b => {
        if (!b.previousElementSibling || idFrom(b.previousElementSibling.href) !== b.dataset.drive) b.remove();
      });
      links().forEach(a => {
        if (a.nextElementSibling && a.nextElementSibling.classList.contains(mark)) return;
        const b = element("button", "Koʻrish", btn + "display:inline-flex;margin:4px 7px;vertical-align:middle");
        b.className = mark;
        b.dataset.drive = idFrom(a.href);
        b.addEventListener("click", e => { e.preventDefault(); e.stopPropagation(); show(a); });
        a.after(b);
      });
    }
    function schedule() {
      if (!timer) timer = setTimeout(() => { timer = null; scan(); }, 250);
    }
    function start() {
      if (!observer) {
        observer = new MutationObserver(schedule);
        observer.observe(document.body, {subtree:true,childList:true,attributes:true,attributeFilter:["href"]});
        window.addEventListener("popstate", close);
      }
      schedule();
      return true;
    }
    this.callbacks = {
      init: start, render: start, bind_actions: start, settings: () => true, onSave: () => true,
      destroy: function () {
        if (observer) observer.disconnect();
        observer = null;
        clearTimeout(timer);
        timer = null;
        window.removeEventListener("popstate", close);
        close();
        document.querySelectorAll("." + mark).forEach(b => b.remove());
        return true;
      }
    };
    return this;
  }
  Viewer.idFrom = idFrom;
  return Viewer;
});
