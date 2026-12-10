import { getCentralPipelineRuns } from "./centralPipelineRuns";
import api from "./api";
import type { TelegramOverviewResponse } from "../types/telegramPipeline";

export async function getTelegramPipelineSummary(): Promise<TelegramOverviewResponse> {
    const response = await api.get<TelegramOverviewResponse>("/api/platforms/telegram/overview");
    return response.data;
}

export async function getTelegramPipelineRuns() {
    return getCentralPipelineRuns("telegram", "/api/platforms/telegram/pipeline-runs");
}
