import { recordTargetAdded } from "./targetMetadata";
import api from "./api";

import type { LinkedinSource } from "../types/linkedinPipeline";


export async function getSources() {

    const response = await api.get<LinkedinSource[]>("/api/platforms/linkedin/sources");

    return response.data;

}

export async function createSource(

    name: string,

    url: string,

) {

    const response = await api.post("/api/platforms/linkedin/sources", {

        name,

        url,

    });
    if (response.data?.success !== false) {
        await recordTargetAdded("linkedin", "source", name).catch(() => {});
    }
    return response;

}

export async function updateSource(

    id: number,

    name: string,

    url: string,

) {

    return api.put(`/api/platforms/linkedin/sources/${id}`, {

        name,

        url,

    });

}

export async function deleteSource(

    id: number,

) {

    return api.delete(`/api/platforms/linkedin/sources/${id}`);

}

export async function toggleSource(

    id: number,

) {

    return api.patch(`/api/platforms/linkedin/sources/${id}/toggle`);

}