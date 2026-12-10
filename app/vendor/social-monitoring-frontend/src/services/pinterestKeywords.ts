import { recordTargetAdded } from "./targetMetadata";
import api from "./api";

import type { PinterestKeyword } from "../types/pinterestPipeline";

export async function getKeywords() {

    const response = await api.get<PinterestKeyword[]>(
        "/api/platforms/pinterest/keywords"
    );

    return response.data;

}

export async function addKeyword(
    keyword: string
) {

    const response = await api.post(
        "/api/platforms/pinterest/keywords",
        {
            keyword,
        }
    );

        if (response.data?.success !== false) {
        await recordTargetAdded("pinterest", "keyword", keyword).catch(() => {});
    }
    return response.data;

}

export async function updateKeyword(

    id: number,

    keyword: string,

) {

    const response = await api.put(

        `/api/platforms/pinterest/keywords/${id}`,

        {

            keyword,

        }

    );

    return response.data;

}

export async function deleteKeyword(

    id: number,

) {

    const response = await api.delete(

        `/api/platforms/pinterest/keywords/${id}`

    );

    return response.data;

}

export async function toggleKeyword(

    id: number,

) {

    const response = await api.patch(

        `/api/platforms/pinterest/keywords/${id}/toggle`

    );

    return response.data;

}
