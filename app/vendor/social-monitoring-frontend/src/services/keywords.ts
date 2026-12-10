import { recordTargetAdded } from "./targetMetadata";
import api from "./api";

import type { Keyword } from "../types/keyword";

export async function getKeywords() {

    const response = await api.get<Keyword[]>(
        "/api/keywords"
    );

    return response.data;

}

export async function addKeyword(
    keyword: string
) {

    const response = await api.post(
        "/api/keywords",
        {
            keyword,
        }
    );

        if (response.data?.success !== false) {
        await recordTargetAdded("youtube", "keyword", keyword).catch(() => {});
    }
    return response.data;

}

export async function updateKeyword(

    id: number,

    keyword: string,

) {

    const response = await api.put(

        `/api/keywords/${id}`,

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

        `/api/keywords/${id}`

    );

    return response.data;

}

export async function toggleKeyword(

    id: number,

) {

    const response = await api.patch(

        `/api/keywords/${id}/toggle`

    );

    return response.data;

}