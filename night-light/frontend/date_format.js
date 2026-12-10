/* Dates are shown as DD/MM/YYYY everywhere in the UI.
 *
 * The data, the API and the code keep using ISO (YYYY-MM-DD); only what a person reads changes.
 *  1. NLDate.dmy("2026-11-30") -> "30/11/2026" (use it when building text in code).
 *  2. A page-wide formatter rewrites any ISO date that appears in text or in a tooltip (title) as it is drawn,
 *     so labels, tables, popups, charts and dialogs all follow the same format. Logs and code blocks (<pre>, <code>),
 *     file names (2026-11-30.png) and anything marked data-no-date-format are left as they are.
 *  3. Date pickers (<input type="date">) get a DD/MM/YYYY text box in front of them; the native input stays the
 *     source of truth (ISO value, same events), so existing code that reads .value keeps working.
 */
(function () {
  "use strict";
  const pad = (n) => String(n).padStart(2, "0");
  // an ISO date, optionally with a time, not part of a longer token (file names, paths, ids)
  const ISO = /(?<![\w/.\-])(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?(?![\w/\-]|\.\w)/g;

  function convert(text) {
    if (!text || text.length < 10) return text;
    return text.replace(ISO, (m, y, mo, d, hh, mi, ss) => {
      if (+mo < 1 || +mo > 12 || +d < 1 || +d > 31) return m;
      return `${d}/${mo}/${y}` + (hh ? ` ${hh}:${mi}${ss ? ":" + ss : ""}` : "");
    });
  }
  function dmy(iso) {
    const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(iso || ""));
    return m ? `${m[3]}/${m[2]}/${m[1]}` : String(iso == null ? "" : iso);
  }
  function parseDmy(text) {                         // "5/1/2026", "05-01-2026", "05.01.2026" -> "2026-01-05" (or "" when it is not a real date)
    const m = /^\s*(\d{1,2})[\/\-.](\d{1,2})[\/\-.](\d{4})\s*$/.exec(String(text || ""));
    if (!m) return "";
    const d = +m[1], mo = +m[2], y = +m[3], t = new Date(Date.UTC(y, mo - 1, d));
    if (t.getUTCFullYear() !== y || t.getUTCMonth() !== mo - 1 || t.getUTCDate() !== d) return "";
    return `${y}-${pad(mo)}-${pad(d)}`;
  }
  window.NLDate = { dmy, convert, parseDmy };

  // ---- 2. page-wide text and tooltip formatter -------------------------------------------------------------------------------------------
  const SKIP = "script,style,textarea,pre,code,[data-no-date-format]";
  function fixTextNode(n) {
    const p = n.parentElement;
    if (!p || p.closest(SKIP)) return;
    const v = n.nodeValue, c = convert(v);
    if (c !== v) n.nodeValue = c;
  }
  function fixAttrs(el) {
    const t = el.getAttribute && el.getAttribute("title");
    if (t && !el.closest(SKIP)) { const c = convert(t); if (c !== t) el.setAttribute("title", c); }
  }
  function fixTree(root) {
    if (!root) return;
    if (root.nodeType === 3) { fixTextNode(root); return; }
    if (root.nodeType !== 1) return;
    if (root.closest && root.closest(SKIP)) return;
    fixAttrs(root);
    const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT);
    for (let n = w.nextNode(); n; n = w.nextNode()) {
      if (n.nodeType === 3) fixTextNode(n); else if (n.hasAttribute("title")) fixAttrs(n);
    }
  }
  function start() {
    fixTree(document.body);
    new MutationObserver((records) => {
      for (const r of records) {
        if (r.type === "characterData") fixTextNode(r.target);
        else if (r.type === "attributes") fixAttrs(r.target);
        else r.addedNodes.forEach(fixTree);
      }
    }).observe(document.body, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ["title"] });
    document.querySelectorAll('input[type="date"]').forEach(enhanceDateInput);
  }

  // ---- 3. date pickers: DD/MM/YYYY text box in front of the native (hidden) date input ---------------------------------------------------
  function enhanceDateInput(native) {
    if (native._nlDate) return;
    native._nlDate = true;
    const valueDesc = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value");
    const wrap = document.createElement("span");
    wrap.className = "nl-date-field";
    const text = document.createElement("input");
    text.type = "text";
    text.className = (native.className ? native.className + " " : "") + "nl-date-text";
    text.placeholder = "DD/MM/YYYY";
    text.inputMode = "numeric";
    text.maxLength = 10;
    text.autocomplete = "off";
    text.setAttribute("aria-label", native.getAttribute("aria-label") || native.id || "Date (DD/MM/YYYY)");
    const btn = document.createElement("button");
    btn.type = "button"; btn.className = "nl-date-btn"; btn.title = "Pick a date"; btn.setAttribute("aria-label", "Pick a date");
    btn.innerHTML = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="5" width="18" height="16" rx="2"/><path d="M16 3v4M8 3v4M3 11h18"/></svg>';
    native.parentNode.insertBefore(wrap, native);
    wrap.append(text, btn, native);
    native.classList.add("nl-date-native");
    native.tabIndex = -1;
    const show = () => { text.value = dmy(valueDesc.get.call(native)); text.classList.remove("is-invalid"); };
    Object.defineProperty(native, "value", {           // code that sets .value programmatically keeps the text box in step
      configurable: true,
      get() { return valueDesc.get.call(this); },
      set(v) { valueDesc.set.call(this, v); show(); },
    });
    const commit = () => {
      const iso = parseDmy(text.value);
      if (!iso) { if (text.value.trim() === "") { valueDesc.set.call(native, ""); native.dispatchEvent(new Event("change", { bubbles: true })); return; } text.classList.add("is-invalid"); return; }
      text.classList.remove("is-invalid");
      if (valueDesc.get.call(native) !== iso) {
        valueDesc.set.call(native, iso);
        native.dispatchEvent(new Event("input", { bubbles: true }));
        native.dispatchEvent(new Event("change", { bubbles: true }));
      }
      show();
    };
    text.addEventListener("input", () => {              // 05012026 -> 05/01/2026 while typing; 5/1/2026 typed with separators is left alone
      let v = text.value;
      if (!/^\d{1,2}([\/\-.]\d{1,2}([\/\-.]\d{0,4})?)?[\/\-.]?$/.test(v)) {
        const d = v.replace(/\D/g, "").slice(0, 8);
        v = d.length <= 2 ? d : d.length <= 4 ? d.slice(0, 2) + "/" + d.slice(2) : d.slice(0, 2) + "/" + d.slice(2, 4) + "/" + d.slice(4);
        text.value = v;
      }
      if (parseDmy(v)) commit(); else text.classList.toggle("is-invalid", v.length >= 10);
    });
    text.addEventListener("blur", () => { if (text.value.trim() === "" || parseDmy(text.value)) commit(); else show(); });
    text.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); commit(); } });
    native.addEventListener("change", show);
    btn.addEventListener("click", () => { try { native.showPicker(); } catch (_) { native.focus(); native.click(); } });
    show();
  }
  window.NLDate.enhanceDateInput = enhanceDateInput;

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start); else start();
})();
