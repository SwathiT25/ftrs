// The fetch used by the share.geolibre.app client: project upload
// (`share-geoint.ts`) and the gallery reads (`share-gallery.ts`).
//
// Always the WebView's browser `fetch`.

/**
 * The active share fetch. Callers read it lazily through {@link getShareFetch}.
 */
let shareFetch: typeof globalThis.fetch = (input, init) => fetch(input, init);

/** The fetch the share client should use. */
export function getShareFetch(): typeof globalThis.fetch {
  return shareFetch;
}

/** Override the share fetch. Exposed for tests. */
export function setShareFetch(fetchImpl: typeof globalThis.fetch): void {
  shareFetch = fetchImpl;
}

/** Restore the default browser `fetch` (used to reset state between tests). */
export function resetShareFetch(): void {
  shareFetch = (input, init) => fetch(input, init);
}
