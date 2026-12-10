import { recordTargetAdded } from "./targetMetadata";
import api from "./api";

import type { TruthSocialKeyword } from "../types/truthsocialPipeline";

export async function getKeywords() {

    const response = await api.get<TruthSocialKeyword[]>(
        "/api/platforms/truthsocial/keywords"
    );

    return response.data;

}

export async function addKeyword(
    keyword: string,
    variants: string[] = [],
) {

    const response = await api.post(
        "/api/platforms/truthsocial/keywords",
        {
            keyword,
            variants,
        }
    );

        if (response.data?.success !== false) {
        await recordTargetAdded("truthsocial", "keyword", keyword).catch(() => {});
    }
    return response.data;

}

export async function updateKeyword(

    id: string,

    keyword: string,

    variants: string[] = [],

) {

    const response = await api.put(

        `/api/platforms/truthsocial/keywords/${id}`,

        {

            keyword,

            variants,

        }

    );

    return response.data;

}

export async function deleteKeyword(

    id: string,

) {

    const response = await api.delete(

        `/api/platforms/truthsocial/keywords/${id}`

    );

    return response.data;

}

export async function toggleKeyword(

    id: string,

) {

    const response = await api.patch(

        `/api/platforms/truthsocial/keywords/${id}/toggle`

    );

    return response.data;

}
