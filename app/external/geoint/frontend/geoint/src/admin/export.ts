/** Small dependency-free Excel export used by admin tables.
 *
 * Excel opens this standards-compatible HTML workbook as an .xls file. Keeping
 * it in the shell lets customer pages export their visible records without
 * adding a heavy spreadsheet dependency or changing the database.
 */
export type ExportColumn<T> = { key: keyof T | string; label: string; value?: (row: T) => unknown };

const escape = (value: unknown): string => String(value ?? "")
  .replace(/&/g, "&amp;")
  .replace(/</g, "&lt;")
  .replace(/>/g, "&gt;")
  .replace(/"/g, "&quot;");

export function downloadExcel<T>(filename: string, columns: ExportColumn<T>[], rows: T[]): void {
  const head = columns.map((c) => `<th>${escape(c.label)}</th>`).join("");
  const body = rows.map((row) => {
    const record = row as unknown as Record<string, unknown>;
    return `<tr>${columns.map((c) => `<td>${escape(c.value ? c.value(row) : record[String(c.key)])}</td>`).join("")}</tr>`;
  }).join("");
  const html = `<!doctype html><html><head><meta charset="utf-8"></head><body><table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></body></html>`;
  const blob = new Blob(["\ufeff", html], { type: "application/vnd.ms-excel" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename.endsWith(".xls") ? filename : `${filename}.xls`;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}
