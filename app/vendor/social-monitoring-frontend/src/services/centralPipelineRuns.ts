import api from "./api";

export interface CentralPipelineRun {
    run_id: string;
    platform: string;
    scraper_name: string;
    started_at: string;
    finished_at: string | null;
    status: string;
    targets_loaded: number;
    targets_processed: number;
    items_processed: number;
    items_saved: number;
    duplicates: number;
    errors: number;
    error_summary?: unknown;
    status_message?: string | null;
    log_file?: string | null;
}

function mapRun(run: CentralPipelineRun): Record<string, unknown> {
    const started = new Date(run.started_at).getTime();
    const finished = run.finished_at ? new Date(run.finished_at).getTime() : Date.now();
    const duration = Number.isFinite(started) && Number.isFinite(finished)
        ? Math.max(0, Math.round((finished - started) / 1000)) : 0;
    const status = run.status === "PARTIAL" ? "PARTIAL_SUCCESS" : run.status;
    return {
        ...run,
        id: run.run_id,
        pipeline_name: run.scraper_name,
        item_type: run.platform,
        status,
        duration_seconds: duration,
        items_loaded: run.targets_loaded,
        items_enabled_total: run.targets_loaded,
        items_in_batch: run.targets_processed,
        rows_collected: run.items_processed,
        rows_inserted: run.items_saved,
        posts_new: run.items_saved,
        duplicates_skipped: run.duplicates,
        errors: run.errors,
    };
}

/** Central run history is the source of truth; legacy endpoint is a rollout fallback. */
export async function getCentralPipelineRuns(platform?: string, fallbackUrl?: string): Promise<any[]> {
    let centralItems: any[] = [];
    let centralFailed = false;
    try {
        const response = await api.get<{ items: CentralPipelineRun[] }>("/api/central/pipeline-runs", {
            params: { platform, limit: 500, offset: 0 },
        });
        centralItems = (response.data?.items ?? []).map(mapRun);
    } catch (error) {
        centralFailed = true;
        if (!fallbackUrl) throw error;
    }

    // Preserve legacy history during migration. Central records win on matching run_id.
    if (fallbackUrl) {
        try {
            const fallback = await api.get(fallbackUrl);
            const data = fallback.data;
            const legacyItems = Array.isArray(data) ? data : (Array.isArray(data?.items) ? data.items : []);
            if (centralItems.length === 0) return legacyItems;
            const seen = new Set(centralItems.map((r) => String(r.run_id ?? r.id ?? `${r.started_at}|${r.pipeline_name}`)));
            const merged = [...centralItems];
            for (const row of legacyItems) {
                const key = String(row.run_id ?? row.id ?? `${row.started_at}|${row.pipeline_name}`);
                const match = centralItems.find((r) => String(r.run_id ?? r.id ?? `${r.started_at}|${r.pipeline_name}`) === key);
                if (match) {
                    if (row.credits_used !== undefined) match.credits_used = row.credits_used;
                    if (row.credits_balance !== undefined) match.credits_balance = row.credits_balance;
                } else if (!seen.has(key)) {
                    merged.push(row);
                }
            }
            return merged.sort((a, b) => new Date(String(b.started_at ?? 0)).getTime() - new Date(String(a.started_at ?? 0)).getTime());
        } catch (error) {
            if (centralItems.length > 0) return centralItems;
            if (centralFailed) throw error;
            throw error;
        }
    }
    return centralItems;
}
