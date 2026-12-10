/**
 * Typed client for a module's access domain (login, sessions, admin API).
 *
 * - CSRF: unsafe requests carry `X-GeoInt-CSRF` (the per-session value from the session manifest).
 * - Step-up: a 401 `step_up_required` pauses the call, asks the UI to re-verify the user (password),
 *   then retries once. The UI registers the prompt with {@link setStepUpHandler}.
 * - 401 `authentication_required` on any call tells the gate the session ended ({@link setUnauthenticatedHandler}).
 */
import type {
  AdminRole,
  AdminScope,
  AdminSession,
  AdminUser,
  AuditPage,
  AuditQuery,
  CreateUserResult,
  CustomerDiscovery,
  CustomerRegistry,
  LoginResponse,
  OwnSession,
  PermissionInfo,
  RegionGroup,
  RegionGroupSummary,
  RegionInfo,
  RoleRequest,
  SnsfLink,
  SecurityInfo,
  SessionInfo,
  SystemInfo,
  UserList,
  UserRegions,
} from "./types";

export class AccessApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly extra: Record<string, unknown>;

  constructor(status: number, code: string, message: string, extra: Record<string, unknown> = {}) {
    super(message || code);
    this.name = "AccessApiError";
    this.status = status;
    this.code = code;
    this.extra = extra;
  }

  get retryAfterSeconds(): number | null {
    const v = this.extra.retry_after;
    return typeof v === "number" ? v : null;
  }
}

import { getFrameToken, newFrameBindHash } from "./frame-session";

let prefix = "/fortress/access";
let csrf: string | null = null;
let stepUpHandler: (() => Promise<boolean>) | null = null;
let unauthenticatedHandler: (() => void) | null = null;

/** The module's access route prefix (from `GET /sidecar/customer`). */
export function configureAccessApi(options: { prefix: string }): void {
  prefix = options.prefix.replace(/\/+$/, "");
}

export function setCsrfToken(token: string | null): void {
  csrf = token;
}

export function getCsrfToken(): string | null {
  return csrf;
}

export function setStepUpHandler(handler: (() => Promise<boolean>) | null): void {
  stepUpHandler = handler;
}

export function setUnauthenticatedHandler(handler: (() => void) | null): void {
  unauthenticatedHandler = handler;
}

const UNSAFE = new Set(["POST", "PUT", "PATCH", "DELETE"]);

interface RequestOptions {
  body?: unknown;
  query?: Record<string, string | number | boolean | undefined | null>;
  /** Do not treat 401 as "session ended" (used by login/session probes). */
  anonymous?: boolean;
  signal?: AbortSignal;
}

function buildUrl(path: string, query?: RequestOptions["query"]): string {
  const url = `${prefix}${path}`;
  if (!query) return url;
  const params = new URLSearchParams();
  for (const [k, v] of Object.entries(query)) {
    if (v !== undefined && v !== null && v !== "") params.set(k, String(v));
  }
  const qs = params.toString();
  return qs ? `${url}?${qs}` : url;
}

async function parseError(res: Response): Promise<AccessApiError> {
  let body: Record<string, unknown> = {};
  try {
    body = (await res.json()) as Record<string, unknown>;
  } catch {
    /* non-JSON error body */
  }
  const code = typeof body.detail === "string" ? body.detail : `http_${res.status}`;
  const message = typeof body.message === "string" ? body.message : typeof body.detail === "string" ? body.detail : res.statusText;
  const { detail: _d, message: _m, ...extra } = body;
  const retry = res.headers.get("Retry-After");
  if (retry && /^\d+$/.test(retry)) extra.retry_after = Number(retry);
  return new AccessApiError(res.status, code, message, extra);
}

async function raw(method: string, path: string, opts: RequestOptions): Promise<Response> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (opts.body !== undefined) headers["Content-Type"] = "application/json";
  if (UNSAFE.has(method) && csrf) headers["X-GeoInt-CSRF"] = csrf;
  const held = getFrameToken();
  if (held) headers["X-GeoInt-Session"] = held;
  return fetch(buildUrl(path, opts.query), {
    method,
    headers,
    body: opts.body === undefined ? undefined : JSON.stringify(opts.body),
    credentials: "same-origin",
    cache: "no-store",
    signal: opts.signal,
  });
}

async function request<T>(method: string, path: string, opts: RequestOptions = {}): Promise<T> {
  let res = await raw(method, path, opts);
  if (res.status === 401 && !opts.anonymous) {
    const err = await parseError(res.clone());
    if (err.code === "step_up_required" && stepUpHandler) {
      const ok = await stepUpHandler();
      if (!ok) throw err;
      res = await raw(method, path, opts);
    } else if (err.code === "authentication_required") {
      unauthenticatedHandler?.();
      throw err;
    }
  }
  if (!res.ok) throw await parseError(res);
  if (res.status === 204) return undefined as T;
  const ct = res.headers.get("content-type") ?? "";
  return (ct.includes("json") ? await res.json() : await res.text()) as T;
}

