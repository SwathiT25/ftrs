/**
 * Optional File System Access API integration so a lone image (e.g. a `.png`)
 * dropped or picked without its `.pgw`/world-file sidecar can still be
 * auto-georeferenced, by looking the sidecar up in a folder the user has
 * granted read access to — instead of requiring the world file to be
 * dropped/selected alongside the image every single time.
 *
 * Only available in browsers implementing `window.showDirectoryPicker`
 * (Chromium-based). In Firefox/Safari this degrades to nothing usable here —
 * callers fall back to today's "select/drop both files together" behavior
 * and should surface a clear message instead of silently doing nothing (see
 * `loadDroppedWorldFileOverlays`'s `unresolvedImages` return value).
 *
 * The granted `FileSystemDirectoryHandle` is kept in memory only, for this
 * tab session — it does not survive a reload. Persisting a handle across
 * sessions needs IndexedDB plus a `queryPermission`/`requestPermission`
 * re-grant dance on every load, which is more than this feature needs: one
 * grant per session is enough to cover "add several images from the same
 * mission folder" without repeating the multi-select dance for each one.
 */

/** The subset of `FileSystemDirectoryHandle` this module uses — a local
 * interface, not a `declare global` augmentation, so it can't collide with
 * `zarr-directory-picker.ts`'s own (differently-shaped) local extension of
 * the same still-experimental browser API. */
interface DirectoryHandle {
  readonly name: string;
  getFileHandle(name: string): Promise<{ getFile(): Promise<Blob> }>;
}

interface DirectoryPickerWindow extends Window {
  showDirectoryPicker?: (options?: {
    id?: string;
    mode?: "read" | "readwrite";
  }) => Promise<DirectoryHandle>;
}

let grantedDirectory: DirectoryHandle | null = null;

/** Whether this browser can grant folder access at all (Chromium only). */
export function isWorldFileFolderAccessSupported(): boolean {
  return typeof (window as DirectoryPickerWindow).showDirectoryPicker === "function";
}

/** Whether a folder has already been granted this session. */
export function hasGrantedWorldFileFolder(): boolean {
  return grantedDirectory !== null;
}

/** The granted folder's name, for status messages ("Looking in <name>/"). */
export function grantedWorldFileFolderName(): string | null {
  return grantedDirectory?.name ?? null;
}

/**
 * Ask the user to grant read access to the folder their imagery lives in.
 * Returns false (not an error) when unsupported, cancelled, or denied — the
 * caller should fall back to requiring the world file be selected/dropped
 * alongside the image.
 */
export async function grantWorldFileFolderAccess(): Promise<boolean> {
  const picker = (window as DirectoryPickerWindow).showDirectoryPicker;
  if (!picker) return false;
  try {
    grantedDirectory = await picker({ id: "geoint-world-file-folder", mode: "read" });
    return true;
  } catch {
    // AbortError (user cancelled the picker) or a permission denial — both
    // are a normal "no thanks", not a failure worth logging.
    return false;
  }
}

/** Drop the in-memory grant (e.g. if the user picks "wrong folder, retry"). */
export function clearGrantedWorldFileFolder(): void {
  grantedDirectory = null;
}

/**
 * Look for `<baseName>.<ext>` (case-insensitively) inside the granted
 * folder, trying each of `candidateExtensions` in order. Returns the
 * matching file's text content, or null if no folder is granted, or none of
 * the candidates exist there.
 */
export async function findWorldFileInGrantedFolder(
  baseName: string,
  candidateExtensions: string[],
): Promise<string | null> {
  if (!grantedDirectory) return null;
  const tried = new Set<string>();
  for (const ext of candidateExtensions) {
    for (const casing of [ext.toLowerCase(), ext.toUpperCase()]) {
      const name = `${baseName}.${casing}`;
      if (tried.has(name)) continue;
      tried.add(name);
      try {
        const handle = await grantedDirectory.getFileHandle(name);
        const file = await handle.getFile();
        return await file.text();
      } catch {
        // Not present under this exact name/casing — try the next candidate.
      }
    }
  }
  return null;
}
