/**
 * Copies `text` to the clipboard, working in both secure and insecure
 * contexts.
 *
 * `navigator.clipboard` (the modern async Clipboard API) is only exposed by
 * browsers in a "secure context" — HTTPS, or `localhost` — per spec. This
 * deployment (and any other reached over plain `http://<lan-ip>:<port>`, not
 * HTTPS and not localhost) is exactly the insecure case: `navigator.clipboard`
 * is `undefined` there, so calling `.writeText` on it throws
 * `TypeError: Cannot read properties of undefined (reading 'writeText')` —
 * every "Copy" button in the app that called it directly failed this way.
 *
 * Falls back to the legacy `document.execCommand("copy")` technique (a
 * temporary, off-screen, selected `<textarea>`) when the modern API isn't
 * available — deprecated, but still functional in every major browser, and
 * unlike the Clipboard API it isn't restricted to secure contexts.
 *
 * @returns Whether the copy actually succeeded, so callers can show
 * success/error feedback accordingly instead of assuming it always works.
 */
export async function copyTextToClipboard(text: string): Promise<boolean> {
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // Some browsers expose `navigator.clipboard` but still reject the call
      // (e.g. a denied permission) — fall through to the legacy path below
      // rather than giving up immediately.
    }
  }

  return legacyCopy(text);
}

/**
 * The `execCommand("copy")` route. Two things made it report success while copying nothing from a right-click menu: the menu's focus trap
 * pulls focus back out of a textarea appended to <body> (which drops the selection), and a copy with an empty selection has nothing to
 * put on the clipboard. So the textarea goes INSIDE the open menu/dialog (within its focus scope), and the text is also handed over
 * through the `copy` event, which works whatever the selection is. The result is checked, not assumed.
 */
function legacyCopy(text: string): boolean {
  const previousFocus = document.activeElement as HTMLElement | null;
  const host = previousFocus?.closest<HTMLElement>('[role="menu"],[role="dialog"],[data-radix-popper-content-wrapper]') ?? document.body;
  const textarea = document.createElement("textarea");
  textarea.value = text;
  textarea.style.position = "fixed";
  textarea.style.top = "0";
  textarea.style.left = "0";
  textarea.style.width = "1px";
  textarea.style.height = "1px";
  textarea.style.opacity = "0";
  textarea.setAttribute("aria-hidden", "true");
  host.appendChild(textarea);
  let delivered = false;
  const onCopy = (e: ClipboardEvent) => {
    if (!e.clipboardData) return;
    e.clipboardData.setData("text/plain", text);
    e.preventDefault();
    delivered = true;
  };
  document.addEventListener("copy", onCopy, true);
  try {
    textarea.focus({ preventScroll: true });
    textarea.select();
    textarea.setSelectionRange(0, textarea.value.length);
    // eslint-disable-next-line @typescript-eslint/no-deprecated -- deliberate fallback for insecure contexts (http://<lan-ip>).
    const ok = document.execCommand("copy");
    return ok && delivered ? true : ok;
  } catch {
    return false;
  } finally {
    document.removeEventListener("copy", onCopy, true);
    host.removeChild(textarea);
    previousFocus?.focus?.({ preventScroll: true });
  }
}
