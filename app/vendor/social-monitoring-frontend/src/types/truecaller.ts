export interface TruecallerPipelineSummary {
    pipeline_name: string;
    status: string;
    started_at: string | null;
    finished_at: string | null;
    duration_seconds: number | null;
    items_loaded: number;
    items_processed: number;
    rows_collected: number;
    rows_inserted: number;
    duplicates_skipped: number;
    warnings: number;
    errors: number;
}

export interface TruecallerContentCollected {
    total_numbers: number;
    valid_numbers: number;
    countries: number;
    carriers: number;
    collected_this_month: number;
    duplicate_lookups: number;
    last_collection: string | null;
}

export interface TruecallerRecentNumber {
    number: string;
    country_iso: string | null;
    country_name: string | null;
    region_geo: string | null;
    carrier: string | null;
    line_type: string | null;
    valid: boolean | null;
    category: string | null;
    collected_time: string | null;
}

export interface TruecallerOverviewResponse {
    executive: TruecallerContentCollected & {
        configured_pipelines: number;
        healthy_pipelines: number;
        failed_pipelines: number;
    };
    content_collected: TruecallerContentCollected;
    pipelines: TruecallerPipelineSummary[];
    latest_pipeline: TruecallerPipelineSummary | null;
    recent_numbers: TruecallerRecentNumber[];
    top_countries: { country: string; numbers: number }[];
    top_carriers: { carrier: string; numbers: number }[];
}

export interface TruecallerNumber {
    id: number;
    number: string;
    group: string;
    enabled: boolean;
    country: string;
    carrier: string;
    line_type: string;
    valid: boolean;
}

export interface TruecallerNumberResult {
    success: boolean;
    reason: "invalid" | "duplicate" | "not_found" | null;
}

export interface TruecallerStatisticsResponse {
    executive: {
        total_numbers: number;
        configured_numbers: number;
        healthy_pipelines: number;
        running_pipelines: number;
        failed_pipelines: number;
        configured_pipelines: number;
    };
    pipeline: {
        runs: {
            run_date: string;
            runs: number;
            items_processed: number;
            rows_collected: number;
            rows_inserted: number;
        }[];
        health: { status: string; total: number }[];
    };
    collection: {
        country_distribution: { country: string; numbers: number }[];
        carrier_distribution: { carrier: string; numbers: number }[];
        line_type_distribution: { line_type: string; numbers: number }[];
        category_distribution: { category: string; numbers: number }[];
    };
}

export interface TruecallerStatisticsFilters {
    dateRange: string;
    pipeline: string;
    groupBy: string;
}