const get = <T>(path: string, query?: RequestOptions["query"]) => request<T>("GET", path, { query });
const post = <T>(path: string, body?: unknown, opts: RequestOptions = {}) => request<T>("POST", path, { ...opts, body: body ?? {} });
const put = <T>(path: string, body: unknown) => request<T>("PUT", path, { body });
const patch = <T>(path: string, body: unknown) => request<T>("PATCH", path, { body });
const del = <T>(path: string) => request<T>("DELETE", path);

/** Identity-free module discovery. Not under the module prefix: it is a GeoInt core route (prefer `getCustomerDiscovery()`). */
export async function fetchCustomerDiscovery(signal?: AbortSignal): Promise<CustomerDiscovery> {
  const res = await fetch("/sidecar/customer", { credentials: "same-origin", cache: "no-store", signal, headers: { Accept: "application/json" } });
  if (!res.ok) throw await parseError(res);
  return (await res.json()) as CustomerDiscovery;
}

/** Every customer module registered with this GeoInt; identity-free, like discovery. */
export async function fetchCustomerRegistry(signal?: AbortSignal): Promise<CustomerRegistry> {
  const res = await fetch("/sidecar/customers", { credentials: "same-origin", cache: "no-store", signal, headers: { Accept: "application/json" } });
  if (!res.ok) throw await parseError(res);
  return (await res.json()) as CustomerRegistry;
}

