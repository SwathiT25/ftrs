import api from "./api";

import type { PinterestHashtag } from "../types/pinterestPipeline";

export async function getHashtags() {

    const response = await api.get<PinterestHashtag[]>(
        "/api/platforms/pinterest/hashtags"
    );

    return response.data;

}
