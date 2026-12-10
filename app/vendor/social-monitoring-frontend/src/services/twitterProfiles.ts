import { recordTargetAdded } from "./targetMetadata";
import api from "./api";

import type { TwitterProfile } from "../types/twitterProfile";

export async function getProfiles() {

    const response = await api.get<TwitterProfile[]>(
        "/api/platforms/twitter/profiles"
    );

    return response.data;

}

export async function addProfile(
    username: string
) {

    const response = await api.post(
        "/api/platforms/twitter/profiles",
        {
            username,
        }
    );

        if (response.data?.success !== false) {
        await recordTargetAdded("twitter", "profile", username.replace(/^@/, '')).catch(() => {});
    }
    return response.data;

}

export async function updateProfile(

    id: number,

    username: string,

) {

    const response = await api.put(

        `/api/platforms/twitter/profiles/${id}`,

        {

            username,

        }

    );

    return response.data;

}

export async function deleteProfile(

    id: number,

) {

    const response = await api.delete(

        `/api/platforms/twitter/profiles/${id}`

    );

    return response.data;

}

export async function toggleProfile(

    id: number,

) {

    const response = await api.patch(

        `/api/platforms/twitter/profiles/${id}/toggle`

    );

    return response.data;

}