import { isLogin } from "./rules";

/** One line of the "add several people" box. */
export interface BulkLine { n: number; login: string; name: string; problem?: string }


/** Lines like `asha.k, Asha Kumar` (or tab / semicolon separated), blank lines skipped, duplicates flagged. */
export function parseBulkUsers(text: string): BulkLine[] {
  const seen = new Set<string>();
  const out: BulkLine[] = [];
  text.split(/\r?\n/).forEach((raw, i) => {
    const line = raw.trim();
    if (!line) return;
    const [first, ...rest] = line.split(/[,\t;]/);
    const login = first.trim().toLowerCase(), name = rest.join(" ").trim();
    let problem: string | undefined;
    if (!isLogin(login)) problem = `"${first.trim().slice(0, 40)}" is not a valid username or e-mail (3–64 letters, digits, dots, dashes or underscores)`;
    else if (seen.has(login)) problem = `${login} is listed twice`;
    seen.add(login);
    out.push({ n: i + 1, login, name, problem });
  });
  return out;
}
