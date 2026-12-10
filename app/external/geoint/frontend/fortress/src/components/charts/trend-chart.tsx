/**
 * Trend chart component using Vega-Lite for visualization
 */

import { formatDate } from "@app/lib/date-format";
import React, { useMemo, useEffect, useState } from "react";
import vegaEmbed from "vega-embed";
import type { TrendAnalysisResponse } from "../../types/trend-analysis";
import { getTrendChartSpec } from "../../lib/trend-analysis";

interface TrendChartProps {
  data: TrendAnalysisResponse;
  onChartReady?: () => void;
}

function useIsDarkMode(): boolean {
  const [isDark, setIsDark] = useState(
    () => typeof document !== "undefined" && document.documentElement.classList.contains("dark")
  );

  useEffect(() => {
    const observer = new MutationObserver(() =>
      setIsDark(document.documentElement.classList.contains("dark"))
    );
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });
    return () => observer.disconnect();
  }, []);

  return isDark;
}

/**
 * Display a Vega-Lite chart of trend data with changepoints
 */
export function TrendChart({ data, onChartReady }: TrendChartProps) {
  const isDark = useIsDarkMode();
  const spec = useMemo(() => getTrendChartSpec(data, isDark), [data, isDark]);

  // Use a container div that Vega-Embed will populate
  const containerId = `trend-chart-${data.location_id}`;

  // Embed the chart
  const embedChart = async () => {
    try {
      const element = document.getElementById(containerId);
      if (element) {
        await vegaEmbed(element, spec, {
          actions: {
            export: true,
            source: false,
            compiled: false,
            editor: false,
          },
        });
        onChartReady?.();
      }
    } catch (error) {
      console.error("Failed to embed Vega chart:", error);
    }
  };

  // Re-embed on mount and whenever the spec changes (data or theme).
  useEffect(() => {
    embedChart();
  }, [spec, containerId]);

  if (!data.has_data) {
    return (
      <div className="flex items-center justify-center p-8 text-muted-foreground">
        <div className="text-center">
          <p className="text-lg font-semibold">{data.message}</p>
          <p className="text-sm mt-2">
            No change detection data available for {data.location_name} during
            the selected period ({formatDate(data.start_date)} to {formatDate(data.end_date)})
          </p>
        </div>
      </div>
    );
  }

  return (
    <div className="w-full h-full" id={containerId} />
  );
}
