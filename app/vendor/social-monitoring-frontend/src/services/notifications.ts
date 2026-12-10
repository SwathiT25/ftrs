import api from "./api";

import type { PipelineFailure } from "../types/notification";

export async function getPipelineFailures() {

    const response = await api.get<PipelineFailure[]>("/api/notifications/pipeline-failures");

    return response.data ?? [];

}
