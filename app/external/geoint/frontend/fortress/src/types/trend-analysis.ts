/**
 * Types for trend analysis and changepoint detection
 */

export interface LocationInfo {
  location_id: number;
  location_name: string;
  center_lat: number;
  center_lon: number;
}

export interface TrendDataPoint {
  date: string; // ISO format (YYYY-MM-DD)
  changed_area_percent: number;
  changed_area_sq_m: number;
  /** Unique union of detected change through this observation, when available. */
  cumulative_changed_area_sq_m?: number;
  change_count: number;
}

export interface ChangePoint {
  date: string;
  index: number;
  severity: number; // 0-1 scale
}

export interface TrendAnalysisResponse {
  location_id: number;
  location_name: string;
  start_date: string;
  end_date: string;
  data_points: TrendDataPoint[];
  changepoints: ChangePoint[];
  has_data: boolean;
  total_area_sq_m: number;
  message: string;
}

export interface TrendTimelineFrame {
  mosaic_id: number | string;
  mosaic_no: number | null;
  date: string;
  /** The exact image used as the before side of the recorded comparison, when available. */
  before_mosaic_id?: number | string | null;
  before_mosaic_no?: number | null;
  before_date?: string | null;
  /** detected_pair, previous_observation fallback, or none. */
  before_source?: "detected_pair" | "previous_observation" | "none" | string;
  daily_change_area_sq_m: number;
  daily_change_percent: number;
  cumulative_change_area_sq_m: number;
  cumulative_change_percent: number;
  change_count: number;
  has_change: boolean;
}

export interface TrendTimelineResponse {
  location_id: number;
  location_name: string;
  start_date: string;
  end_date: string;
  total_area_sq_m: number;
  frames: TrendTimelineFrame[];
  changepoints: ChangePoint[];
  has_data: boolean;
  message: string;
}
