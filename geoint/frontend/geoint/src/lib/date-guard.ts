import { formatDatesInText } from "./date-format";

/**
 * The last line of defence for "dates read dd-mm-yyyy everywhere": whatever text reaches the page (a server message, a chat answer, a
 * third-party widget), any date in it that is not already dd-mm-yyyy is rewritten. Code editors and text fields are left
 * alone, so a typed SQL query or a stored value is never changed behind the user's back.
 */
const SKIP = "script,style,textarea,input,select,code,pre,[contenteditable=true],.monaco-editor,.cm-editor,[data-keep-iso]";
const ATTRS = ["title", "aria-label", "placeholder", "alt"] as const;
const QUICK = /\d{4}-\d{2}-\d{2}|0?\d{1,2}[-/.]0?\d{1,2}[-/.]\d{4}|(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2}|\d{1,2}(st|nd|rd|th)?\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)/i;

function fixText(node: Text): void {
  const value = node.data;
  if (value.length < 8 || !QUICK.test(value)) return;
  const parent = node.parentElement;
  if (!parent || parent.closest(SKIP)) return;
  const next = formatDatesInText(value);
  if (next !== value) node.data = next;
}

function fixElement(el: Element): void {
  if (el.closest(SKIP)) return;
  for (const name of ATTRS) {
    const v = el.getAttribute(name);
    if (v && QUICK.test(v)) { const next = formatDatesInText(v); if (next !== v) el.setAttribute(name, next); }
  }
}

function walk(root: Node): void {
  if (root.nodeType === Node.TEXT_NODE) { fixText(root as Text); return; }
  if (root.nodeType !== Node.ELEMENT_NODE) return;
  const el = root as Element;
  if (el.closest(SKIP)) return;
  fixElement(el);
  const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT);
  let n: Node | null;
  while ((n = w.nextNode())) {
    if (n.nodeType === Node.TEXT_NODE) fixText(n as Text);
    else fixElement(n as Element);
  }
}

let installed = false;

/** Start watching the page. Safe to call more than once. */
export function installDateGuard(root: HTMLElement = document.body): void {
  if (installed || typeof MutationObserver === "undefined") return;
  installed = true;
  const pending = new Set<Node>();
  let scheduled = false;
  const flush = () => {
    scheduled = false;
    for (const n of pending) if (n.isConnected) walk(n);
    pending.clear();
  };
  const queue = (n: Node) => {
    pending.add(n);
    if (!scheduled) { scheduled = true; requestAnimationFrame(flush); }
  };
  new MutationObserver((records) => {
    for (const r of records) {
      if (r.type === "childList") r.addedNodes.forEach(queue);
      else if (r.type === "characterData") queue(r.target);
      else if (r.type === "attributes") queue(r.target);
    }
  }).observe(root, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: [...ATTRS] });
  walk(root);
}
