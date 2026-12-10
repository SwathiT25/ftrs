// Keep drawing the last payload while the next one loads, but only for the same scope.
//
// A zoom or a pan changes the map URL, and useS2Resource reports `data: null` for any key it has not finished loading.
// The map was fed that null, so every zoom wiped the grid and left it blank until the new response landed. The viewport
// is not what makes old cells wrong -- the filters are -- so the previous payload stays on screen only while `scope`
// (every non-viewport parameter) is unchanged. A new day, country or colour mode still shows nothing until it arrives.
//
// `held` is the previous { scope, data } pair; returns the pair to hold next and the payload to draw.
export function keepWhileLoading(held, data, scope) {
  if (data) return { held: { scope, data }, shown: data }
  if (held && held.scope === scope) return { held, shown: held.data }
  return { held: null, shown: null }
}