export const accessApi = {
  // ---- identity
  session: () => request<SessionInfo>("GET", "/session", { anonymous: true }),
  login: (email: string, password: string) => post<LoginResponse>("/login", { email, password }, { anonymous: true }),
  /** Production sign-in: a full-page visit that sends the browser to SNSF and back. */
  ssoStartUrl: (snsf?: string) => {
    if (!snsf) return `${prefix}/sso/start`;
    // Framed by an SNSF: the attempt is bound to a secret this page keeps (no cookie is needed, see frame-session.ts).
    let framed = false;
    try { framed = window.self !== window.top; } catch { framed = true; }
    const bind = framed ? newFrameBindHash() : null;
    return `${prefix}/sso/start?snsf=${encodeURIComponent(snsf)}${bind ? `&bind=${bind}` : ""}`;
  },
  /** Finish a bound sign-in: the SNSF code + state from the URL, with the secret kept here. */
  ssoComplete: (code: string, state: string, bind: string) =>
    post<LoginResponse & { session_token?: string }>("/sso/complete", { code, state, bind }, { anonymous: true }),
  ssoLogin: (username: string, password: string) => post<LoginResponse>("/sso/login", { username, password }, { anonymous: true }),
  logout: () => post<{ status: string }>("/logout"),
  changePassword: (current_password: string, new_password: string) => post<{ status: string }>("/change-password", { current_password, new_password }),
  acceptInvite: (token: string, password: string) => post<{ status: string; email: string }>("/invite/accept", { token, password }, { anonymous: true }),
  requestReset: (email: string) => post<{ status: string }>("/reset/request", { email }, { anonymous: true }),
  confirmReset: (token: string, password: string) => post<{ status: string; email: string }>("/reset/confirm", { token, password }, { anonymous: true }),
  stepUp: (input: { password?: string; code?: string }) => post<{ status: string; stepUpUntil: string }>("/step-up", input, { anonymous: true }),
  sessions: () => get<{ items: OwnSession[] }>("/sessions"),
  myRegions: () => get<{ scope: "all" | "granted"; total: number; places: { location_id: number; location_name: string }[] }>("/my-regions"),
  revokeSession: (id: string) => del<{ status: string }>(`/sessions/${encodeURIComponent(id)}`),

  // ---- admin: users
  users: (query: { q?: string; status?: string; limit?: number; offset?: number } = {}) => get<UserList>("/admin/users", query),
  user: (id: string) => get<AdminUser>(`/admin/users/${encodeURIComponent(id)}`),
  createUser: (body: { email: string; full_name: string; roles: string[]; attributes?: Record<string, unknown>; send_invite?: boolean; password?: string }) =>
    post<CreateUserResult>("/admin/users", body),
  updateUser: (id: string, body: { full_name?: string; login?: string; attributes?: Record<string, unknown> }) => patch<AdminUser>(`/admin/users/${encodeURIComponent(id)}`, body),
  deleteUser: (id: string) => del<{ status: string }>(`/admin/users/${encodeURIComponent(id)}`),
  setUserStatus: (id: string, status: "active" | "disabled") => post<AdminUser>(`/admin/users/${encodeURIComponent(id)}/status`, { status }),
  unlockUser: (id: string) => post<{ status: string }>(`/admin/users/${encodeURIComponent(id)}/unlock`),
  issueReset: (id: string, send_email = true) =>
    post<{ token: string; kind: "invite" | "reset"; email_sent: boolean; email_message: string }>(`/admin/users/${encodeURIComponent(id)}/reset`, { send_email }),
  revokeUserSessions: (id: string) => del<{ revoked: number }>(`/admin/users/${encodeURIComponent(id)}/sessions`),
  setUserRoles: (id: string, roles: { role_id: string; expires_at?: string | null }[]) =>
    put<{ user: AdminUser; pending_role_requests: string[] }>(`/admin/users/${encodeURIComponent(id)}/roles`, { roles }),
  userRegions: (id: string) => get<UserRegions>(`/admin/users/${encodeURIComponent(id)}/regions`),
  /** What an administrator can see: every place, or only themself and the users assigned to them (changing it is for platform administrators only). */
  adminScope: (id: string) => get<AdminScope>(`/admin/users/${encodeURIComponent(id)}/scope`),
  setAdminScope: (id: string, body: { mode: "all" | "managed"; managed_users: string[] }) => put<AdminScope>(`/admin/users/${encodeURIComponent(id)}/scope`, body),
  setUserRegions: (id: string, body: { direct: { location_id: number; expires_at?: string | null }[]; groups: { group_id: string; expires_at?: string | null }[] }) =>
    put<UserRegions>(`/admin/users/${encodeURIComponent(id)}/regions`, body),

  // ---- admin: roles
  roles: () => get<{ items: AdminRole[] }>("/admin/roles"),
  permissions: () => get<{ items: PermissionInfo[] }>("/admin/permissions"),
  createRole: (body: { role_id: string; name: string; label?: string; description?: string; permissions: string[]; region_scope?: "granted" | "all" }) =>
    post<AdminRole>("/admin/roles", body),
  updateRole: (id: string, body: Partial<{ name: string; label: string; description: string; permissions: string[]; region_scope: "granted" | "all" }>) =>
    put<AdminRole>(`/admin/roles/${encodeURIComponent(id)}`, body),
  deleteRole: (id: string) => del<{ status: string }>(`/admin/roles/${encodeURIComponent(id)}`),
  resetRole: (id: string) => post<AdminRole>(`/admin/roles/${encodeURIComponent(id)}/reset`),
  roleRequests: (status = "pending") => get<{ items: RoleRequest[] }>("/admin/role-requests", { status }),
  decideRoleRequest: (id: string, approve: boolean) => post<{ status: string }>(`/admin/role-requests/${encodeURIComponent(id)}`, { approve }),

  // ---- admin: SNSF sign-ins
  /** Create an SNSF account (SNSF checks the administrator) and register the person here, so they can sign in through SNSF at once. */
  createSnsfAccount: (body: { username: string; password: string; admin_password: string; full_name?: string; email: string; roles: string[] }) =>
    post<{ snsf_user_id: number; username: string; registered: { user_id: string; snsf_username: string; roles: string[] }; existing?: boolean }>("/admin/snsf-accounts", body),
  snsfLinks: (approval = "") => get<{ items: SnsfLink[]; sso: { mode: string; enabled: boolean } }>("/admin/snsf-links", approval ? { approval } : undefined),
  syncSnsf: () => post<Record<string, number>>("/admin/snsf-links/sync"),
  decideSnsfLink: (userId: string, approve: boolean, roles: string[] = []) => post<SnsfLink>(`/admin/snsf-links/${encodeURIComponent(userId)}`, { approve, roles }),
  preRegisterSnsf: (username: string, roles: string[], full_name = "") => post<SnsfLink>("/admin/snsf-links", { username, roles, full_name }),

  // ---- admin: regions
  regions: () => get<{ items: RegionInfo[] }>("/admin/regions"),
  reconcileRegions: () => post<{ grants_removed: number; group_members_removed: number }>("/admin/regions/reconcile"),
  groups: () => get<{ items: RegionGroupSummary[] }>("/admin/region-groups"),
  group: (id: string) => get<RegionGroup>(`/admin/region-groups/${encodeURIComponent(id)}`),
  createGroup: (body: { name: string; description?: string; location_ids?: number[] }) => post<RegionGroup>("/admin/region-groups", body),
  updateGroup: (id: string, body: { name?: string; description?: string; location_ids?: number[] }) =>
    patch<RegionGroup>(`/admin/region-groups/${encodeURIComponent(id)}`, body),
  deleteGroup: (id: string) => del<{ status: string }>(`/admin/region-groups/${encodeURIComponent(id)}`),

  // ---- admin: audit / system
  audit: (query: AuditQuery = {}) => get<AuditPage>("/admin/audit", query as Record<string, string | number | undefined>),
  auditVerify: () => get<{ ok: boolean; checked: number; problems: string[] }>("/admin/audit/verify"),
  auditExportUrl: (format: "csv" | "json" | "excel" = "excel", filters: Record<string, string | undefined> = {}) => {
    const q = new URLSearchParams({ format });
    for (const [k, v] of Object.entries(filters)) if (v) q.set(k, v);
    return `${prefix}/admin/audit/export?${q.toString()}`;
  },
  system: () => get<SystemInfo>("/admin/system"),
  security: () => get<SecurityInfo>("/admin/security"),
  adminSessions: () => get<{ items: AdminSession[] }>("/admin/sessions"),
  revokeAllSessions: (include_current = false) => del<{ revoked: number }>(`/admin/sessions?include_current=${include_current ? "true" : "false"}`),
};

export type AccessApi = typeof accessApi;
