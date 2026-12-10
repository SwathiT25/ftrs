/**
 * Browser event bridge used when a dropped container dataset must be inspected
 * before it can be added. Keeping this outside the toolbar/source components
 * avoids prop drilling through the map shell.
 */
export const OPEN_QUICK_ADD_EVENT = "geoint:open-quick-add";

export interface OpenQuickAddDetail {
  files: File[];
}

export function openQuickAddForFiles(files: File[]): void {
  if (!files.length || typeof window === "undefined") return;
  window.dispatchEvent(
    new CustomEvent<OpenQuickAddDetail>(OPEN_QUICK_ADD_EVENT, {
      detail: { files },
    }),
  );
}
