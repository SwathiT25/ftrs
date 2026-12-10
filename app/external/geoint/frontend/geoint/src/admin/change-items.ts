/** Client for the one keyword-tagged change store (results, fixes, downloads and quotas). */

export interface ChangeItem {
  item_id: string;
  keyword: string;
  owner: string | null;
  location_id: number | null;
  location_name: string | null;
  title: string;
  summary: string;
  parent_item_id: string | null;
  payload_json: string | null;
  created_at: string;
}

export interface ChangeItemPage {
  total: number;
  items: ChangeItem[];
}

export interface DownloadQuota {
  scope_key: string;
  daily_limit: number;
}

export interface QuotaBucket {
  used: number;
  limit: number;
  remaining: number;
}

export interface MyQuota {
  date: string;
  user: QuotaBucket;
  global: QuotaBucket;
}

export interface DownloadQuotas {
  limits: DownloadQuota[];
  usage: { date: string; user: number; global: number };
  usage_by_scope: Record<string, number>;
  self?: MyQuota;
}

async function json<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, { credentials: "same-origin", cache: "no-store", ...init });
  if (!response.ok) {
    const body = await response.json().catch(() => null) as { detail?: unknown } | null;
    const detail = body?.detail;
    const message = typeof detail === "string" ? detail : detail && typeof detail === "object" && "message" in detail ? String(detail.message) : `Request failed (${response.status})`;
    throw new Error(message);
  }
  return response.json() as Promise<T>;
}

export function listChangeItems(params: { keyword?: string; owner?: string; limit?: number } = {}): Promise<ChangeItemPage> {
  const query = new URLSearchParams({ limit: String(params.limit ?? 100) });
  if (params.keyword) query.set("keyword", params.keyword);
  if (params.owner) query.set("owner", params.owner);
  return json<ChangeItemPage>(`/fortress/change-items?${query}`);
}

export function getMyQuota(): Promise<MyQuota> {
  return json<MyQuota>("/fortress/change-items/quota");
}

export function listDownloadQuotas(): Promise<DownloadQuotas> {
  return json<DownloadQuotas>("/fortress/change-items/quotas");
}

export function setDownloadQuota(scopeKey: string, dailyLimit: number): Promise<{ scope_key: string; daily_limit: number }> {
  return json("/fortress/change-items/quotas", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ scope_key: scopeKey, daily_limit: dailyLimit }),
  });
}

/** A person's download link, the same one the chatbot can hand out. */
export function changeItemDownloadUrl(itemId: string): string {
  return `/fortress/change-items/${encodeURIComponent(itemId)}/download`;
}
