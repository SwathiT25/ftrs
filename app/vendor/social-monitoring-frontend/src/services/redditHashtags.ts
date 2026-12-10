import { recordTargetAdded } from "./targetMetadata";
import api from "./api";

import type { RedditHashtag } from "../types/redditPipeline";


export async function getHashtags() {

    const response = await api.get<RedditHashtag[]>("/api/platforms/reddit/hashtags");

    return response.data;

}

export async function createHashtag(

    hashtag: string,

) {

    const response = await api.post("/api/platforms/reddit/hashtags", {

        hashtag,

    });
    if (response.data?.success !== false) {
        await recordTargetAdded("reddit", "hashtag", hashtag).catch(() => {});
    }
    return response;

}

export async function updateHashtag(

    id: number,

    hashtag: string,

) {

    return api.put(`/api/platforms/reddit/hashtags/${id}`, {

        hashtag,

    });

}

export async function deleteHashtag(

    id: number,

) {

    return api.delete(`/api/platforms/reddit/hashtags/${id}`);

}

export async function toggleHashtag(

    id: number,

) {

    return api.patch(`/api/platforms/reddit/hashtags/${id}/toggle`);

}
