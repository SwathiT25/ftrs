import { recordTargetAdded } from "./targetMetadata";
import api from "./api";

import type { Keyword } from "../types/keyword";

export async function getKeywords() {

    const response = await api.get<Keyword[]>(
        "/api/platforms/facebook/keywords"
    );

    return response.data;

}

export async function addKeyword(
    keyword: string
) {

    const response = await api.post(
        "/api/platforms/facebook/keywords",
        {
            keyword,
        }
    );

        if (response.data?.success !== false) {
        await recordTargetAdded("facebook", "keyword", keyword).catch(() => {});
    }
    return response.data;

}

export async function updateKeyword(

    id: number,

    keyword: string,

) {

    const response = await api.put(

        `/api/platforms/facebook/keywords/${id}`,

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

        `/api/platforms/facebook/keywords/${id}`

    );

    return response.data;

}

export async function toggleKeyword(

    id: number,

) {

    const response = await api.patch(

        `/api/platforms/facebook/keywords/${id}/toggle`

    );

    return response.data;

}
