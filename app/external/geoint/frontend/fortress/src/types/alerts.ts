/**
 * Types for the change-detection alerts (bell icon) feature.
 */

export interface Alert {
  alert_id: number;
  change_id: number | null;
  location_id: number;
  location_name: string;
  before_date: string | null;
  after_date: string | null;
  total_area_sq_m: number;
  changed_area_sq_m: number;
  changed_area_percent: number;
  created_at: string;
  is_read: boolean;
  email_sent: boolean;
  email_error: string | null;
  source?: "core" | "fortress" | string;
  fortress_change_run_id?: string | null;
  deep_link?: string | null;
}

export interface AlertConfig {
  from_email: string;
  to_emails: string[];
  cc_emails: string[];
}

export interface AlertLocation {
  location_id: number;
  location_name: string;
}

export interface AlertsFilter {
  location_id?: number;
  /** "border" = only border-scan alerts, "places" = only the alerts of monitored places (default: both). */
  kind?: "border" | "places" | "osm" | "aircraft" | "nightlight" | "not_nightlight";
  start_date?: string;
  end_date?: string;
  min_percent?: number;
  unread_only?: boolean;
  limit?: number;
  offset?: number;
}
