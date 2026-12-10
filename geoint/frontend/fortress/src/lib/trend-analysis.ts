/**
 * Trend analysis utilities and Vega-Lite chart specifications
 */

import { formatDate as sharedFormatDate } from "@app/lib/date-format";
import type { TrendAnalysisResponse } from "../types/trend-analysis";

/**
 * Generate a Vega-Lite specification for the trend chart
 * showing changed area percentage over time with changepoint markers
 */
export function getTrendChartSpec(
  data: TrendAnalysisResponse,
  isDark = false
): Record<string, unknown> {
  const chartData = data.data_points.map((point) => ({
    date: point.date,
    changed_area_percent: point.changed_area_percent,
    changed_area_sq_km: point.changed_area_sq_m / 1e6,
  }));

  const textColor = isDark ? "#e5e7eb" : "#1f2937";
  const mutedTextColor = isDark ? "#9ca3af" : "#4b5563";
  const gridColor = isDark ? "#374151" : "#e5e7eb";
  const lineColor = isDark ? "#60a5fa" : "#4c78a8";

  return {
    $schema: "https://vega.github.io/schema/vega-lite/v5.json",
    title: `Trend Analysis: ${data.location_name}`,
    description: `Changed area in square kilometres from ${data.start_date} to ${data.end_date}`,
    width: "container",
    height: "container",
    autosize: { type: "fit", contains: "padding" },
    background: "transparent",
    data: { values: chartData },
    layer: [
      // Main trend line
      {
        mark: { type: "line", point: true, tooltip: true, color: lineColor },
        encoding: {
          x: {
            field: "date",
            type: "temporal",
            title: "Date",
            // NOTE: no `timeUnit` binning here — binning by "yearmonthdate"
            // makes Vega/D3 pick day-of-month-modulo tick steps (e.g. "every
            // 4 days"), which produces an uneven, shorter gap whenever the
            // step crosses a month boundary (e.g. May 31 -> Jun 3 is only 3
            // days while every other gap is 4). Leaving the field as plain
            // temporal lets Vega-Lite pick real calendar-safe tick intervals
            // (day/week/month) that are always evenly spaced.
            axis: {
              // Keep chart labels in the same human-facing format as the rest
              // of the application: zero-padded day-month-year.
              format: "%d-%m-%Y",
              formatType: "time",
              tickCount: 8,
              labelAngle: -30,
              labelOverlap: "parity",
            },
          },
          y: {
            field: "changed_area_sq_km",
            type: "quantitative",
            title: "Changed Area (km²)",
            scale: { zero: true },
          },
          tooltip: [
            { field: "date", type: "temporal", format: "%d-%m-%Y" },
            {
              field: "changed_area_percent",
              type: "quantitative",
              title: "Changed Area (%)",
              format: ".2f",
            },
            {
              field: "changed_area_sq_km",
              type: "quantitative",
              title: "Changed Area (km\u00b2)",
              // Changed area can be a few thousand m² -- ".2f" would round it
              // to "0.00" while the percent column (a different scale) still
              // reads as non-zero, which looked like the two disagreed.
              format: ",.4f",
            },
          ],
        },
      },
    ],
    config: {
      mark: { opacity: 0.8 },
      title: { color: textColor },
      axis: {
        grid: true,
        gridColor,
        domainColor: gridColor,
        tickColor: gridColor,
        labelColor: mutedTextColor,
        titleColor: textColor,
      },
      legend: { labelColor: mutedTextColor, titleColor: textColor },
      view: { stroke: "transparent" },
    },
  };
}

/**
 * Calculate statistics from trend data
 */
export function calculateTrendStats(data: TrendAnalysisResponse) {
  if (data.data_points.length === 0) {
    return {
      min: 0,
      max: 0,
      avg: 0,
      total_area: data.total_area_sq_m ?? 0,
      total_changed_area: 0,
      unique_changed_area: 0,
      overall_change_percent: 0,
      unique_change_percent: 0,
      changepoint_count: 0,
    };
  }

  const percentages = data.data_points.map((p) => p.changed_area_percent);
  const areas = data.data_points.map((p) => p.changed_area_sq_m);
  const total_area = data.total_area_sq_m ?? 0;
  // Keep the established trend meaning: this is the total of the daily
  // observations. The de-duplicated spatial union is shown separately as the
  // selected frame's cumulative footprint.
  const cumulativeAreas = data.data_points
    .map((point) => point.cumulative_changed_area_sq_m)
    .filter((area): area is number => Number.isFinite(area));
  const total_changed_area = areas.reduce((a, b) => a + b, 0);
  const unique_changed_area = cumulativeAreas.length ? Math.max(0, ...cumulativeAreas) : total_changed_area;

  return {
    min: Math.min(...percentages),
    max: Math.max(...percentages),
    avg: percentages.reduce((a, b) => a + b, 0) / percentages.length,
    total_area,
    total_changed_area,
    // Overall trend percentage follows the total observed daily change, which
    // keeps this card compatible with the existing trend-analysis contract.
    overall_change_percent: total_area > 0 ? (total_changed_area / total_area) * 100 : 0,
    unique_changed_area,
    unique_change_percent: total_area > 0 ? (unique_changed_area / total_area) * 100 : 0,
    changepoint_count: data.changepoints.length,
  };
}

/** All trend area readouts use one unit so small observations never fall back to m² or ha. */
export function formatAreaKm2(areaSqM: number | null | undefined): string {
  if (areaSqM == null || !Number.isFinite(areaSqM)) return "—";
  const km2 = Math.max(0, areaSqM) / 1_000_000;
  return `${km2.toFixed(km2 < 1 ? 4 : 3)} km²`;
}

/**
 * Format a date string for display
 */
export function formatDate(dateStr: string): string {
  return sharedFormatDate(dateStr, dateStr);
}
