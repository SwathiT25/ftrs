/**
 * Types of a module's access domain API (the Access Engine). Mirrors the backend shapes exactly; see
 * `services/satellite_imagery_service/geoint/src/geoint/access/{routes,admin_routes}.py`.
 */

export type Persona = "gis" | "tactical" | "viewer";
export type AccessMode = "off" | "shadow" | "enforce";
export type RegionScope = "all" | "granted";
export type Restricted = "password_change" | null;

export interface CustomerBranding {
  app_name?: string;
  logo?: string | null;
  favicon?: string | null;
  accent?: string;
}

export interface CustomerPublicInfo {
  id: string;
  display_name: string;
  version: string;
  access_mode: AccessMode;
  api_prefix: string;
  branding: CustomerBranding;
  terminology: Record<string, string>;
  features: Record<string, unknown>;
  sdk: string;
}

/** What the browser may learn before logging in (`GET /sidecar/customer`). */
export interface CustomerDiscovery {
  customer: CustomerPublicInfo | null;
}

/** One customer module registered with this GeoInt (`GET /sidecar/customers`). */
export interface RegisteredCustomer {
  id: string;
  display_name: string;
  version: string;
  requires_sdk: string;
  source: string;
  compatible: boolean;
  active: boolean;
  error?: string | null;
}

export interface CustomerRegistry {
  active: string | null;
  customers: RegisteredCustomer[];
}

export interface AnonymousSession {
  authenticated: false;
  mode: AccessMode;
  selfServiceReset: boolean;
  passwordMinLength: number;
  /** SNSF single sign-in: `development` = SNSF username/password on this screen; `production` = comes from SNSF. */
  sso?: { mode: "off" | "development" | "production"; enabled: boolean; provider: string; appUrl?: string; snsfOrigin?: string; snsfOrigins?: string[] };
  customer: {
    id: string;
    displayName: string;
    branding: CustomerBranding;
    terminology: Record<string, string>;
    features: Record<string, unknown>;
  } | null;
}

/** The per-session UI profile: same shape the global `admin-profile.json` uses. */
export interface SessionUiProfile {
  enabled: boolean;
  hiddenMenus: string[];
  layout: Record<string, boolean>;
}

export interface SessionUser {
  id: string;
  email: string;
  name: string;
  attributes: Record<string, unknown>;
  mustChangePassword: boolean;
}

export interface AuthenticatedSession {
  authenticated: true;
  /** The server's password rule, so forms can check while the person types. */
  passwordMinLength?: number;
  passwordMaxLength?: number;
  mode: AccessMode;
  sso?: { mode: "off" | "development" | "production"; enabled: boolean; provider: string; snsfUserId?: number | null; appUrl?: string; snsfOrigin?: string; snsfOrigins?: string[] };
  csrf: string;
  user: SessionUser;
  roles: string[];
  permissions: string[];
  regionScope: RegionScope;
  /** `null` means every location. */
  allowedLocationIds: number[] | null;
  restricted: Restricted;
  persona: Persona;
  ui: SessionUiProfile;
  protectsSharedGis: boolean;
  externalEmailRecipients: boolean;
  stepUpMinutes: number;
  stepUpUntil: string | null;
  customer?: AnonymousSession["customer"];
}

export type SessionInfo = AnonymousSession | AuthenticatedSession;

export type LoginStatus = "ok" | "password_change_required";
export type LoginResponse = { status: LoginStatus; challenge?: string } & Partial<AuthenticatedSession>;

// ------------------------------------------------------------------------------------------------ admin
export interface UserRole {
  role_id: string;
  expires_at: string | null;
  label: string | null;
}

export type UserStatus = "invited" | "active" | "disabled" | "locked" | "deleted";

export interface AdminUser {
  user_id: string;
  email: string;
  full_name: string;
  status: UserStatus;
  roles: UserRole[];
  must_change_password: boolean;
  attributes: Record<string, unknown>;
  last_login_at: string | null;
  created_at: string;
  locked_until: string | null;
}

export interface UserList {
  total: number;
  items: AdminUser[];
}

export interface CreateUserResult {
  user: AdminUser;
  invite_token: string;
  email_sent: boolean;
  email_message: string;
  pending_role_requests: string[];
  /** Set when the person was created in SNSF as well: they sign in through SNSF, not at the GeoInt address. */
  snsf?: boolean;
}

export interface AdminRole {
  role_id: string;
  name: string;
  label: string | null;
  description: string | null;
  source: "module" | "admin";
  is_system: boolean;
  region_scope: "granted" | "all";
  permissions: string[];
  members: number;
  /** Whether the signed-in administrator may give this role to someone (the Super admin role: only a Super admin). */
  assignable?: boolean;
  /** A standard role whose capabilities an administrator changed ("Back to default" undoes it). */
  customized?: boolean;
  /** Whether its capabilities can be edited (every custom role, and the User and Admin standard roles). */
  editable?: boolean;
}

export interface PermissionInfo {
  permission_id: string;
  owner: string;
  category: string;
  description: string | null;
}

export interface RoleRequest {
  requested_by_email?: string | null;
  role_label?: string | null;
  request_id: string;
  user_id: string;
  user_email: string;
  role_id: string;
  requested_by: string;
  status: "pending" | "approved" | "rejected";
  created_at: string;
}

