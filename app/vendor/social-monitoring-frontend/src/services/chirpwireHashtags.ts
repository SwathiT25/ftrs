import { recordTargetAdded } from "./targetMetadata";
import api from "./api";

// ChirpWire's hashtags endpoint returns {id, hashtag, enabled} -- not
// types/keyword.ts's Keyword ({id, keyword, enabled}), since the field is
// named "hashtag" to match ChirpWire's own domain vocabulary (see
// chirpwire_hashtag_service.py's get_hashtags()).
export interface ChirpwireHashtag {

    id: number;

    hashtag: string;

    enabled: boolean;

}

export async function getHashtags() {

    const response = await api.get<ChirpwireHashtag[]>(
        "/api/platforms/chirpwire/hashtags"
    );

    return response.data;

}

export async function addHashtag(
    hashtag: string
) {

    const response = await api.post(
        "/api/platforms/chirpwire/hashtags",
        {
            hashtag,
        }
    );

        if (response.data?.success !== false) {
        await recordTargetAdded("chirpwire", "hashtag", hashtag).catch(() => {});
    }
    return response.data;

}

export async function updateHashtag(

    id: number,

    hashtag: string,

) {

    const response = await api.put(

        `/api/platforms/chirpwire/hashtags/${id}`,

        {

            hashtag,

        }

    );

    return response.data;

}

export async function deleteHashtag(

    id: number,

) {

    const response = await api.delete(

        `/api/platforms/chirpwire/hashtags/${id}`

    );

    return response.data;

}

export async function toggleHashtag(

    id: number,

) {

    const response = await api.patch(

        `/api/platforms/chirpwire/hashtags/${id}/toggle`

    );

    return response.data;

}
