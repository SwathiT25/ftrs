import { recordTargetAdded } from "./targetMetadata";
import api from "./api";

import type { Keyword } from "../types/keyword";

export async function getHashtags() {

    const response = await api.get<Keyword[]>(
        "/api/platforms/instagram/hashtags"
    );

    return response.data;

}

export async function addHashtag(
    keyword: string
) {

    const response = await api.post(
        "/api/platforms/instagram/hashtags",
        {
            keyword,
        }
    );

        if (response.data?.success !== false) {
        await recordTargetAdded("instagram", "hashtag", keyword).catch(() => {});
    }
    return response.data;

}

export async function updateHashtag(

    id: number,

    keyword: string,

) {

    const response = await api.put(

        `/api/platforms/instagram/hashtags/${id}`,

        {

            keyword,

        }

    );

    return response.data;

}

export async function deleteHashtag(

    id: number,

) {

    const response = await api.delete(

        `/api/platforms/instagram/hashtags/${id}`

    );

    return response.data;

}

export async function toggleHashtag(

    id: number,

) {

    const response = await api.patch(

        `/api/platforms/instagram/hashtags/${id}/toggle`

    );

    return response.data;

}
