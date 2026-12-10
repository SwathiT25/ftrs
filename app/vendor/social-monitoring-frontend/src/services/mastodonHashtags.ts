import { recordTargetAdded } from "./targetMetadata";
import api from "./api";

import type { Keyword } from "../types/keyword";

export async function getHashtags() {

    const response = await api.get<Keyword[]>(
        "/api/platforms/mastodon/hashtags"
    );

    return response.data;

}

export async function addHashtag(
    keyword: string
) {

    const response = await api.post(
        "/api/platforms/mastodon/hashtags",
        {
            keyword,
        }
    );

        if (response.data?.success !== false) {
        await recordTargetAdded("mastodon", "hashtag", keyword).catch(() => {});
    }
    return response.data;

}

export async function updateHashtag(

    id: number,

    keyword: string,

) {

    const response = await api.put(

        `/api/platforms/mastodon/hashtags/${id}`,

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

        `/api/platforms/mastodon/hashtags/${id}`

    );

    return response.data;

}

export async function toggleHashtag(

    id: number,

) {

    const response = await api.patch(

        `/api/platforms/mastodon/hashtags/${id}/toggle`

    );

    return response.data;

}
