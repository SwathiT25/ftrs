/** Which comparisons were started in THIS browser session, so the Processing history can show them first and keep them until the session ends (the tab is closed). The comparisons
 *  themselves live on the server for a few days; only their ids are remembered here, in sessionStorage. No React in here. */
const KEY = "geoint.cd.session.v1";
const MAX = 200;

function read(): string[] {
  try {
    const raw = window.sessionStorage.getItem(KEY);
    const list = raw ? JSON.parse(raw) : [];
    return Array.isArray(list) ? list.filter((x): x is string => typeof x === "string") : [];
  } catch { return []; }
}

/** Remember a comparison as part of this session (newest last). */
export function rememberComparison(id: string): void {
  try {
    const list = read().filter((x) => x !== id);
    list.push(id);
    window.sessionStorage.setItem(KEY, JSON.stringify(list.slice(-MAX)));
  } catch { /* storage blocked: the history then simply shows everything that is kept */ }
}
export const sessionComparisonIds = (): Set<string> => new Set(read());
export const inThisSession = (id: string): boolean => read().includes(id);