export interface RegionInfo {
  location_id: number;
  location_name: string;
}

export interface RegionGroupSummary {
  group_id: string;
  name: string;
  description: string | null;
  source: string;
  member_count: number;
  user_count: number;
}

export interface RegionGroup {
  group_id: string;
  name: string;
  description: string | null;
  source: string;
  location_ids: number[];
}

/** One user an administrator is assigned (the second administrator view). */
export interface AdminScopeUser {
  user_id: string;
  email: string;
  full_name: string;
  status: UserStatus;
}

/** What an administrator can see: every place, or only themself and the users assigned to them. */
export interface AdminScope {
  user_id: string;
  mode: "all" | "managed";
  managed_users: AdminScopeUser[];
}

export interface UserRegions {
  direct: { location_id: number; expires_at: string | null }[];
  groups: { group_id: string; name: string; expires_at: string | null }[];
  effective_location_ids: number[];
  region_scope: "granted" | "all";
}

export interface AuditEvent {
  seq: number;
  event_id: string;
  user_id: string | null;
  actor: string;
  action: string;
  resource_type: string;
  resource_id: string | null;
  outcome: "success" | "denied" | "error" | string;
  details: Record<string, unknown> | null;
  ip: string | null;
  created_at: string;
}

export interface AuditPage {
  items: AuditEvent[];
  next_before_seq: number | null;
}

export interface AuditQuery {
  since?: string;
  until?: string;
  actor?: string;
  action?: string;
  outcome?: string;
  resource_type?: string;
  before_seq?: number;
  limit?: number;
}

export interface HealthResult {
  name: string;
  ok: boolean;
  detail: string;
  severity: "info" | "warning" | "error";
}

export interface SystemInfo {
  module: string;
  customer: string;
  mode: AccessMode;
  protect_core_gis: boolean;
  store: { engine: string; schema_version: number };
  users: Record<string, number>;
  active_sessions: number;
  audit: { last_seq: number; last_anchor: { anchor_date: string; last_seq: number } | null };
  policy: Record<string, unknown>;
  secrets: Record<string, unknown>;
  health: HealthResult[];
  shared_gis: { protected: boolean };
  backup?: BackupStatus;
}

export interface BackupStatus {
  configured: boolean;
  count: number;
  latest: {
    name: string | null;
    created_at: string | null;
    age_hours: number | null;
    verified: boolean;
  };
}

export interface SecurityInfo {
  policy: Record<string, unknown>;
  secrets: { pepper_keys: number; pepper_rotation_pending: boolean };
  protect_core_gis: boolean;
  mode: AccessMode;
  origin_check: string;
  locked: string[];
  audit: SystemInfo["audit"];
  store: SystemInfo["store"];
}

export interface OwnSession {
  id: string;
  ip: string | null;
  user_agent: string | null;
  created_at: string;
  last_seen_at: string;
  expires_at: string;
  current: boolean;
  restricted: string | null;
}

export interface AdminSession extends OwnSession {
  user_id: string;
  email: string;
  full_name: string;
}

/** Error codes the engine returns in `detail`. */
export type AccessErrorCode =
  | "authentication_required"
  | "invalid_credentials"
  | "too_many_attempts"
  | "permission_denied"
  | "step_up_required"
  | "restricted_session"
  | "csrf_failed"
  | "origin_not_allowed"
  | "ip_not_allowed"
  | "policy_violation"
  | "conflict"
  | "not_found"
  | "no_policy"
  | "region_check_unavailable"
  | string;

export interface SnsfLink {
  user_id: string;
  snsf_user_id: number | null;
  snsf_username: string;
  snsf_email: string | null;
  snsf_full_name: string | null;
  snsf_role_hint: string | null;
  approval: "pending" | "approved" | "denied";
  origin: "login" | "admin";
  user_status: string;
  roles: string[];
  bound: boolean;
  bind_until: string | null;
  approved_by: string | null;
  approved_at: string | null;
  last_login_at: string | null;
  created_at: string;
}

/** GeoInt is shown inside another page (SNSF's Satellite Imagery page) rather than opened directly. */
export function isFramed(): boolean {
  try { return window.self !== window.top; } catch { return true; }       // cross-origin parent: reading top throws, which means "framed"
}

/** The origin of the page that is showing GeoInt in a frame ("" when not framed or unknown): the SNSF that signs this person in.
 *  Chromium lists the ancestors; elsewhere the (origin-only) referrer of a cross-site frame is used. GeoInt checks it against its trusted list. */
export function parentOrigin(): string {
  if (!isFramed()) return "";
  try {
    const first = (window.location as Location & { ancestorOrigins?: DOMStringList }).ancestorOrigins?.[0];
    if (first && /^https?:\/\//.test(first)) return first;
  } catch { /* not available */ }
  try { return document.referrer ? new URL(document.referrer).origin : ""; } catch { return ""; }
}

/** Inside SNSF, in production, an SNSF person signs in and out in SNSF: GeoInt shows no sign-out of its own. Opened directly it keeps its own. */
export function signsInThroughSnsf(session: Pick<AuthenticatedSession, "sso" | "user">): boolean {
  return session.sso?.enabled === true && session.sso.mode === "production" && session.user.attributes?.sso === "snsf" && isFramed();
}
